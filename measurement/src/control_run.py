"""통제 실험 실행기 (#85). 변형마다 시스템 설정을 바꿔 가며 요청을 라운드마다 번갈아 실행한다.

사용:
    python3 src/control_run.py plan.yaml [--settings settings.yaml] [--dry-run]
    python3 src/control_run.py --restore {결과 폴더}/baseline.json   # 복원 없이 죽은 실행을 되돌린다

plan.yaml (requests는 plan 파일 기준 경로, 설정을 쓰려면 sudo -n 권한 필요):
    issue: 86
    rounds: 20
    seed: 1
    variants:
      - name: A
        label: 터보 켬
        settings: {}
        requests: [86-A-t01.yaml, 86-A-t08.yaml, 86-A-t16.yaml]
      - name: B
        label: 터보 끔
        settings: {no_turbo: 1}   # 그 밖에 cpu_freq {"0-7": [kHz, kHz]}, pl1_w, pl2_w, uncore_khz [kHz, kHz]
        requests: [86-B-t01.yaml, 86-B-t08.yaml, 86-B-t16.yaml]
"""
import argparse
import copy
import datetime
import glob
import json
import random
import signal
import subprocess
import sys
import time
from pathlib import Path

import yaml

import notify
import worker
from cpu_affinity import parse_cpu_list

ISSUE_URL = "https://github.com/pproject8/p-project8/issues/{}"
CPU = "sys/devices/system/cpu"
NO_TURBO = f"{CPU}/intel_pstate/no_turbo"
UNCORE = f"{CPU}/intel_uncore_frequency/package_00_die_00"
RAPL_ZONES = ("sys/class/powercap/intel-rapl:0", "sys/class/powercap/intel-rapl-mmio:0")
KNOBS = ("no_turbo", "cpu_freq", "pl1_w", "pl2_w", "uncore_khz")
# 커널이 값을 하드웨어 단위로 맞추므로 그 안의 차이는 같은 값으로 본다
TOLERANCE = {"_power_limit_uw": 125_000, "_freq": 100_000, "_freq_khz": 100_000}
ACTIVE = "ACTIVE.json"


def sudo_write(path, value):
    subprocess.run(["sudo", "-n", "tee", str(path)], input=f"{value}\n", text=True,
                   stdout=subprocess.DEVNULL, check=True)


def sudo_read(path):
    r = subprocess.run(["sudo", "-n", "cat", str(path)], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


class Sysfs:
    """루트를 바꿀 수 있어 테스트는 가짜 디렉터리를 쓴다."""

    def __init__(self, root="/", writer=sudo_write, privileged_reader=sudo_read):
        self.root = Path(root)
        self.writer, self.privileged_reader = writer, privileged_reader

    def path(self, rel):
        return self.root / rel

    def read(self, rel):
        try:
            return self.path(rel).read_text().strip()
        except PermissionError:
            return self.privileged_reader(self.path(rel))
        except OSError:
            return None

    def write(self, rel, value):
        self.writer(self.path(rel), value)

    def glob(self, pattern):
        base = str(self.root).rstrip("/") + "/"
        return sorted(p[len(base):] for p in glob.glob(base + pattern))

    def cpus(self):
        return {int(p.rsplit("cpu", 1)[1]) for p in self.glob(f"{CPU}/cpu[0-9]*")}


def as_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# ----- 설정을 파일 하나하나로 펼친다 -----

def expand(settings, available):
    """변형 설정을 {sysfs 경로: 값}으로 펼친다. CPU와 전력 한도 창구마다 따로 둔다."""
    flat = {}
    if "no_turbo" in settings:
        flat[NO_TURBO] = int(settings["no_turbo"])
    for spec, (lo, hi) in (settings.get("cpu_freq") or {}).items():
        for cpu in sorted(parse_cpu_list(str(spec), available)):
            flat[f"{CPU}/cpu{cpu}/cpufreq/scaling_min_freq"] = int(lo)
            flat[f"{CPU}/cpu{cpu}/cpufreq/scaling_max_freq"] = int(hi)
    for key, idx in (("pl1_w", 0), ("pl2_w", 1)):
        if key in settings:
            for zone in RAPL_ZONES:
                flat[f"{zone}/constraint_{idx}_power_limit_uw"] = int(round(float(settings[key]) * 1_000_000))
    if "uncore_khz" in settings:
        lo, hi = settings["uncore_khz"]
        flat[f"{UNCORE}/min_freq_khz"], flat[f"{UNCORE}/max_freq_khz"] = int(lo), int(hi)
    return flat


def tolerance(path):
    return next((t for suffix, t in TOLERANCE.items() if path.endswith(suffix)), 0)


def same(path, expected, actual):
    return actual is not None and abs(int(actual) - int(expected)) < max(tolerance(path), 1)


def read_paths(fs, paths):
    return {p: as_int(fs.read(p)) for p in paths}


def write_order(fs, values):
    """no_turbo를 먼저 쓰고, 범위 쌍은 커널이 최소 > 최대를 거부하지 않게 순서를 고른다."""
    order = [p for p in values if p == NO_TURBO]
    done = set(order)
    for p in values:
        if p in done:
            continue
        if p.endswith(("scaling_min_freq", "min_freq_khz")):
            q = p.replace("min_freq", "max_freq")
            current_max = as_int(fs.read(q))
            pair = [q, p] if q in values and current_max is not None and values[p] > current_max else [p, q]
            for x in pair:
                if x in values and x not in done:
                    order.append(x); done.add(x)
        elif p.endswith(("scaling_max_freq", "max_freq_khz")):
            continue
        else:
            order.append(p); done.add(p)
    order += [p for p in values if p not in done]
    return order


def write_all(fs, values, keep_going=False):
    """keep_going이면 하나가 실패해도 나머지를 계속 쓰고 실패한 경로를 돌려준다."""
    failed = []
    for p in write_order(fs, values):
        try:
            fs.write(p, values[p])
        except Exception as exc:
            if not keep_going:
                raise
            failed.append(f"{p} ({type(exc).__name__})")
    return failed


def mismatches(expected, actual):
    return [p for p, v in expected.items() if not same(p, v, actual.get(p))]


def short(path):
    return path.replace(f"{CPU}/", "").replace("sys/class/powercap/", "")


# ----- 통제 확인 -----

def snapshot(fs, paths):
    counters = {}
    for rel in fs.glob(f"{CPU}/cpu[0-9]*/thermal_throttle/*_count"):
        counters[rel.split("/")[4] + "/" + rel.rsplit("/", 1)[1]] = as_int(fs.read(rel))
    power = {}
    for rel in fs.glob("sys/class/power_supply/*/type"):
        name = rel.split("/")[3]
        kind = fs.read(rel)
        if kind == "Mains":
            power["adapter_online"] = fs.read(f"sys/class/power_supply/{name}/online") == "1"
        elif kind == "Battery":
            power["battery_percent"] = as_int(fs.read(f"sys/class/power_supply/{name}/capacity"))
            power["battery_status"] = fs.read(f"sys/class/power_supply/{name}/status")
    rapl = {f"{zone.rsplit('/', 1)[1]}/c{idx}": as_int(fs.read(f"{zone}/constraint_{idx}_power_limit_uw"))
            for zone in RAPL_ZONES for idx in (0, 1)}
    load = (fs.read("proc/loadavg") or "").split()
    return {"time": datetime.datetime.now().isoformat(timespec="seconds"), "settings": read_paths(fs, paths),
            "rapl_uw": rapl, "throttle": counters, "power": power,
            "uncore_current_khz": as_int(fs.read(f"{UNCORE}/current_freq_khz")),
            "loadavg_1m": float(load[0]) if load else None}


def throttle_delta(before, after):
    delta = {k: after["throttle"][k] - v for k, v in before["throttle"].items()
             if v is not None and after["throttle"].get(k) is not None}
    package = max((d for k, d in delta.items() if k.endswith("package_throttle_count")), default=0)
    core = sum(d for k, d in delta.items() if k.endswith("core_throttle_count"))
    return {"package": package, "core": core}


def control_check(explicit, before, after, meta=None):
    """변형이 직접 정한 값은 목표와, 나머지는 측정 전후로 비교한다.

    물려받은 값은 커널이 다른 설정에 맞춰 바꿔 읽을 수 있어(no_turbo=1이면 최대 클럭이 눌림) 목표와 비교하지 않는다.
    """
    reasons = [f"설정 다름: {short(p)}" for p in mismatches(explicit, before["settings"])]
    reasons += [f"측정 중 바뀜: {short(p)}" for p, v in before["settings"].items()
                if v is not None and not same(p, v, after["settings"].get(p))]
    if before["rapl_uw"] != after["rapl_uw"]:
        reasons.append("측정 중 전력 한도 바뀜")
    delta = throttle_delta(before, after)
    if delta["package"] or delta["core"]:
        reasons.append(f"열 제한 패키지 +{delta['package']}회, 코어 +{delta['core']}회")
    if meta is not None:
        if not meta:
            reasons.append("결과 기록 없음")
        elif meta.get("failed") or not meta.get("ok"):
            reasons.append(f"조건 실패 {meta.get('failed', 0)}개, 성공 {meta.get('ok', 0)}개")
    return {"ok": not reasons, "reasons": reasons, "throttle_delta": delta}


# ----- 계획 -----

def check_range(value, what):
    if not (isinstance(value, (list, tuple)) and len(value) == 2 and all(isinstance(x, int) and x > 0 for x in value)
            and value[0] <= value[1]):
        raise ValueError(f"{what}는 [최소, 최대] 양의 정수 쌍이고 최소 ≤ 최대여야 합니다: {value!r}")


def load_plan(path):
    plan = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    base = Path(path).parent
    if not isinstance(plan, dict):
        raise ValueError("plan은 YAML 매핑이어야 합니다")
    if not isinstance(plan.get("issue"), int) or not isinstance(plan.get("rounds"), int) or plan["rounds"] < 1:
        raise ValueError("issue와 rounds(1 이상)는 정수여야 합니다")
    variants = plan.get("variants")
    if not isinstance(variants, list) or not variants:
        raise ValueError("variants가 비어 있습니다")
    names = set()
    for v in variants:
        name = v.get("name")
        if not isinstance(name, str) or not name or name in names:
            raise ValueError("변형마다 서로 다른 문자열 name이 필요합니다")
        names.add(name)
        settings = v.get("settings") or {}
        unknown = set(settings) - set(KNOBS)
        if unknown:
            raise ValueError(f"알 수 없는 설정: {sorted(unknown)}")
        if "no_turbo" in settings and settings["no_turbo"] not in (0, 1):
            raise ValueError("no_turbo는 0 또는 1입니다")
        for key in ("pl1_w", "pl2_w"):
            if key in settings and not (isinstance(settings[key], (int, float)) and 0 < settings[key] <= 200):
                raise ValueError(f"{key}는 0보다 크고 200 이하인 W 값입니다")
        if "uncore_khz" in settings:
            check_range(settings["uncore_khz"], "uncore_khz")
        cpu_freq = settings.get("cpu_freq")
        if cpu_freq is not None:
            if not isinstance(cpu_freq, dict) or not cpu_freq:
                raise ValueError("cpu_freq는 {\"CPU 범위\": [최소, 최대]} 매핑입니다")
            settings["cpu_freq"] = {str(spec): rng for spec, rng in cpu_freq.items()}
            for spec, rng in settings["cpu_freq"].items():
                check_range(rng, f"cpu_freq {spec}")
        v["settings"] = settings
        requests = v.get("requests")
        if not isinstance(requests, list) or not requests:
            raise ValueError(f"변형 {name}에 요청이 없습니다")
        v["requests"] = [str((base / r).resolve()) for r in requests]
        missing = [r for r in v["requests"] if not Path(r).is_file()]
        if missing:
            raise ValueError(f"요청 파일이 없습니다: {missing}")
    return plan


def explicit_targets(plan, available):
    """변형별 설정을 펼친다. 한 변형 안에서 CPU 범위가 겹치면 거부한다."""
    out = {}
    for v in plan["variants"]:
        seen = {}
        for spec in v["settings"].get("cpu_freq", {}):
            for cpu in parse_cpu_list(spec, available):
                if cpu in seen:
                    raise ValueError(f"변형 {v['name']}: CPU {cpu}가 {seen[cpu]}와 {spec}에 겹칩니다")
                seen[cpu] = spec
        out[v["name"]] = expand(v["settings"], available)
    return out


def schedule(plan):
    rng = random.Random(plan.get("seed", 1))
    order = []
    for _ in range(plan["rounds"]):
        names = [v["name"] for v in plan["variants"]]
        rng.shuffle(names)
        order.append(names)
    return order


# ----- 알림 -----

def variant_label(variant):
    return f"{variant['name']} ({variant['label']})" if variant.get("label") else variant["name"]


BATTERY_STATUS = {"Charging": "충전 중", "Discharging": "방전 중", "Full": "완충", "Not charging": "충전 안 함"}


def power_text(power):
    if not power:
        return "미기록"
    adapter = {True: "어댑터 연결", False: "어댑터 없음"}.get(power.get("adapter_online"), "어댑터 ?")
    battery = power.get("battery_percent")
    status = power.get("battery_status")
    status = BATTERY_STATUS.get(status, status or "")
    return f"{adapter}, 배터리 {battery if battery is not None else '?'}% {status}".strip()


def ghz(khz):
    return f"{khz / 1_000_000:g}"


def settings_text(settings):
    parts = []
    if "no_turbo" in settings:
        parts.append("터보 끔 (no_turbo=1)" if settings["no_turbo"] else "터보 켬 (no_turbo=0)")
    for spec, (lo, hi) in (settings.get("cpu_freq") or {}).items():
        parts.append(f"코어 클럭 {spec}: {ghz(lo)}~{ghz(hi)} GHz")
    for key, name in (("pl1_w", "PL1"), ("pl2_w", "PL2")):
        if key in settings:
            parts.append(f"{name} {settings[key]:g} W")
    if "uncore_khz" in settings:
        lo, hi = settings["uncore_khz"]
        parts.append(f"언코어 클럭 {ghz(lo)}~{ghz(hi)} GHz")
    return ", ".join(parts) or "설정 변경 없음 (시작 값)"


def repeats_text(plan):
    values = set()
    for v in plan["variants"]:
        for r in v["requests"]:
            try:
                values.add((yaml.safe_load(Path(r).read_text(encoding="utf-8")) or {}).get("repeat"))
            except (OSError, yaml.YAMLError):
                values.add(None)
    return ", ".join(f"{x}회" if x is not None else "?" for x in sorted(values, key=lambda x: (x is None, x)))


def minutes(seconds):
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h}시간 {m}분" if h else f"{m}분 {s}초"


def run_line(run):
    parts = [f"{row.get('test')} t{row.get('threads')} {notify.number(row.get('avg_ts'), '')}" for row in run.get("rows", [])]
    clock = run.get("clock_mhz")
    tail = f", {clock:.0f} MHz" if clock else ""
    mark = "통과" if run["control"]["ok"] else "실패: " + "; ".join(run["control"]["reasons"])
    return f"{run['label']}: {' / '.join(parts) + ' tok/s' if parts else '결과 없음'}{tail} ({mark})"


def send_card(settings, title, state, fields, url, everyone, meta=None):
    text = f"{title}\n" + "\n".join(f"{k}: {v}" for k, v, _ in fields)
    try:
        card = notify.embed(title, state, fields, meta)
        card["url"] = url
    except Exception as exc:
        print(f"임베드 생성 실패: {type(exc).__name__}", file=sys.stderr, flush=True)
        card = None
    notify.send(settings, text, everyone=everyone, embed=card)


# ----- 실행 -----

class Runner:
    def __init__(self, plan, settings, fs=None, run_fn=None, clock=time.monotonic, out_root=None):
        self.plan, self.settings = plan, settings
        self.fs = fs or Sysfs()
        self.run_fn = run_fn or worker.run_request
        self.clock = clock
        self.variants = {v["name"]: v for v in plan["variants"]}
        self.root = Path(out_root or Path(settings.get("work_dir", "work")) / "control")
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        self.out = self.root / f"{stamp}-issue{plan['issue']}"
        self.url = ISSUE_URL.format(plan["issue"])
        self.baseline = None
        self.failures = 0
        self.runs_done = 0
        self.runs_with_data = 0

    def tag(self):
        return f"#{self.plan['issue']}"

    def preflight(self):
        """시작 알림 전에 끝낸다. 실패하면 아무 설정도 바꾸지 않고 멈춘다."""
        active = self.root / ACTIVE
        if active.exists():
            raise RuntimeError(f"앞 실행이 설정을 복원하지 못했을 수 있습니다: {active}\n"
                               f"python3 src/control_run.py --restore {active} 로 되돌린 뒤 다시 실행하세요")
        self.explicit = explicit_targets(self.plan, self.fs.cpus())
        self.paths = sorted({p for t in self.explicit.values() for p in t})
        baseline = read_paths(self.fs, self.paths)
        unreadable = [short(p) for p, v in baseline.items() if v is None]
        if unreadable:
            raise RuntimeError(f"읽을 수 없는 설정이 있습니다: {unreadable}")
        try:
            write_all(self.fs, baseline)
        except Exception as exc:
            raise RuntimeError(f"설정을 쓸 수 없습니다 (sudo -n 권한이나 잠금 확인): {type(exc).__name__}: {exc}")
        self.baseline = baseline
        self.meta = {**worker.code_version(), "cpu_governor": self.fs.read(f"{CPU}/cpu0/cpufreq/scaling_governor")}

    def target_for(self, name):
        target = copy.deepcopy(self.baseline)
        target.update(self.explicit[name])
        return target

    def restore(self):
        """하나가 실패해도 나머지를 복원한다. 복원 중에는 Ctrl+C와 SIGTERM을 무시한다."""
        if self.baseline is None:
            return True, []
        old = {}
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                old[sig] = signal.signal(sig, signal.SIG_IGN)
            except ValueError:
                pass
        try:
            failed = write_all(self.fs, self.baseline, keep_going=True)
            bad = mismatches(self.baseline, read_paths(self.fs, self.paths))
            problems = failed + [f"{short(p)} 값 다름" for p in bad if not any(p in f for f in failed)]
        except Exception as exc:
            problems = [f"복원 중 오류 ({type(exc).__name__})"]
        finally:
            for sig, handler in old.items():
                signal.signal(sig, handler)
        if not problems:
            (self.root / ACTIVE).unlink(missing_ok=True)
        else:
            print(f"설정 복원 실패: {problems}", file=sys.stderr, flush=True)
        return not problems, problems

    def run_variant(self, rnd, name):
        variant = self.variants[name]
        write_all(self.fs, self.target_for(name))
        results = []
        for request in variant["requests"]:
            before = snapshot(self.fs, self.paths)
            started = self.clock()
            stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
            req_id = f"{stamp}-issue{self.plan['issue']}-r{rnd:02d}-{name}-{Path(request).stem}"
            error = None
            try:
                self.run_fn(request, self.settings, req_id=req_id)
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
            after = snapshot(self.fs, self.paths)
            folder = Path(self.settings.get("work_dir", "work")) / "results" / req_id
            meta = self.read_meta(folder)
            check = control_check(self.explicit[name], before, after, None if error else meta)
            if error:
                check["ok"] = False
                check["reasons"].append(f"측정 실패 ({error})")
            conditions = meta.get("cpu_monitor", {}).get("conditions", [])
            temps = [c.get("temperature") or {} for c in conditions]
            clocks = [c.get("frequency", {}).get("mean_sample_avg_mhz") for c in conditions]
            clocks = [c for c in clocks if c]
            run = {"round": rnd, "variant": name, "request": request, "req_id": req_id,
                   "label": Path(request).stem, "seconds": round(self.clock() - started, 1),
                   "target": self.explicit[name], "before": before, "after": after, "control": check,
                   "rows": worker.read_results(folder),
                   "temp_mean_c": [t.get("mean_c") for t in temps if t.get("mean_c") is not None],
                   "temp_max_c": [t.get("max_c") for t in temps if t.get("max_c") is not None],
                   "clock_mhz": sum(clocks) / len(clocks) if clocks else None}
            with (self.out / "runs.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(run, ensure_ascii=False) + "\n")
            self.runs_done += 1
            if meta.get("ok") and not error:
                self.runs_with_data += 1
            if not check["ok"]:
                self.failures += 1
            results.append(run)
        return results

    @staticmethod
    def read_meta(folder):
        try:
            return json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def notify_round(self, rnd, order, runs, started):
        total = self.plan["rounds"]
        elapsed = self.clock() - started
        eta = elapsed / rnd * (total - rnd)
        fields = [("순서", " → ".join(variant_label(self.variants[n]) for n in order), False)]
        for name in order:
            lines = [run_line(r) for r in runs if r["variant"] == name]
            fields.append((f"변형 {variant_label(self.variants[name])}", "\n".join(lines), False))
        delta = [r["control"]["throttle_delta"] for r in runs]
        fields.append(("열 제한 증가", f"패키지 +{sum(d['package'] for d in delta)}회, "
                                  f"코어 +{sum(d['core'] for d in delta)}회", True))
        means = [t for r in runs for t in r["temp_mean_c"]]
        maxes = [t for r in runs for t in r["temp_max_c"]]
        temp = f"{sum(means) / len(means):.1f} / {max(maxes):.0f} °C" if means and maxes else "미기록"
        fields += [("온도 평균 / 최고", temp, True),
                   ("전원", power_text(runs[-1]["after"]["power"] if runs else {}), True),
                   ("경과 / 남은 예상", f"{minutes(elapsed)} / {minutes(eta)}", True),
                   ("누적 통제 실패", f"{self.failures} / {self.runs_done} 실행", True)]
        state = "done" if all(r["control"]["ok"] for r in runs) else "partial"
        send_card(self.settings, f"{self.tag()} 라운드 {rnd}/{total}", state, fields, self.url, everyone=False,
                  meta=self.meta)

    def notify_start(self, order):
        variants = "\n".join(f"{variant_label(v)}: {settings_text(v.get('settings') or {})} / 요청 {len(v['requests'])}개"
                             for v in self.plan["variants"])
        counts = {len(v["requests"]) for v in self.plan["variants"]}
        total = sum(len(v["requests"]) for v in self.plan["variants"])
        per_round = (f"{total}개 (변형 {len(self.plan['variants'])} × 요청 {counts.pop()}개)" if len(counts) == 1
                     else f"{total}개")
        fields = [("실험 이슈", self.url, False), ("라운드", self.plan["rounds"], True),
                  ("라운드당 요청", per_round, True), ("요청마다 반복", repeats_text(self.plan), True),
                  ("시드", self.plan.get("seed", 1), True), ("변형", variants, False),
                  ("1라운드 순서", " → ".join(order[0]), True),
                  ("전원", power_text(snapshot(self.fs, self.paths)["power"]), True)]
        send_card(self.settings, f"{self.tag()} 통제 실험 시작", "start", fields, self.url, everyone=True,
                  meta=self.meta)

    def notify_end(self, state, done_rounds, started, note, restored, problems):
        fields = [("결과", state, True), ("완료 라운드", f"{done_rounds}/{self.plan['rounds']}", True),
                  ("통제 실패", f"{self.failures} / {self.runs_done} 실행", True),
                  ("소요 시간", minutes(self.clock() - started), True),
                  ("설정 복원", "확인됨" if restored else "실패: " + "; ".join(problems), not problems),
                  ("결과 폴더", str(self.out), False)]
        if note:
            fields.append(("사유", note, False))
        color = state if state in notify.COLORS else "failed"
        send_card(self.settings, f"{self.tag()} 통제 실험 종료", color, fields, self.url, everyone=True,
                  meta=getattr(self, "meta", None))

    def final_state(self):
        if self.runs_done and not self.runs_with_data:
            return "failed"
        return "partial" if self.failures else "done"

    def run(self):
        self.preflight()
        self.out.mkdir(parents=True)
        (self.out / "plan.yaml").write_text(yaml.safe_dump(self.plan, allow_unicode=True), encoding="utf-8")
        record = json.dumps({"baseline": self.baseline, "folder": str(self.out)})
        (self.out / "baseline.json").write_text(record, encoding="utf-8")
        (self.root / ACTIVE).write_text(record, encoding="utf-8")
        order = schedule(self.plan)
        started, done, state, note = self.clock(), 0, "done", None
        restored, problems = False, ["복원 전에 멈춤"]
        try:
            self.notify_start(order)
            for rnd, names in enumerate(order, 1):
                runs = []
                for name in names:
                    runs += self.run_variant(rnd, name)
                done = rnd
                self.notify_round(rnd, names, runs, started)
            state = self.final_state()
        except BaseException as exc:
            state, note = "failed", f"{type(exc).__name__}: {exc}"
            raise
        finally:
            try:
                restored, problems = self.restore()
            finally:
                (self.out / "summary.json").write_text(json.dumps(
                    {"issue": self.plan["issue"], "state": state, "rounds_done": done, "runs": self.runs_done,
                     "control_failures": self.failures, "restored": restored, "restore_problems": problems,
                     "order": order}, ensure_ascii=False), encoding="utf-8")
                self.notify_end(state, done, started, note, restored, problems)
        return state


def restore_from(path, fs=None):
    fs = fs or Sysfs()
    record = json.loads(Path(path).read_text(encoding="utf-8"))
    baseline = record.get("baseline", record)
    failed = write_all(fs, baseline, keep_going=True)
    bad = mismatches(baseline, read_paths(fs, list(baseline)))
    if not failed and not bad:
        active = Path(path) if Path(path).name == ACTIVE else Path(path).parent.parent / ACTIVE
        active.unlink(missing_ok=True)
        print("설정을 복원했습니다")
        return 0
    print(f"복원 실패: {failed + [short(p) for p in bad]}", file=sys.stderr)
    return 1


def stop_on_term(*_):
    raise SystemExit("SIGTERM")


def main(argv=None):
    parser = argparse.ArgumentParser(description="통제 실험 실행기")
    parser.add_argument("plan", nargs="?")
    parser.add_argument("--settings", default="settings.yaml")
    parser.add_argument("--dry-run", action="store_true", help="설정을 바꾸지 않고 라운드 순서만 보여 준다")
    parser.add_argument("--restore", metavar="BASELINE_JSON", help="저장된 기준값으로 설정을 되돌린다")
    args = parser.parse_args(argv)
    if args.restore:
        return restore_from(args.restore)
    if not args.plan:
        parser.error("plan 파일이 필요합니다")
    plan = load_plan(args.plan)
    if args.dry_run:
        for rnd, names in enumerate(schedule(plan), 1):
            print(f"라운드 {rnd}: {' → '.join(names)}")
        return 0
    settings = notify.with_shared_webhook(worker.load_yaml(args.settings))
    signal.signal(signal.SIGTERM, stop_on_term)
    try:
        return 0 if Runner(plan, settings).run() == "done" else 1
    except (RuntimeError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

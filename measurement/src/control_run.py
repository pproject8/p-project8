"""통제 실험 실행기 (#85). 변형마다 시스템 설정을 바꿔 가며 요청을 라운드마다 번갈아 실행한다.

사용: python3 src/control_run.py plan.yaml [--settings settings.yaml] [--dry-run]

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

ISSUE_URL = "https://github.com/pproject8/p-project8/issues/{}"
CPU = "sys/devices/system/cpu"
UNCORE = f"{CPU}/intel_uncore_frequency/package_00_die_00"
RAPL_ZONES = ("sys/class/powercap/intel-rapl:0", "sys/class/powercap/intel-rapl-mmio:0")
KNOBS = ("no_turbo", "cpu_freq", "pl1_w", "pl2_w", "uncore_khz")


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


def cpu_ids(spec):
    out = []
    for part in str(spec).split(","):
        lo, _, hi = part.partition("-")
        out.extend(range(int(lo), int(hi or lo) + 1))
    return out


def as_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# ----- 설정 읽기와 쓰기 -----

def read_knobs(fs, knobs, cpu_specs=()):
    state = {}
    if "no_turbo" in knobs:
        state["no_turbo"] = as_int(fs.read(f"{CPU}/intel_pstate/no_turbo"))
    if "cpu_freq" in knobs:
        state["cpu_freq"] = {spec: [as_int(fs.read(f"{CPU}/cpu{cpu_ids(spec)[0]}/cpufreq/scaling_{k}_freq"))
                                    for k in ("min", "max")] for spec in cpu_specs}
    for key, idx in (("pl1_w", 0), ("pl2_w", 1)):
        if key in knobs:
            uw = as_int(fs.read(f"{RAPL_ZONES[0]}/constraint_{idx}_power_limit_uw"))
            state[key] = None if uw is None else uw / 1_000_000
    if "uncore_khz" in knobs:
        state["uncore_khz"] = [as_int(fs.read(f"{UNCORE}/{k}_freq_khz")) for k in ("min", "max")]
    return state


def write_range(fs, min_path, max_path, lo, hi):
    """새 최소가 지금 최대보다 크면 최대를 먼저 써야 커널이 거부하지 않는다."""
    current_max = as_int(fs.read(max_path))
    order = [(max_path, hi), (min_path, lo)] if current_max is not None and lo > current_max else \
        [(min_path, lo), (max_path, hi)]
    for path, value in order:
        fs.write(path, int(value))


def apply_knobs(fs, target):
    if "no_turbo" in target:
        fs.write(f"{CPU}/intel_pstate/no_turbo", int(target["no_turbo"]))
    for spec, (lo, hi) in target.get("cpu_freq", {}).items():
        for cpu in cpu_ids(spec):
            base = f"{CPU}/cpu{cpu}/cpufreq"
            write_range(fs, f"{base}/scaling_min_freq", f"{base}/scaling_max_freq", lo, hi)
    for key, idx in (("pl1_w", 0), ("pl2_w", 1)):
        if key in target:
            for zone in RAPL_ZONES:
                if fs.path(f"{zone}/constraint_{idx}_power_limit_uw").exists():
                    fs.write(f"{zone}/constraint_{idx}_power_limit_uw", int(round(target[key] * 1_000_000)))
    if "uncore_khz" in target:
        lo, hi = target["uncore_khz"]
        write_range(fs, f"{UNCORE}/min_freq_khz", f"{UNCORE}/max_freq_khz", lo, hi)


def mismatches(expected, actual):
    bad = []
    for key, value in expected.items():
        got = actual.get(key)
        if key == "cpu_freq":
            bad += [f"cpu_freq {s}" for s, v in value.items() if (got or {}).get(s) != list(v)]
        elif isinstance(value, (list, tuple)):
            if list(got or []) != list(value):
                bad.append(key)
        elif got is None or abs(float(got) - float(value)) > 1e-6:
            bad.append(key)
    return bad


# ----- 통제 확인 -----

def snapshot(fs, knobs, cpu_specs):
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
    return {"time": datetime.datetime.now().isoformat(timespec="seconds"), "knobs": read_knobs(fs, knobs, cpu_specs),
            "rapl_uw": rapl, "throttle": counters, "power": power,
            "uncore_current_khz": as_int(fs.read(f"{UNCORE}/current_freq_khz")),
            "loadavg_1m": float(load[0]) if load else None}


def throttle_delta(before, after):
    delta = {k: after["throttle"][k] - v for k, v in before["throttle"].items()
             if v is not None and after["throttle"].get(k) is not None}
    package = max((d for k, d in delta.items() if k.endswith("package_throttle_count")), default=0)
    core = sum(d for k, d in delta.items() if k.endswith("core_throttle_count"))
    return {"package": package, "core": core}


def control_check(target, before, after):
    reasons = [f"설정 다름: {k}" for k in mismatches(target, before["knobs"])]
    reasons += [f"측정 중 바뀜: {k}" for k in mismatches(before["knobs"], after["knobs"])]
    if before["rapl_uw"] != after["rapl_uw"]:
        reasons.append("측정 중 전력 한도 바뀜")
    delta = throttle_delta(before, after)
    if delta["package"] or delta["core"]:
        reasons.append(f"열 제한 패키지 +{delta['package']}회, 코어 +{delta['core']}회")
    return {"ok": not reasons, "reasons": reasons, "throttle_delta": delta}


# ----- 계획 -----

def load_plan(path):
    plan = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    base = Path(path).parent
    if not isinstance(plan.get("issue"), int) or not isinstance(plan.get("rounds"), int) or plan["rounds"] < 1:
        raise ValueError("issue와 rounds(1 이상)는 정수여야 합니다")
    names = set()
    for v in plan.get("variants") or []:
        if not v.get("name") or v["name"] in names:
            raise ValueError("변형마다 서로 다른 name이 필요합니다")
        names.add(v["name"])
        unknown = set(v.get("settings") or {}) - set(KNOBS)
        if unknown:
            raise ValueError(f"알 수 없는 설정: {sorted(unknown)}")
        v["requests"] = [str((base / r).resolve()) for r in v.get("requests") or []]
        if not v["requests"]:
            raise ValueError(f"변형 {v['name']}에 요청이 없습니다")
    if len(names) < 1:
        raise ValueError("variants가 비어 있습니다")
    return plan


def touched(plan):
    knobs = {k for v in plan["variants"] for k in (v.get("settings") or {})}
    specs = sorted({s for v in plan["variants"] for s in (v.get("settings") or {}).get("cpu_freq", {})})
    return knobs, specs


def target_for(variant, baseline):
    """변형에 없는 설정은 시작 때 값으로 되돌려 앞 변형의 설정이 남지 않게 한다."""
    target = json.loads(json.dumps(baseline))
    for key, value in (variant.get("settings") or {}).items():
        if key == "cpu_freq":
            target["cpu_freq"].update({s: list(r) for s, r in value.items()})
        else:
            target[key] = value
    return target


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


def power_text(power):
    if not power:
        return "미기록"
    adapter = {True: "어댑터 연결", False: "어댑터 없음"}.get(power.get("adapter_online"), "어댑터 ?")
    battery = power.get("battery_percent")
    return f"{adapter}, 배터리 {battery if battery is not None else '?'}% {power.get('battery_status') or ''}".strip()


def minutes(seconds):
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h}시간 {m}분" if h else f"{m}분 {s}초"


def run_line(run):
    parts = []
    for row in run.get("rows", []):
        parts.append(f"{row.get('test')} {notify.number(row.get('avg_ts'), '')}")
    clock = run.get("clock_mhz")
    tail = f", {clock:.0f} MHz" if clock else ""
    mark = "통과" if run["control"]["ok"] else "실패: " + "; ".join(run["control"]["reasons"])
    return f"{run['label']}: {' / '.join(parts) or '결과 없음'} tok/s{tail} ({mark})"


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
        self.knobs, self.cpu_specs = touched(plan)
        self.variants = {v["name"]: v for v in plan["variants"]}
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        root = Path(out_root or Path(settings.get("work_dir", "work")) / "control")
        self.out = root / f"{stamp}-issue{plan['issue']}"
        self.url = ISSUE_URL.format(plan["issue"])
        self.baseline = None
        self.failures = 0
        self.runs_done = 0

    def tag(self):
        return f"#{self.plan['issue']}"

    def restore(self):
        if self.baseline is None:
            return True
        apply_knobs(self.fs, self.baseline)
        bad = mismatches(self.baseline, read_knobs(self.fs, self.knobs, self.cpu_specs))
        if bad:
            print(f"설정 복원 확인 실패: {bad}", file=sys.stderr, flush=True)
        return not bad

    def run_variant(self, rnd, name):
        variant = self.variants[name]
        target = target_for(variant, self.baseline)
        apply_knobs(self.fs, target)
        results = []
        for request in variant["requests"]:
            before = snapshot(self.fs, self.knobs, self.cpu_specs)
            started = self.clock()
            stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
            req_id = f"{stamp}-issue{self.plan['issue']}-r{rnd:02d}-{name}-{Path(request).stem}"
            error = None
            try:
                self.run_fn(request, self.settings, req_id=req_id)
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
            after = snapshot(self.fs, self.knobs, self.cpu_specs)
            check = control_check(target, before, after)
            if error:
                check["ok"] = False
                check["reasons"].append(f"측정 실패 ({error})")
            folder = Path(self.settings.get("work_dir", "work")) / "results" / req_id
            meta = self.read_meta(folder)
            conditions = meta.get("cpu_monitor", {}).get("conditions", [])
            temps = [c.get("temperature") or {} for c in conditions]
            clocks = [c.get("frequency", {}).get("mean_sample_avg_mhz") for c in conditions]
            clocks = [c for c in clocks if c]
            run = {"round": rnd, "variant": name, "request": request, "req_id": req_id,
                   "label": Path(request).stem, "seconds": round(self.clock() - started, 1),
                   "target": target, "before": before, "after": after, "control": check,
                   "rows": worker.read_results(folder),
                   "temp_mean_c": [t.get("mean_c") for t in temps if t.get("mean_c") is not None],
                   "temp_max_c": [t.get("max_c") for t in temps if t.get("max_c") is not None],
                   "clock_mhz": sum(clocks) / len(clocks) if clocks else None}
            with (self.out / "runs.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(run, ensure_ascii=False) + "\n")
            self.runs_done += 1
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
        send_card(self.settings, f"{self.tag()} 라운드 {rnd}/{total}", state, fields, self.url, everyone=False)

    def notify_start(self, order):
        variants = "\n".join(f"{variant_label(v)}: {json.dumps(v.get('settings') or {}, ensure_ascii=False)}"
                             f" / 요청 {len(v['requests'])}개" for v in self.plan["variants"])
        fields = [("실험 이슈", self.url, False), ("라운드", self.plan["rounds"], True),
                  ("라운드당 실행", sum(len(v["requests"]) for v in self.plan["variants"]), True),
                  ("시드", self.plan.get("seed", 1), True), ("변형", variants, False),
                  ("1라운드 순서", " → ".join(order[0]), True),
                  ("전원", power_text(snapshot(self.fs, self.knobs, self.cpu_specs)["power"]), True)]
        send_card(self.settings, f"{self.tag()} 통제 실험 시작", "start", fields, self.url, everyone=True)

    def notify_end(self, state, done_rounds, started, note, restored):
        fields = [("결과", state, True), ("완료 라운드", f"{done_rounds}/{self.plan['rounds']}", True),
                  ("통제 실패", f"{self.failures} / {self.runs_done} 실행", True),
                  ("소요 시간", minutes(self.clock() - started), True),
                  ("설정 복원", "확인됨" if restored else "확인 실패, 직접 확인 필요", True),
                  ("결과 폴더", str(self.out), False)]
        if note:
            fields.append(("사유", note, False))
        color = state if state in notify.COLORS else "failed"
        send_card(self.settings, f"{self.tag()} 통제 실험 종료", color, fields, self.url, everyone=True)

    def run(self):
        self.out.mkdir(parents=True)
        (self.out / "plan.yaml").write_text(yaml.safe_dump(self.plan, allow_unicode=True), encoding="utf-8")
        order = schedule(self.plan)
        self.baseline = read_knobs(self.fs, self.knobs, self.cpu_specs)
        (self.out / "baseline.json").write_text(json.dumps(self.baseline), encoding="utf-8")
        started, done, state, note = self.clock(), 0, "done", None
        self.notify_start(order)
        try:
            for rnd, names in enumerate(order, 1):
                runs = []
                for name in names:
                    runs += self.run_variant(rnd, name)
                done = rnd
                self.notify_round(rnd, names, runs, started)
            if self.failures:
                state = "partial"
        except BaseException as exc:
            state, note = "failed", f"{type(exc).__name__}: {exc}"
            raise
        finally:
            restored = self.restore()
            (self.out / "summary.json").write_text(json.dumps(
                {"issue": self.plan["issue"], "state": state, "rounds_done": done, "runs": self.runs_done,
                 "control_failures": self.failures, "restored": restored, "order": order}, ensure_ascii=False),
                encoding="utf-8")
            self.notify_end(state, done, started, note, restored)
        return state


def stop_on_term(*_):
    raise SystemExit("SIGTERM")


def main(argv=None):
    parser = argparse.ArgumentParser(description="통제 실험 실행기")
    parser.add_argument("plan")
    parser.add_argument("--settings", default="settings.yaml")
    parser.add_argument("--dry-run", action="store_true", help="설정을 바꾸지 않고 라운드 순서만 보여 준다")
    args = parser.parse_args(argv)
    plan = load_plan(args.plan)
    if args.dry_run:
        for rnd, names in enumerate(schedule(plan), 1):
            print(f"라운드 {rnd}: {' → '.join(names)}")
        return 0
    settings = notify.with_shared_webhook(worker.load_yaml(args.settings))
    signal.signal(signal.SIGTERM, stop_on_term)
    return 0 if Runner(plan, settings).run() == "done" else 1


if __name__ == "__main__":
    sys.exit(main())

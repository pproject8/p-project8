import csv
import datetime
import getpass
import hashlib
import io
import json
import os
import platform
import random
import shutil
import subprocess
import sys
import time
from pathlib import Path

import yaml
import notify
from cpu_monitor import MONITOR_FIELDS, run_monitored
from power_monitor import attach_token_energy
from cpu_affinity import validate_cpus
from ttft import run_ttft, validate_options, METHOD as TTFT_METHOD
from model_loading import validate_loading, check_cold_cache_ready, run_loading, METHOD as LOADING_METHOD

LOADING_FIELDS = ["request_id", "order", "test", "threads", "repeat", "status",
                  "startup_to_warmup_s", "lower_bound_s", "upper_bound_s"]

FIELDS = ["request_id", "time", "cpu", "build", "model", "threads",
          "repeat", "test", "avg_ts", "stddev_ts", "order"]


def load_yaml(path):
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def as_list(x):
    return x if isinstance(x, list) else [x]


def build_combos(req):
    return [(p, n, t, mode, cpus) for p, n, t in make_combos(req)
            for mode in req.get('load_mode', ['auto'])
            for cpus in req.get('cpus', [None])]


def validate_warmup(req):
    w = req.get("warmup_s", 0)
    if isinstance(w, bool) or not isinstance(w, int) or w < 0:
        raise ValueError("warmup_s는 0 이상의 정수여야 합니다")


# 측정 조건과 무관하게 무거운 고정 부하로 터보 구간을 소진한다 (#64).
WARMUP_PROMPT = 512


def run_warmup(bench, model, req, seconds, log, clock=time.monotonic):
    threads = max(as_list(req["threads"]))
    cmd = [str(bench), "-m", str(model), "-p", str(WARMUP_PROMPT), "-n", "0",
           "-t", str(threads), "-r", "1", "-o", "csv"]
    log.write(f"[warmup] {seconds}초 이상: {' '.join(cmd)}\n")
    start, runs, status = clock(), 0, "ok"
    while clock() - start < seconds:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=seconds + 600)
        runs += 1
        if result.returncode != 0:
            # 즉시 실패하는 벤치를 시간이 찰 때까지 반복 호출하지 않는다.
            status = "failed"
            log.write(f"  워밍업 실패 (종료 코드 {result.returncode})\n{result.stderr}\n")
            break
    log.flush()
    return {"requested_s": seconds, "elapsed_s": round(clock() - start, 3), "runs": runs,
            "threads": threads, "prompt_tokens": WARMUP_PROMPT, "status": status}


def make_combos(req):
    combos = []
    for t in as_list(req["threads"]):
        for p in as_list(req["prompt_tokens"]):
            combos.append((p, 0, t))
        for n in as_list(req["gen_tokens"]):
            combos.append((0, n, t))
    return combos


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def read_first_line(path):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return None


def system_info():
    info = {
        "kernel": platform.release(),
        "machine": platform.machine(),
        "logical_cpus": os.cpu_count(),
    }
    governor = read_first_line("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor")
    if governor:
        info["cpu_governor"] = governor
    if hasattr(os, "getloadavg"):
        info["loadavg_at_start"] = [round(x, 2) for x in os.getloadavg()]
    return info


def code_version():
    """Record the checkout used for this request, independently of llama.cpp."""
    source_dir = Path(__file__).resolve().parent
    try:
        commit = subprocess.check_output(
            ["git", "-C", str(source_dir), "rev-parse", "HEAD"],
            text=True, stderr=subprocess.DEVNULL, timeout=5,
        ).strip()
        changes = subprocess.check_output(
            ["git", "-C", str(source_dir), "status", "--porcelain", "--", ".."],
            text=True, stderr=subprocess.DEVNULL, timeout=5,
        ).strip()
        return {"pipeline_commit": commit, "pipeline_dirty": bool(changes)}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {"pipeline_commit": None, "pipeline_dirty": None}


def parse_rows(stdout, req_id, repeat, order):
    rows = []
    for r in csv.DictReader(io.StringIO(stdout)):
        n_p, n_g = int(r["n_prompt"]), int(r["n_gen"])
        test = f"pp{n_p}" if n_g == 0 else f"tg{n_g}"
        rows.append({
            "request_id": req_id,
            "time": r["test_time"],
            "cpu": r["cpu_info"],
            "build": r["build_commit"],
            "model": Path(r["model_filename"]).name,
            "threads": r["n_threads"],
            "repeat": repeat,
            "test": test,
            "avg_ts": r["avg_ts"],
            "stddev_ts": r["stddev_ts"],
            "order": order,
        })
    return rows


def append_rows(path, rows, fields=FIELDS):
    with open(path, "a", newline="", encoding="utf-8") as f:
        csv.DictWriter(f, fieldnames=fields).writerows(rows)


def write_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def run_request(request_path, settings, req_id=None, on_condition_failed=None, on_start=None):
    request_path = Path(request_path)
    req = load_yaml(request_path)
    validate_loading(req)
    validate_options(req,settings)
    validate_warmup(req)
    validate_cpus(req)
    cpu_fields = ['cpus'] if 'cpus' in req else []
    fields=FIELDS+(['load_mode'] if 'load_mode' in req else [])+cpu_fields
    loading_fields = LOADING_FIELDS + cpu_fields

    bench = Path(settings["bench_path"])
    model = Path(settings["models_dir"]) / req["model"]
    for p in (bench, model):
        if not p.exists():
            raise FileNotFoundError(f"파일을 찾을 수 없습니다: {p}")
    check_cold_cache_ready(req, settings)

    started = datetime.datetime.now()
    req_id = req_id or f"{started:%Y%m%d-%H%M%S}-{req.get('name', request_path.stem)}"
    out_dir = Path(settings.get("work_dir", "work")) / "results" / req_id
    out_dir.mkdir(parents=True)

    shutil.copy(request_path, out_dir / "request.yaml")
    results_csv = out_dir / "results.csv"
    with open(results_csv, "w", newline="", encoding="utf-8") as f:
        csv.DictWriter(f, fieldnames=fields).writeheader()
    monitor_csv = out_dir / "monitor.csv"
    with monitor_csv.open("w", newline="", encoding="utf-8") as f:
        csv.DictWriter(f, fieldnames=MONITOR_FIELDS + cpu_fields).writeheader()

    loading_csv = out_dir / "loading.csv"
    with loading_csv.open("w", newline="", encoding="utf-8") as f:
        csv.DictWriter(f, fieldnames=loading_fields).writeheader()

    def save_loading(context, summary):
        loading = summary.get("loading", {"status": "unavailable"})
        with loading_csv.open("a", newline="", encoding="utf-8") as f:
            csv.DictWriter(f, fieldnames=loading_fields).writerow({**context, **loading})
        return loading

    meta = {
        "request_id": req_id,
        "started": started.isoformat(timespec="seconds"),
        "finished": None,
        "bench_path": str(bench),
        "platform": platform.platform(),
        "python": platform.python_version(),
        **system_info(),
        **code_version(),
        "model_file": model.name,
        "model_size_bytes": model.stat().st_size,
        "model_sha256": sha256_file(model),
        "shuffle": bool(req.get("shuffle", False)),
        "seed": None,
        "ok": 0,
        "failed": 0,
        "loading_measurement": {
            "metric": "startup_to_warmup_s",
            "scope": "monotonic wall time before process launch to first observed llama-bench warmup progress marker; includes startup, backend, model, context and threadpool initialization",
            "precision": "upper bound at polling observation; lower_bound_s is previous observation start; no marker means null",
            "cache": "uncontrolled OS page cache; model hash is read before benchmark, so this is not a cold-load measurement",
            "repetitions": "once per condition process, not once per internal benchmark repetition",
            "conditions": [],
        },
        "cpu_monitor": {
            "backend": "linux_proc_stat" if sys.platform.startswith("linux") else "unsupported",
            "interval_seconds": 1.0,
            "percent_basis": "100% = one logical CPU fully utilized; may exceed 100%",
            "scope": "llama-bench process including loading, warmup and all internal repetitions; excludes child processes",
            "conditions": [],
            "io_and_faults": {
                "sources": "/proc/PID/io read_bytes,rchar and /proc/PID/stat minflt,majflt",
                "scope": "llama-bench process lifetime including loading and warmup; stat child fault fields are excluded; no manual process-tree aggregation",
                "read_bytes": "storage-layer bytes attributed to process, not RAM bandwidth or model-only bytes; cached reads may be zero",
                "rchar": "bytes returned through read-like syscalls including cache hits; not total mmap access bytes; do not subtract read_bytes to estimate cache hits",
                "faults": "minor faults do not require page loading from disk; major faults require page loading; counts are not disk requests or page-count times page-size bytes",
                "deltas": "first baseline zero before launch; each counter uses time since its own last valid observation, including gaps; interval and per-second rate stored separately",
                "final_sample": "counters read before reaping exited child; final_observed=false means last observed cumulative value, not confirmed lifetime total",
                "cache": "page cache unchanged; worker reads model hash before launching bench and may warm cache",
            },
            "memory": {
                "source": "/proc/PID/status", "unit": "bytes (proc kB multiplied by 1024)",
                "scope": "llama-bench process including resident shared/file-backed pages; excludes child processes and whole-system/cgroup totals",
                "fields": "VmRSS resident memory; VmHWM kernel-reported RSS high-water mark; VmSize virtual address space, not physical RAM; VmSwap private anonymous swap, excludes shmem swap",
                "accuracy": "kernel-reported approximate RSS accounting, sampled about once per second; brief peaks may be missed",
                "summary": "unweighted mean of valid RSS snapshots; observed RSS maximum and highest observed VmHWM are distinct; neither guarantees lifetime peak",
                "final_sample": "memory omitted after process exit to avoid treating released memory as zero usage",
            },
            "frequency": {
                "source": "/sys/devices/system/cpu/cpuN/cpufreq/scaling_cur_freq",
                "unit": "MHz (sysfs kHz divided by 1000)",
                "scope": "logical CPUs in sampled main-thread affinity, including idle CPUs; not utilization weighted",
                "interpretation": "driver-reported snapshots, not exact hardware clock or per-process effective frequency",
                "summary": "unweighted mean of valid sample CPU means; min/max across available CPU snapshots",
                "final_sample": "frequency omitted after process exit to avoid reporting post-exit idle clocks",
            },
        },
    }
    write_json(out_dir / "meta.json", meta)

    combos = build_combos(req)
    if req.get("shuffle"):
        meta["seed"] = req.get("seed", random.randrange(2 ** 32))
        random.Random(meta["seed"]).shuffle(combos)
    write_json(out_dir / "meta.json", meta)
    print(f"요청 {req_id}: 총 {len(combos)}개 조건")
    if on_start:
        on_start(req_id, req, len(combos), meta)

    def report_failure(context, mode, reason):
        if on_condition_failed:
            on_condition_failed({**context, "total": len(combos), "reason": reason,
                                 "load_mode": mode if 'load_mode' in req else None})

    with open(out_dir / "run.log", "w", encoding="utf-8") as log:
        if req.get("warmup_s", 0) > 0:
            print(f"워밍업 {req['warmup_s']}초 (결과 버림)", flush=True)
            meta["warmup"] = run_warmup(bench, model, req, req["warmup_s"], log)
            write_json(out_dir / "meta.json", meta)
        for i, (p, n, t, mode, cpus) in enumerate(combos, 1):
            cpu_label = f" cpus={cpus}" if cpus is not None else ""
            cmd = [str(bench), "-m", str(model), "-p", str(p), "-n", str(n),
                   "-t", str(t), "-r", str(req["repeat"]), "-o", "csv", "--progress"]
            if 'load_mode' in req:
                cmd.extend(['-lm',mode])
            if cpus is not None:
                cmd = ['taskset', '-c', cpus] + cmd
            log.write(f"[{i}/{len(combos)}] {' '.join(cmd)}\n")
            context = {"request_id": req_id, "order": i,
                       "test": f"pp{p}" if n == 0 else f"tg{n}",
                       "threads": t, "repeat": req["repeat"]}
            if cpus is not None:
                context['cpus'] = cpus
            try:
                result = run_monitored(cmd, monitor_csv, context,
                                       timeout=settings.get("condition_timeout_seconds", 3600))
            except subprocess.TimeoutExpired as exc:
                meta["cpu_monitor"]["conditions"].append(
                    getattr(exc, "monitor_summary", {**context, "status": "unavailable", "samples": 0}))
                loading = save_loading(context, getattr(exc, "monitor_summary", {}))
                meta["loading_measurement"]["conditions"].append({**context, **loading})
                if exc.stderr:
                    log.write(exc.stderr)
                meta["failed"] += 1
                log.write("  실패: 조건 실행 시간 초과\n")
                print(f"[{i}/{len(combos)}] 시간 초과: p={p} n={n} t={t}{cpu_label}")
                log.flush()
                write_json(out_dir / "meta.json", meta)
                report_failure(context, mode, "시간 초과")
                continue
            summary = getattr(result, "monitor_summary", {**context, "status": "unavailable", "samples": 0})
            meta["cpu_monitor"]["conditions"].append(summary)
            loading = save_loading(context, summary)
            meta["loading_measurement"]["conditions"].append({**context, **loading})
            if result.stderr:
                log.write(result.stderr + "\n")
            if loading.get("startup_to_warmup_s") is not None:
                print(f"[{i}/{len(combos)}] 준비 시간 {loading['startup_to_warmup_s']:.3f}초 (워밍업 직전까지)")
            if summary["status"] != "ok":
                log.write(f"  CPU 기록 상태: {summary['status']} {summary.get('error', '')}\n")
            if result.returncode != 0:
                meta["failed"] += 1
                log.write(f"  실패 (종료 코드 {result.returncode})\n{result.stderr}\n")
                log.flush()
                print(f"[{i}/{len(combos)}] 실패: p={p} n={n} t={t}{cpu_label}")
                write_json(out_dir / "meta.json", meta)
                report_failure(context, mode, f"종료 코드 {result.returncode}")
                continue

            rows = parse_rows(result.stdout, req_id, req["repeat"], i)
            for row in rows:
                if 'load_mode' in req:
                    row['load_mode'] = mode
                if cpus is not None:
                    row['cpus'] = cpus
            attach_token_energy(summary, rows)
            append_rows(results_csv, rows, fields)
            meta["ok"] += 1
            write_json(out_dir / "meta.json", meta)
            log.write("  성공\n")
            log.flush()
            for row in rows:
                print(f"[{i}/{len(combos)}] {row['test']} 스레드 {row['threads']}{cpu_label} "
                      f"{float(row['avg_ts']):.1f} ± {float(row['stddev_ts']):.1f}")

    # Run TPS -> TTFT -> load-only timing sequentially. A TTFT interrupt must
    # never start cache clearing, and either extra phase must preserve TPS.
    def run_extra(key,method,runner,request):
        def progress(info):
            meta[key]=info
            write_json(out_dir/'meta.json',meta)
        try:
            meta[key]=runner(request,settings,model,out_dir,req_id,on_progress=progress)
        except BaseException as exc:
            info=dict(meta.get(key,{}))
            info.update(measurement_method=method,
                        status='interrupted' if isinstance(exc,KeyboardInterrupt) else 'failed',
                        error=f'{type(exc).__name__}: {exc}',incomplete=True)
            info.setdefault('conditions',[])
            meta[key]=info
            if not isinstance(exc,Exception):
                raise

    try:
        ttft_req=dict(req)
        if req.get('shuffle'):
            ttft_req['seed']=meta['seed']
        if req.get('ttft',True):
            print('엔진 timing TTFT 측정 중 (TPS 이후, 조건별 워밍업 1회 제외)',flush=True)
        run_extra('ttft_measurement',TTFT_METHOD,run_ttft,ttft_req)
        print('모델 로딩 시간 측정 중 (TTFT 종료 후, 프로세스별 독립 반복)',flush=True)
        run_extra('model_loading',LOADING_METHOD,run_loading,req)
    finally:
        meta['finished']=datetime.datetime.now().isoformat(timespec='seconds')
        write_json(out_dir/'meta.json',meta)
        print('결과 폴더:',out_dir,flush=True)



def read_results(folder):
    try:
        with open(Path(folder) / "results.csv", newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))
    except (OSError, csv.Error, ValueError):
        # 알림용 요약이라 깨진 결과 파일 때문에 워커를 멈추지 않는다.
        return []


def outcome_from_meta(meta):
    if meta.get("ok", 0) == 0:
        return "failed"
    return "partial" if meta.get("failed") else "done"


def run_direct(request_path, settings):
    """개인 직접 실행에서만 알린다. 공용 워커는 team.process_one이 알린다 (#75)."""
    settings = notify.with_shared_webhook(settings)
    req = load_yaml(request_path)
    req_id = f"{datetime.datetime.now():%Y%m%d-%H%M%S}-{req.get('name', Path(request_path).stem)}"
    meta_path = Path(settings.get("work_dir", "work")) / "results" / req_id / "meta.json"
    started = None

    def on_start(ident, request, conditions, meta):
        nonlocal started
        started = time.monotonic()
        notify.notify_start(settings, ident, getpass.getuser(), request, conditions, meta)

    try:
        run_request(request_path, settings, req_id=req_id, on_start=on_start,
                    on_condition_failed=notify.risk_notifier(settings, req_id))
    except BaseException as exc:
        if started is not None:
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                meta = {}
            # 보조 측정 중 중단돼도 끝난 TPS는 공용 워커처럼 보존된 결과로 알린다.
            state = outcome_from_meta(meta) if meta.get("finished") else "failed"
            notify.notify_end(settings, req_id, state, started, f"{type(exc).__name__}: {exc}", meta,
                              rows=read_results(meta_path.parent))
        raise
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    notify.notify_end(settings, req_id, outcome_from_meta(meta), started, meta=meta,
                      rows=read_results(meta_path.parent))


if __name__ == "__main__":
    request = sys.argv[1] if len(sys.argv) > 1 else "config.yaml"
    run_direct(request, load_yaml("settings.yaml"))

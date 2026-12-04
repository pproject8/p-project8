import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import control_run as cr

CPU = "sys/devices/system/cpu"


def make_sysfs(root):
    def put(rel, value):
        p = Path(root) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"{value}\n")
    put(f"{CPU}/intel_pstate/no_turbo", 0)
    for cpu in range(16):
        put(f"{CPU}/cpu{cpu}/cpufreq/scaling_min_freq", 400000)
        put(f"{CPU}/cpu{cpu}/cpufreq/scaling_max_freq", 4700000 if cpu < 8 else 3400000)
        put(f"{CPU}/cpu{cpu}/thermal_throttle/package_throttle_count", 100)
        put(f"{CPU}/cpu{cpu}/thermal_throttle/core_throttle_count", 10)
    for zone in cr.RAPL_ZONES:
        put(f"{zone}/constraint_0_power_limit_uw", 28000000)
        put(f"{zone}/constraint_1_power_limit_uw", 64000000)
    put(f"{cr.UNCORE}/min_freq_khz", 400000)
    put(f"{cr.UNCORE}/max_freq_khz", 4000000)
    put("sys/class/power_supply/ADP1/type", "Mains")
    put("sys/class/power_supply/ADP1/online", 1)
    put("sys/class/power_supply/BAT1/type", "Battery")
    put("sys/class/power_supply/BAT1/capacity", 85)
    put("sys/class/power_supply/BAT1/status", "Charging")
    put("proc/loadavg", "0.20 0.30 0.40 1/100 123")
    return put


def strict_writer(path, value):
    """커널처럼 최소가 최대를 넘는 쓰기를 거부한다."""
    path = Path(path)
    name = path.name
    if name in ("scaling_min_freq", "min_freq_khz"):
        other = path.with_name(name.replace("min", "max"))
        if int(value) > int(other.read_text()):
            raise OSError("min > max")
    if name in ("scaling_max_freq", "max_freq_khz"):
        other = path.with_name(name.replace("max", "min"))
        if int(value) < int(other.read_text()):
            raise OSError("max < min")
    path.write_text(f"{value}\n")


PLAN = {"issue": 86, "rounds": 3, "seed": 1, "variants": [
    {"name": "A", "label": "터보 켬", "settings": {}, "requests": ["a-t01.yaml"]},
    {"name": "B", "label": "터보 끔", "settings": {"no_turbo": 1, "cpu_freq": {"0-7": [2100000, 2100000]},
                                                 "pl2_w": 28, "uncore_khz": [3000000, 3000000]},
     "requests": ["b-t01.yaml", "b-t08.yaml"]}]}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "fs"
        self.put = make_sysfs(self.root)
        self.fs = cr.Sysfs(self.root, writer=strict_writer, privileged_reader=lambda p: None)
        self.work = Path(self.tmp.name) / "work"
        self.settings = {"work_dir": str(self.work), "discord_webhook_url": "https://discord.test/hook"}

    def tearDown(self):
        self.tmp.cleanup()

    def plan(self):
        return json.loads(json.dumps(PLAN))

    def runner(self, run_fn, plan=None):
        return cr.Runner(plan or self.plan(), self.settings, fs=self.fs, run_fn=run_fn,
                         out_root=Path(self.tmp.name) / "control")


class SettingsTests(Base):
    def test_apply_writes_both_rapl_zones_and_orders_min_max(self):
        knobs, specs = cr.touched(PLAN)
        baseline = cr.read_knobs(self.fs, knobs, specs)
        target = cr.target_for(PLAN["variants"][1], baseline)
        cr.apply_knobs(self.fs, target)
        self.assertEqual(cr.mismatches(target, cr.read_knobs(self.fs, knobs, specs)), [])
        for zone in cr.RAPL_ZONES:
            self.assertEqual((self.root / zone / "constraint_1_power_limit_uw").read_text().strip(), "28000000")
        self.assertEqual((self.root / CPU / "cpu7/cpufreq/scaling_min_freq").read_text().strip(), "2100000")
        self.assertEqual((self.root / CPU / "cpu8/cpufreq/scaling_min_freq").read_text().strip(), "400000")
        cr.apply_knobs(self.fs, baseline)
        self.assertEqual(cr.mismatches(baseline, cr.read_knobs(self.fs, knobs, specs)), [])

    def test_variant_without_a_knob_gets_baseline_value(self):
        knobs, specs = cr.touched(PLAN)
        baseline = cr.read_knobs(self.fs, knobs, specs)
        target = cr.target_for(PLAN["variants"][0], baseline)
        self.assertEqual(target["no_turbo"], 0)
        self.assertEqual(target["pl2_w"], 64)
        self.assertEqual(target["cpu_freq"]["0-7"], [400000, 4700000])

    def test_schedule_runs_every_variant_each_round_in_seeded_order(self):
        order = cr.schedule(PLAN)
        self.assertEqual(len(order), 3)
        self.assertTrue(all(sorted(r) == ["A", "B"] for r in order))
        self.assertEqual(order, cr.schedule(PLAN))

    def test_plan_rejects_unknown_setting(self):
        bad = self.plan()
        bad["variants"][0]["settings"] = {"turbo": 1}
        path = Path(self.tmp.name) / "plan.yaml"
        path.write_text(json.dumps(bad))
        with self.assertRaises(ValueError):
            cr.load_plan(path)


class ControlCheckTests(Base):
    def test_throttle_increase_and_setting_change_fail_control(self):
        knobs, specs = cr.touched(PLAN)
        target = cr.read_knobs(self.fs, knobs, specs)
        before = cr.snapshot(self.fs, knobs, specs)
        self.put(f"{CPU}/cpu0/thermal_throttle/package_throttle_count", 107)
        self.put(f"{CPU}/intel_pstate/no_turbo", 1)
        after = cr.snapshot(self.fs, knobs, specs)
        check = cr.control_check(target, before, after)
        self.assertFalse(check["ok"])
        self.assertEqual(check["throttle_delta"], {"package": 7, "core": 0})
        self.assertIn("측정 중 바뀜: no_turbo", check["reasons"])
        self.assertEqual(after["power"], {"adapter_online": True, "battery_percent": 85, "battery_status": "Charging"})


class RunnerTests(Base):
    def test_run_records_runs_notifies_rounds_and_restores(self):
        calls = []
        sent = []

        def fake_run(request, settings, req_id):
            calls.append((Path(request).name, (self.root / CPU / "intel_pstate/no_turbo").read_text().strip()))
            folder = self.work / "results" / req_id
            folder.mkdir(parents=True)
            (folder / "results.csv").write_text("test,threads,avg_ts,stddev_ts\npp512,1,22.3,0.3\ntg128,1,7.9,0.5\n")
            (folder / "meta.json").write_text(json.dumps({"cpu_monitor": {"conditions": [
                {"temperature": {"mean_c": 80.0, "max_c": 93.0}, "frequency": {"mean_sample_avg_mhz": 2100}}]}}))

        with patch("control_run.notify.send", side_effect=lambda *a, **k: sent.append((a, k))), \
                patch("notify.notify_start") as worker_start:
            state = self.runner(fake_run).run()
        self.assertEqual(state, "done")
        self.assertEqual(len(calls), 9)
        self.assertTrue(all(turbo == ("1" if name.startswith("b") else "0") for name, turbo in calls))
        worker_start.assert_not_called()

        titles = [k["embed"]["title"] for _, k in sent]
        self.assertEqual(titles, ["#86 통제 실험 시작", "#86 라운드 1/3", "#86 라운드 2/3", "#86 라운드 3/3",
                                  "#86 통제 실험 종료"])
        self.assertEqual([k["everyone"] for _, k in sent], [True, False, False, False, True])
        round_card = sent[1][1]["embed"]
        self.assertEqual(round_card["url"], "https://github.com/pproject8/p-project8/issues/86")
        fields = {f["name"]: f["value"] for f in round_card["fields"]}
        self.assertIn("pp512 22.30 / tg128 7.90 tok/s, 2100 MHz (통과)", fields["변형 B (터보 끔)"])
        self.assertEqual(fields["온도 평균 / 최고"], "80.0 / 93 °C")
        self.assertEqual(fields["전원"], "어댑터 연결, 배터리 85% Charging")
        self.assertEqual(fields["열 제한 증가"], "패키지 +0회, 코어 +0회")
        self.assertIn(" / ", fields["경과 / 남은 예상"])
        self.assertEqual(fields["누적 통제 실패"], "0 / 3 실행")

        self.assertEqual((self.root / CPU / "intel_pstate/no_turbo").read_text().strip(), "0")
        self.assertEqual((self.root / cr.RAPL_ZONES[1] / "constraint_1_power_limit_uw").read_text().strip(),
                         "64000000")
        out = next((Path(self.tmp.name) / "control").iterdir())
        runs = [json.loads(l) for l in (out / "runs.jsonl").read_text().splitlines()]
        self.assertEqual(len(runs), 9)
        self.assertTrue(all(r["control"]["ok"] for r in runs))
        self.assertTrue(json.loads((out / "summary.json").read_text())["restored"])

    def test_interrupt_restores_settings_and_sends_failed_end(self):
        sent = []

        def interrupted(request, settings, req_id):
            if "b-" in request:
                raise KeyboardInterrupt

        with patch("control_run.notify.send", side_effect=lambda *a, **k: sent.append(k)):
            with self.assertRaises(KeyboardInterrupt):
                self.runner(interrupted).run()
        self.assertEqual((self.root / CPU / "intel_pstate/no_turbo").read_text().strip(), "0")
        self.assertEqual((self.root / CPU / "cpu0/cpufreq/scaling_min_freq").read_text().strip(), "400000")
        end = {f["name"]: f["value"] for f in sent[-1]["embed"]["fields"]}
        self.assertEqual(end["결과"], "failed")
        self.assertEqual(end["설정 복원"], "확인됨")

    def test_failed_measurement_counts_as_control_failure(self):
        sent = []

        def broken(request, settings, req_id):
            raise RuntimeError("bench missing")

        plan = self.plan()
        plan["rounds"] = 1
        with patch("control_run.notify.send", side_effect=lambda *a, **k: sent.append(k)):
            state = self.runner(broken, plan).run()
        self.assertEqual(state, "partial")
        fields = {f["name"]: f["value"] for f in sent[1]["embed"]["fields"]}
        self.assertIn("측정 실패 (RuntimeError: bench missing)", fields["변형 A (터보 켬)"])
        self.assertEqual(fields["누적 통제 실패"], "3 / 3 실행")


if __name__ == "__main__":
    unittest.main()

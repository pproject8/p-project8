import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import control_run as cr

CPU = "sys/devices/system/cpu"
MMIO_PL1 = f"{cr.RAPL_ZONES[1]}/constraint_0_power_limit_uw"


def make_sysfs(root):
    def put(rel, value):
        p = Path(root) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"{value}\n")
    put(cr.NO_TURBO, 0)
    put(f"{CPU}/cpu0/cpufreq/scaling_governor", "performance")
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


def kernel_like_writer(root):
    """최소 > 최대를 거부하고, no_turbo=1이면 최대 클럭을 기본 클럭으로 누르고, RAPL은 0.125 W 단위로 맞춘다."""
    no_turbo = Path(root) / cr.NO_TURBO

    def write(path, value):
        path, value = Path(path), int(value)
        name = path.name
        if name.endswith("power_limit_uw"):
            value = value // 125000 * 125000
        if name == "scaling_max_freq" and no_turbo.read_text().strip() == "1":
            value = min(value, 2100000 if int(path.parts[-3][3:]) < 8 else 1500000)
        if name in ("scaling_min_freq", "min_freq_khz"):
            if value > int(path.with_name(name.replace("min", "max")).read_text()):
                raise OSError("min > max")
        if name in ("scaling_max_freq", "max_freq_khz"):
            if value < int(path.with_name(name.replace("max", "min")).read_text()):
                raise OSError("max < min")
        path.write_text(f"{value}\n")
    return write


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.root = self.dir / "fs"
        self.put = make_sysfs(self.root)
        self.writer = kernel_like_writer(self.root)
        self.fs = cr.Sysfs(self.root, writer=lambda p, v: self.writer(p, v), privileged_reader=lambda p: None)
        self.work = self.dir / "work"
        self.settings = {"work_dir": str(self.work), "discord_webhook_url": "https://discord.test/hook"}
        self.sent = []
        self.patch = patch("control_run.notify.send", side_effect=lambda *a, **k: self.sent.append(k))
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def read(self, rel):
        return (self.root / rel).read_text().strip()

    def plan(self, variants=None, rounds=3):
        data = {"issue": 86, "rounds": rounds, "seed": 1, "variants": variants or [
            {"name": "A", "label": "터보 켬", "settings": {}, "requests": ["a-t01.yaml"]},
            {"name": "B", "label": "터보 끔", "settings": {"no_turbo": 1, "cpu_freq": {"0-7": [2100000, 2100000]},
                                                         "pl2_w": 28, "uncore_khz": [3000000, 3000000]},
             "requests": ["b-t01.yaml", "b-t08.yaml"]}]}
        for v in data["variants"]:
            for r in v["requests"]:
                (self.dir / r).write_text("name: x\n")
        path = self.dir / "plan.yaml"
        path.write_text(yaml.safe_dump(data, allow_unicode=True))
        return cr.load_plan(path)

    def runner(self, run_fn, plan=None):
        return cr.Runner(plan or self.plan(), self.settings, fs=self.fs, run_fn=run_fn, out_root=self.dir / "control")

    def fake_run(self, meta=None, rows="pp512,1,22.3,0.3\ntg128,1,7.9,0.5\n", hook=None):
        def run(request, settings, req_id):
            if hook:
                hook(request)
            folder = self.work / "results" / req_id
            folder.mkdir(parents=True)
            (folder / "results.csv").write_text("test,threads,avg_ts,stddev_ts\n" + rows)
            (folder / "meta.json").write_text(json.dumps(meta if meta is not None else {"ok": 2, "failed": 0, "cpu_monitor": {"conditions": [
                {"temperature": {"mean_c": 80.0, "max_c": 93.0}, "frequency": {"mean_sample_avg_mhz": 2100}}]}}))
        return run

    def titles(self):
        return [k["embed"]["title"] for k in self.sent]

    def fields(self, i):
        return {f["name"]: f["value"] for f in self.sent[i]["embed"]["fields"]}


class PlanTests(Base):
    def test_rejects_bad_plans_before_anything_runs(self):
        cases = [{"turbo": 1}, {"cpu_freq": {"0-7": 2100000}}, {"cpu_freq": {"0-7": [3, 2]}}, {"pl1_w": 0},
                 {"uncore_khz": [1]}, {"no_turbo": 2}]
        for settings in cases:
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                self.plan([{"name": "A", "settings": settings, "requests": ["a.yaml"]}])
        with self.assertRaises(ValueError):
            self.plan([{"name": 1, "settings": {}, "requests": ["a.yaml"]}])
        path = self.dir / "missing.yaml"
        path.write_text(yaml.safe_dump({"issue": 86, "rounds": 1, "variants": [
            {"name": "A", "settings": {}, "requests": ["nope.yaml"]}]}))
        with self.assertRaisesRegex(ValueError, "요청 파일이 없습니다"):
            cr.load_plan(path)

    def test_schedule_runs_every_variant_each_round_in_seeded_order(self):
        plan = self.plan()
        order = cr.schedule(plan)
        self.assertEqual(len(order), 3)
        self.assertTrue(all(sorted(r) == ["A", "B"] for r in order))
        self.assertEqual(order, cr.schedule(plan))

    def test_out_of_range_cpu_and_overlap_within_a_variant_are_rejected(self):
        for cpu_freq in ({"0-31": [1, 2]}, {"0-7": [1, 2], "4-11": [1, 2]}):
            with self.subTest(cpu_freq=cpu_freq):
                runner = self.runner(self.fake_run(), self.plan([{"name": "A", "settings": {"cpu_freq": cpu_freq},
                                                                  "requests": ["a.yaml"]}]))
                with self.assertRaises(ValueError):
                    runner.run()
        self.assertEqual(self.sent, [])


class SettingsTests(Base):
    def test_variant_settings_apply_per_cpu_and_per_rapl_zone_then_restore(self):
        seen = {}

        def hook(request):
            if "b-t01" in request:
                seen.update(no_turbo=self.read(cr.NO_TURBO), cpu7=self.read(f"{CPU}/cpu7/cpufreq/scaling_min_freq"),
                            cpu8=self.read(f"{CPU}/cpu8/cpufreq/scaling_min_freq"), mmio_pl2=self.read(
                                f"{cr.RAPL_ZONES[1]}/constraint_1_power_limit_uw"),
                            uncore=self.read(f"{cr.UNCORE}/max_freq_khz"))
        self.runner(self.fake_run(hook=hook), self.plan(rounds=1)).run()
        self.assertEqual(seen, {"no_turbo": "1", "cpu7": "2100000", "cpu8": "400000", "mmio_pl2": "28000000",
                                "uncore": "3000000"})
        self.assertEqual(self.read(cr.NO_TURBO), "0")
        self.assertEqual(self.read(f"{CPU}/cpu7/cpufreq/scaling_max_freq"), "4700000")
        self.assertEqual(self.read(f"{CPU}/cpu8/cpufreq/scaling_max_freq"), "3400000")
        self.assertEqual(self.read(f"{cr.RAPL_ZONES[1]}/constraint_1_power_limit_uw"), "64000000")

    def test_variant_without_a_knob_runs_at_the_starting_value(self):
        seen = []
        self.runner(self.fake_run(hook=lambda r: seen.append((Path(r).name, self.read(cr.NO_TURBO)))),
                    self.plan(rounds=2)).run()
        self.assertTrue(all(turbo == ("1" if name.startswith("b") else "0") for name, turbo in seen))

    def test_mmio_zone_keeps_its_own_starting_value(self):
        self.put(MMIO_PL1, 15000000)
        plan = self.plan([{"name": "A", "settings": {}, "requests": ["a.yaml"]},
                          {"name": "B", "settings": {"pl1_w": 20}, "requests": ["b.yaml"]}], rounds=1)
        seen = []
        self.runner(self.fake_run(hook=lambda r: seen.append((Path(r).name, self.read(MMIO_PL1)))), plan).run()
        self.assertEqual(dict(seen), {"a.yaml": "15000000", "b.yaml": "20000000"})
        self.assertEqual(self.read(MMIO_PL1), "15000000")
        self.assertEqual(self.fields(-1)["설정 복원"], "확인됨")

    def test_overlapping_ranges_across_variants_keep_each_variants_value(self):
        plan = self.plan([{"name": "A", "settings": {"cpu_freq": {"0-15": [1000000, 2000000]}}, "requests": ["a.yaml"]},
                          {"name": "B", "settings": {"cpu_freq": {"8-15": [1500000, 1500000]}}, "requests": ["b.yaml"]}],
                         rounds=1)
        seen = {}
        self.runner(self.fake_run(hook=lambda r: seen.__setitem__(Path(r).name, self.read(
            f"{CPU}/cpu12/cpufreq/scaling_max_freq"))), plan).run()
        self.assertEqual(seen, {"a.yaml": "2000000", "b.yaml": "1500000"})

    def test_unquoted_cpu_key_and_rapl_rounding_and_turbo_clamp_do_not_fail_control(self):
        plan = self.plan([{"name": "A", "settings": {"cpu_freq": {3: [2100000, 2100000]}, "pl1_w": 15.3},
                           "requests": ["a.yaml"]},
                          {"name": "B", "settings": {"no_turbo": 1}, "requests": ["b.yaml"]}], rounds=1)
        state = self.runner(self.fake_run(), plan).run()
        self.assertEqual(state, "done")
        self.assertEqual(self.fields(1)["누적 통제 실패"], "0 / 2 실행")


class ControlCheckTests(Base):
    def test_throttle_increase_and_setting_change_fail_control(self):
        paths = [cr.NO_TURBO]
        before = cr.snapshot(self.fs, paths)
        self.put(f"{CPU}/cpu0/thermal_throttle/package_throttle_count", 107)
        self.put(cr.NO_TURBO, 1)
        after = cr.snapshot(self.fs, paths)
        check = cr.control_check({cr.NO_TURBO: 0}, before, after, {"ok": 1})
        self.assertFalse(check["ok"])
        self.assertEqual(check["throttle_delta"], {"package": 7, "core": 0})
        self.assertIn("측정 중 바뀜: intel_pstate/no_turbo", check["reasons"])
        self.assertEqual(after["power"], {"adapter_online": True, "battery_percent": 85, "battery_status": "Charging"})

    def test_failed_conditions_in_meta_fail_control_and_the_run(self):
        state = self.runner(self.fake_run(meta={"ok": 0, "failed": 2}, rows=""), self.plan(rounds=1)).run()
        self.assertEqual(state, "failed")
        line = self.fields(1)["변형 A (터보 켬)"]
        self.assertIn("결과 없음", line)
        self.assertIn("조건 실패 2개, 성공 0개", line)

    def test_exceptions_from_measurement_fail_control_and_end_as_failed(self):
        def broken(request, settings, req_id):
            raise RuntimeError("bench missing")
        state = self.runner(broken, self.plan(rounds=1)).run()
        self.assertEqual(state, "failed")
        self.assertIn("측정 실패 (RuntimeError: bench missing)", self.fields(1)["변형 A (터보 켬)"])
        self.assertEqual(self.fields(1)["누적 통제 실패"], "3 / 3 실행")


class RunnerTests(Base):
    def test_notifications_carry_issue_round_and_key_values(self):
        with patch("notify.notify_start") as worker_start:
            state = self.runner(self.fake_run()).run()
        self.assertEqual(state, "done")
        worker_start.assert_not_called()
        self.assertEqual(self.titles(), ["#86 통제 실험 시작", "#86 라운드 1/3", "#86 라운드 2/3", "#86 라운드 3/3",
                                         "#86 통제 실험 종료"])
        self.assertEqual([k["everyone"] for k in self.sent], [True, False, False, False, True])
        self.assertEqual(self.sent[1]["embed"]["url"], "https://github.com/pproject8/p-project8/issues/86")
        f = self.fields(1)
        self.assertIn("b-t01: pp512 t1 22.30 / tg128 t1 7.90 tok/s, 2100 MHz (통과)", f["변형 B (터보 끔)"])
        self.assertEqual(f["온도 평균 / 최고"], "80.0 / 93 °C")
        self.assertEqual(f["전원"], "어댑터 연결, 배터리 85% 충전 중")
        self.assertEqual(f["열 제한 증가"], "패키지 +0회, 코어 +0회")
        self.assertIn(" / ", f["경과 / 남은 예상"])
        self.assertEqual(f["누적 통제 실패"], "0 / 3 실행")
        out = next((self.dir / "control").glob("*-issue86"))
        self.assertEqual(len((out / "runs.jsonl").read_text().splitlines()), 9)
        self.assertTrue(json.loads((out / "summary.json").read_text())["restored"])
        self.assertFalse((self.dir / "control" / cr.ACTIVE).exists())

    def test_start_notice_reads_plainly_and_every_card_has_code_footer(self):
        with patch("control_run.worker.code_version", return_value={"pipeline_commit": "06d441cabc", "pipeline_dirty": False}):
            self.runner(self.fake_run(), self.plan(rounds=1)).run()
        start = self.fields(0)
        self.assertEqual(start["라운드당 요청"], "3개")
        self.assertEqual(self.fields(0)["변형"].splitlines()[0], "A (터보 켬): 설정 변경 없음 (시작 값) / 요청 1개")
        self.assertEqual(self.fields(0)["변형"].splitlines()[1],
                         "B (터보 끔): 터보 끔 (no_turbo=1), 코어 클럭 0-7: 2.1~2.1 GHz, PL2 28 W, "
                         "언코어 클럭 3~3 GHz / 요청 2개")
        self.assertEqual(start["요청마다 반복"], "?")
        for k in self.sent:
            self.assertEqual(k["embed"]["footer"]["text"], "commit 06d441c | dirty False | governor performance")

    def test_repeat_count_comes_from_request_files(self):
        plan = self.plan([{"name": "A", "settings": {}, "requests": ["a.yaml", "b.yaml"]}], rounds=1)
        for r in ("a.yaml", "b.yaml"):
            (self.dir / r).write_text("name: x\nrepeat: 3\n")
        self.assertEqual(cr.repeats_text(plan), "3회")
        even = self.plan([{"name": "A", "settings": {}, "requests": ["a.yaml"]},
                          {"name": "B", "settings": {"no_turbo": 1}, "requests": ["b.yaml"]}], rounds=1)
        for r in ("a.yaml", "b.yaml"):
            (self.dir / r).write_text("name: x\nrepeat: 3\n")
        self.runner(self.fake_run(), even).run()
        self.assertEqual(self.fields(0)["라운드당 요청"], "2개 (변형 2 × 요청 1개)")
        self.assertEqual(self.fields(0)["요청마다 반복"], "3회")
        self.assertEqual(cr.power_text({"adapter_online": False, "battery_percent": 40, "battery_status": "Discharging"}),
                         "어댑터 없음, 배터리 40% 방전 중")

    def test_interrupt_restores_settings_and_sends_failed_end(self):
        def interrupted(request, settings, req_id):
            if "b-" in request:
                raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.runner(interrupted).run()
        self.assertEqual(self.read(cr.NO_TURBO), "0")
        self.assertEqual(self.read(f"{CPU}/cpu0/cpufreq/scaling_min_freq"), "400000")
        end = self.fields(-1)
        self.assertEqual(end["결과"], "failed")
        self.assertEqual(end["설정 복원"], "확인됨")

    def test_restore_keeps_going_past_a_failing_setting_and_still_reports(self):
        runner = self.runner(self.fake_run(), self.plan(rounds=1))
        real = self.writer

        def flaky(path, value):
            if runner.baseline is not None and runner.runs_done == 3 and Path(path).name == "no_turbo":
                raise PermissionError("locked")
            real(path, value)
        self.writer = flaky
        runner.run()
        self.assertEqual(self.read(f"{cr.RAPL_ZONES[0]}/constraint_1_power_limit_uw"), "64000000")
        self.assertEqual(self.read(f"{cr.UNCORE}/max_freq_khz"), "4000000")
        self.assertIn("실패:", self.fields(-1)["설정 복원"])
        out = next((self.dir / "control").glob("*-issue86"))
        self.assertFalse(json.loads((out / "summary.json").read_text())["restored"])
        self.assertTrue((self.dir / "control" / cr.ACTIVE).exists())

    def test_unreadable_setting_stops_before_any_change_or_notice(self):
        (self.root / cr.UNCORE / "max_freq_khz").unlink()
        with self.assertRaisesRegex(RuntimeError, "읽을 수 없는 설정"):
            self.runner(self.fake_run()).run()
        self.assertEqual(self.sent, [])
        self.assertEqual(self.read(cr.NO_TURBO), "0")

    def test_leftover_active_baseline_blocks_start_until_restored(self):
        runner = self.runner(self.fake_run(), self.plan(rounds=1))
        (self.dir / "control").mkdir(parents=True)
        self.put(cr.NO_TURBO, 1)
        active = self.dir / "control" / cr.ACTIVE
        active.write_text(json.dumps({"baseline": {cr.NO_TURBO: 0}}))
        with self.assertRaisesRegex(RuntimeError, "복원하지 못했을 수"):
            runner.run()
        self.assertEqual(self.sent, [])
        self.assertEqual(cr.restore_from(active, self.fs), 0)
        self.assertEqual(self.read(cr.NO_TURBO), "0")
        self.assertFalse(active.exists())


if __name__ == "__main__":
    unittest.main()

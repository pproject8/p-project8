import csv
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import cpu_monitor
from cpu_monitor import MONITOR_FIELDS, read_cpu_temperature, run_monitored
import worker


class TemperatureReadingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.platform = patch("cpu_monitor.sys.platform", "linux")
        self.platform.start()
        self.addCleanup(self.platform.stop)

    def sensor(self, hwmon, channel, label, value, driver="coretemp"):
        device = self.root / f"hwmon{hwmon}"
        device.mkdir(exist_ok=True)
        (device / "name").write_text(driver)
        (device / f"temp{channel}_label").write_text(label)
        value_path = device / f"temp{channel}_input"
        value_path.write_text(value)
        return value_path

    def test_package_sensor_ignores_core_and_other_device_temperatures(self):
        self.sensor(7, 3, "Package id 0", "53500\n")
        self.sensor(7, 1, "Core 0", "99000")
        self.sensor(0, 1, "Package id 0", "88000", driver="nvme")
        self.assertEqual(read_cpu_temperature(self.root),
                         {"cpu_temp_c": 53.5, "cpu_temp_status": "ok"})

    def test_hottest_package_and_partial_sensor_failure(self):
        self.sensor(1, 1, "Package id 0", "50000")
        second = self.sensor(3, 1, "Package id 1", "65000")
        self.assertEqual(read_cpu_temperature(self.root)["cpu_temp_c"], 65.0)
        second.unlink()
        self.assertEqual(read_cpu_temperature(self.root),
                         {"cpu_temp_c": 50.0, "cpu_temp_status": "partial"})

    def test_missing_hwmon_or_package_sensor(self):
        self.sensor(2, 2, "Core 0", "40000")
        for root in (self.root, self.root / "absent"):
            with self.subTest(root=root):
                self.assertEqual(read_cpu_temperature(root),
                                 {"cpu_temp_c": None, "cpu_temp_status": "sensor_not_found"})

    def test_invalid_value_stays_empty_and_recovers(self):
        value_path = self.sensor(0, 1, "Package id 0", "bad")
        for value in ("bad", "", "nan", "inf", "1.5", "0", "-1", "150000", "999999", "9" * 400):
            with self.subTest(value=value[:20]):
                value_path.write_text(value)
                self.assertEqual(read_cpu_temperature(self.root),
                                 {"cpu_temp_c": None, "cpu_temp_status": "invalid_value"})
        value_path.write_text("53500")
        self.assertEqual(read_cpu_temperature(self.root),
                         {"cpu_temp_c": 53.5, "cpu_temp_status": "ok"})

    def test_unreadable_input_or_hwmon_reports_read_error(self):
        self.sensor(0, 1, "Package id 0", "50000")
        original = Path.read_text

        def read_text(path, *args, **kwargs):
            if path.name.endswith("_input"):
                raise PermissionError()
            return original(path, *args, **kwargs)

        with patch.object(Path, "read_text", read_text):
            self.assertEqual(read_cpu_temperature(self.root),
                             {"cpu_temp_c": None, "cpu_temp_status": "read_error"})
        with patch.object(Path, "iterdir", side_effect=PermissionError()):
            self.assertEqual(read_cpu_temperature(self.root)["cpu_temp_status"], "read_error")

    def test_removed_sensor_input_reports_read_error(self):
        self.sensor(0, 1, "Package id 0", "50000").unlink()
        self.assertEqual(read_cpu_temperature(self.root),
                         {"cpu_temp_c": None, "cpu_temp_status": "read_error"})

    def test_unreadable_label_reports_read_error(self):
        self.sensor(0, 1, "Package id 0", "50000")
        original = Path.read_text

        def read_text(path, *args, **kwargs):
            if path.name.endswith("_label"):
                raise PermissionError()
            return original(path, *args, **kwargs)

        with patch.object(Path, "read_text", read_text):
            self.assertEqual(read_cpu_temperature(self.root)["cpu_temp_status"], "read_error")

    def test_unidentified_device_error_does_not_affect_package_status(self):
        self.sensor(0, 1, "Package id 0", "50000")
        other = self.sensor(2, 1, "Composite", "40000", driver="nvme")
        original = Path.read_text

        def read_text(path, *args, **kwargs):
            if path == other.parent / "name":
                raise PermissionError()
            return original(path, *args, **kwargs)

        with patch.object(Path, "read_text", read_text):
            self.assertEqual(read_cpu_temperature(self.root),
                             {"cpu_temp_c": 50.0, "cpu_temp_status": "ok"})
            (self.root / "hwmon0" / "name").write_text("other")
            self.assertEqual(read_cpu_temperature(self.root),
                             {"cpu_temp_c": None, "cpu_temp_status": "sensor_not_found"})

    def test_bad_label_does_not_skip_later_package_sensor(self):
        self.sensor(0, 1, "Core 0", "40000")
        self.sensor(0, 2, "Package id 0", "60000")
        original = Path.read_text

        def read_text(path, *args, **kwargs):
            if path.name == "temp1_label":
                raise PermissionError()
            return original(path, *args, **kwargs)

        with patch.object(Path, "read_text", read_text):
            self.assertEqual(read_cpu_temperature(self.root),
                             {"cpu_temp_c": 60.0, "cpu_temp_status": "partial"})

    def test_non_linux_is_unsupported_without_accessing_hwmon(self):
        with patch("cpu_monitor.sys.platform", "win32"), patch.object(Path, "iterdir") as scan:
            self.assertEqual(read_cpu_temperature(self.root),
                             {"cpu_temp_c": None, "cpu_temp_status": "unsupported"})
        scan.assert_not_called()


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux process monitoring")
class TemperatureIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        device = self.root / "hwmon" / "hwmon9"
        device.mkdir(parents=True)
        (device / "name").write_text("coretemp")
        (device / "temp1_label").write_text("Package id 0")
        self.input = device / "temp1_input"
        self.input.write_text("62500")
        self.path = self.root / "monitor.csv"
        with self.path.open("w", newline="", encoding="utf-8") as output:
            csv.DictWriter(output, fieldnames=MONITOR_FIELDS).writeheader()

    def read_rows(self, path=None):
        with (path or self.path).open(newline="", encoding="utf-8") as output:
            return list(csv.DictReader(output))

    def run_child(self, code="import time; time.sleep(.25)", timeout=5):
        with patch("cpu_monitor.read_cpu_temperature",
                   side_effect=lambda: read_cpu_temperature(self.root / "hwmon")):
            return run_monitored([sys.executable, "-c", code], self.path,
                                 {"request_id": "temperature", "order": 1},
                                 timeout, interval=.05)

    def test_running_samples_and_summary_exclude_final_sample(self):
        result = self.run_child()
        rows = self.read_rows()
        self.assertEqual(result.returncode, 0)
        self.assertGreaterEqual(len(rows), 2)
        self.assertTrue(all(float(row["cpu_temp_c"]) == 62.5 for row in rows[:-1]))
        self.assertTrue(all(row["cpu_temp_status"] == "ok" for row in rows[:-1]))
        self.assertEqual(rows[-1]["cpu_temp_c"], "")
        self.assertEqual(rows[-1]["cpu_temp_status"], "process_exited")
        temperature = result.monitor_summary["temperature"]
        self.assertEqual(temperature["samples"], len(rows) - 1)
        self.assertEqual(temperature["status_counts"], {"ok": len(rows) - 1, "process_exited": 1})
        self.assertEqual((temperature["first_c"], temperature["mean_c"], temperature["max_c"]),
                         (62.5, 62.5, 62.5))
        self.assertEqual(rows[-1]["memory_status"], "process_exited")
        self.assertEqual(MONITOR_FIELDS[-2:], ["cpu_temp_c", "cpu_temp_status"])

    def test_sensor_failure_keeps_measurement_and_other_metrics(self):
        self.input.unlink()
        result = self.run_child()
        rows = self.read_rows()
        self.assertEqual(result.returncode, 0)
        self.assertTrue(rows)
        self.assertTrue(all(row["cpu_temp_c"] == "" for row in rows))
        self.assertTrue(all(row["cpu_temp_status"] == "read_error" for row in rows[:-1]))
        self.assertEqual(rows[-1]["cpu_temp_status"], "process_exited")
        self.assertEqual(result.monitor_summary["temperature"]["samples"], 0)
        self.assertIsNone(result.monitor_summary["temperature"]["mean_c"])
        self.assertTrue(all(row["cpu_percent"] != "" for row in rows))
        self.assertTrue(any(row["memory_rss_bytes"] != "" for row in rows))

    def test_timeout_and_nonzero_exit_preserve_temperature(self):
        with self.assertRaises(subprocess.TimeoutExpired) as caught:
            self.run_child("import time; time.sleep(10)", timeout=.15)
        self.assertGreater(caught.exception.monitor_summary["temperature"]["samples"], 0)
        self.assertEqual(self.read_rows()[-1]["cpu_temp_status"], "process_exited")
        result = self.run_child("raise SystemExit(7)")
        self.assertEqual(result.returncode, 7)
        self.assertEqual(self.read_rows()[-1]["cpu_temp_status"], "process_exited")

    def test_partial_and_missing_samples_are_counted_and_aggregated_once(self):
        samples = iter([
            {"cpu_temp_c": 50.0, "cpu_temp_status": "partial"},
            {"cpu_temp_c": None, "cpu_temp_status": "read_error"},
            {"cpu_temp_c": 70.0, "cpu_temp_status": "ok"},
        ])
        with patch("cpu_monitor.read_cpu_temperature",
                   side_effect=lambda: next(samples, {"cpu_temp_c": 60.0, "cpu_temp_status": "ok"})):
            result = run_monitored([sys.executable, "-c", "import time; time.sleep(.25)"],
                                   self.path, {}, 5, interval=.05)
        rows = self.read_rows()
        valid = [float(row["cpu_temp_c"]) for row in rows if row["cpu_temp_status"] in ("ok", "partial")]
        temperature = result.monitor_summary["temperature"]
        self.assertEqual(temperature["first_c"], 50.0)
        self.assertEqual(temperature["samples"], len(valid))
        self.assertAlmostEqual(temperature["mean_c"], sum(valid) / len(valid))
        self.assertEqual(temperature["max_c"], max(valid))
        self.assertEqual(temperature["status_counts"]["partial"], 1)
        self.assertEqual(temperature["status_counts"]["read_error"], 1)
        self.assertEqual(temperature["status_counts"]["process_exited"], 1)

    def test_worker_writes_new_columns_with_existing_request_format(self):
        bench = self.root / "llama-bench"
        bench.write_text(
            f"#!{sys.executable}\n"
            "import time\n"
            "time.sleep(1.2)\n"
            "print('cpu_info,build_commit,test_time,model_filename,n_threads,n_prompt,n_gen,avg_ts,stddev_ts')\n"
            "print('test-cpu,test-build,2026-01-01T00:00:00Z,model.gguf,1,32,0,10,0')\n"
        )
        bench.chmod(0o755)
        (self.root / "model.gguf").write_bytes(b"test")
        request = self.root / "request.yaml"
        request.write_text(
            "name: temperature\nmodel: model.gguf\nrepeat: 1\nthreads: [1]\n"
            "prompt_tokens: [32]\ngen_tokens: []\nttft: false\nmeasure_loading: false\n"
        )
        settings = {"bench_path": str(bench), "models_dir": str(self.root),
                    "work_dir": str(self.root / "work")}
        with patch("cpu_monitor.read_cpu_temperature",
                   side_effect=lambda: read_cpu_temperature(self.root / "hwmon")):
            worker.run_request(request, settings, req_id="temperature-worker")
        out = self.root / "work" / "results" / "temperature-worker"
        rows = self.read_rows(out / "monitor.csv")
        self.assertTrue(rows)
        self.assertTrue(all(row["cpu_temp_status"] == "ok" for row in rows[:-1]))
        self.assertEqual(rows[-1]["cpu_temp_status"], "process_exited")
        meta = json.loads((out / "meta.json").read_text())
        self.assertEqual(meta["ok"], 1)
        self.assertEqual(meta["cpu_monitor"]["conditions"][0]["temperature"]["first_c"], 62.5)
        self.assertEqual(len(self.read_rows(out / "results.csv")), 1)


if __name__ == "__main__":
    unittest.main()

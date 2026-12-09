import json
import math
import struct
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from thread_recommend import recommend, relative_time
from thread_hardware import cpu_list, detect_hardware
from thread_windows import parse_core_records, detect_windows
from thread_app import Handler, api_result, main
from http.server import ThreadingHTTPServer


class FormulaTests(unittest.TestCase):
    def test_pr96_all_published_q_examples(self):
        # PR #96 data.json. 값은 원 계산기에서 가져온 고정 회귀 기준이다.
        examples = [(50, 2.740398495003965, 3, 54.27437785819053),
                    (55, 3.0440766990311934, 3, 54.27437785819053),
                    (60, 3.34783632286146, 3, 54.27437785819053),
                    (65, 3.651658873234873, 4, 70.73164645531686),
                    (70, 3.955531058484476, 4, 70.73164645531686),
                    (75, 5.314145311247317, 5, 73.99170681923862),
                    (80, 6.904648105667517, 7, 80.29455659514923),
                    (85, 8.547084056249254, 9, 86.3529752335205),
                    (90, 10.238014462052249, 10, 89.30441061722101),
                    (95, 11.974002289262863, 12, 95.07395404713067),
                    (100, 16, 16, 100)]
        for q, n, integer, ratio in examples:
            with self.subTest(q=q):
                value = recommend(4, 8, 4, q)
                self.assertAlmostEqual(value["continuous"], n, places=9)
                self.assertEqual(value["threads"], integer)
                self.assertAlmostEqual(value["estimated_percent"], ratio, places=9)
        self.assertTrue(recommend(4, 8, 4, 90)["below_target"])
        self.assertEqual(recommend(4, 8, 4, 90)["configuration"], {"p": 4, "e": 6, "h": 0})

    def test_pr96_other_topologies(self):
        for p, e, h, n in [(2, 8, 2, 9), (6, 8, 6, 12), (8, 16, 8, 21),
                            (4, 4, 0, 5), (4, 0, 4, 4)]:
            self.assertEqual(recommend(p, e, h, 90)["threads"], n)

    def test_degenerate_segments_and_bounds(self):
        for counts in [(1, 0, 0), (1, 0, 1), (1, 8, 0), (4, 0, 0), (4, 8, 0)]:
            for q in (50, 90, 100):
                result = recommend(*counts, q)
                self.assertTrue(1 <= result["threads"] <= sum(counts))
                self.assertTrue(math.isfinite(result["estimated_percent"]))
            self.assertEqual(recommend(*counts, 100)["threads"], sum(counts))

    def test_reject_invalid_values(self):
        for q in (49, 101, float("nan"), float("inf"), True, "90"):
            with self.assertRaises(ValueError):
                recommend(4, 8, 4, q)
        for counts in [(0, 8, 0), (4, -1, 0), (4, 8, 5), (4.0, 8, 4), (True, 0, 0), (4097, 0, 0)]:
            with self.assertRaises(ValueError):
                recommend(*counts, 90)
        with self.assertRaises(ValueError):
            relative_time(17, 4, 8, 4)


class HardwareTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.info = self.root / "cpuinfo"
        self.info.write_text("vendor_id : GenuineIntel\nmodel name : Fixture CPU\n")
        self.write("devices/system/cpu/online", "0-15")
        self.write("devices/cpu_core/cpus", "0-7")
        self.write("devices/cpu_atom/cpus", "8-15")
        for cpu in range(16):
            self.write(f"devices/system/cpu/cpu{cpu}/topology/thread_siblings_list",
                       f"{cpu // 2 * 2}-{cpu // 2 * 2 + 1}" if cpu < 8 else str(cpu))

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def detect(self, **kw):
        return detect_hardware(self.root, self.info, system="Linux", allowed=kw.get("allowed", range(16)))

    def test_known_hybrid_topology(self):
        result = self.detect()
        self.assertTrue(result["supported"])
        self.assertEqual((result["p"], result["e"], result["h"], result["logical"]), (4, 8, 4, 16))

    def test_event_source_alias(self):
        for name in ("cpu_core", "cpu_atom"):
            old = self.root / f"devices/{name}/cpus"
            self.write(f"bus/event_source/devices/{name}/cpus", old.read_text())
            old.unlink()
        self.assertTrue(self.detect()["supported"])

    def test_missing_and_invalid_sensor_paths_fail_closed(self):
        self.write("devices/cpu_atom/cpus", "7-15")
        self.assertFalse(self.detect()["supported"])
        (self.root / "devices/cpu_atom/cpus").unlink()
        self.assertFalse(self.detect()["supported"])

    def test_restricted_and_offline_cpu(self):
        self.assertFalse(self.detect(allowed=range(8))["supported"])
        self.write("devices/system/cpu/online", "0-14")
        result = self.detect()
        self.assertTrue(result["supported"])
        self.assertEqual(result["e"], 7)

    def test_unsupported_and_inconsistent_topology(self):
        self.assertFalse(detect_hardware(system="UnsupportedOS")["supported"])
        self.info.write_text("vendor_id : AuthenticAMD")
        self.assertFalse(self.detect()["supported"])
        self.info.write_text("vendor_id : GenuineIntel")
        self.write("devices/system/cpu/cpu0/topology/thread_siblings_list", "0,8")
        self.assertFalse(self.detect()["supported"])

    def test_cpu_list(self):
        self.assertEqual(cpu_list("0-2,5\n"), {0, 1, 2, 5})
        for value in ("", "2-1", "-1", "0-99999999", "a", "1-2-3"):
            with self.assertRaises(ValueError):
                cpu_list(value)


class WindowsHardwareTests(unittest.TestCase):
    @staticmethod
    def record(efficiency, mask, group=0):
        value = bytearray(48)
        struct.pack_into('<II', value, 0, 0, 48)
        struct.pack_into('<BB', value, 8, int(mask.bit_count() > 1), efficiency)
        struct.pack_into('<H', value, 30, 1)
        struct.pack_into('<QH', value, 32, mask, group)
        return bytes(value)

    def test_windows_hybrid_and_ht(self):
        data = b''.join(self.record(1, 3 << (i * 2)) for i in range(4))
        data += b''.join(self.record(0, 1 << i) for i in range(8, 16))
        with patch('thread_windows.windows_snapshot', return_value=('GenuineIntel', 'Fixture Intel', data, 65535, 65535)):
            value = detect_windows()
            self.assertTrue(value['supported'])
            self.assertEqual((value['p'], value['e'], value['h']), (4, 8, 4))
            self.assertEqual(detect_hardware(system='Windows'), value)

    def test_windows_no_ht_and_three_classes(self):
        data = self.record(2, 1) + self.record(2, 2) + self.record(1, 4) + self.record(0, 8)
        with patch('thread_windows.windows_snapshot', return_value=('GenuineIntel', 'Fixture', data, 15, 15)):
            value = detect_windows()
            self.assertEqual((value['p'], value['e'], value['h']), (2, 2, 0))
            self.assertEqual(value['efficiency_classes'], [0, 1, 2])

    def test_windows_ambiguous_restricted_and_vendor(self):
        cases = [('GenuineIntel', 'Fixture', self.record(0, 1), 1, 1),
                 ('GenuineIntel', 'Fixture', self.record(1, 1) + self.record(0, 2), 1, 3),
                 ('AuthenticAMD', 'Fixture', self.record(1, 1) + self.record(0, 2), 3, 3)]
        for snapshot in cases:
            with patch('thread_windows.windows_snapshot', return_value=snapshot):
                self.assertFalse(detect_windows()['supported'])
        with patch('thread_windows.windows_snapshot', side_effect=OSError('unavailable')):
            self.assertFalse(detect_windows()['supported'])

    def test_windows_malformed_records(self):
        for data in (b'', b'x', bytes(48), self.record(1, 1)[:-1],
                     self.record(1, 1) * 2, self.record(1, 1, group=1)):
            with self.subTest(length=len(data)):
                with self.assertRaises(ValueError):
                    parse_core_records(data)


class AppTests(unittest.TestCase):
    def test_manual_works_without_hardware_detection(self):
        hardware = {"supported": False, "reason": "P/E 정보 없음"}
        status, value = api_result("/api/recommend?mode=manual&p=4&e=8&h=4&q=90", hardware)
        self.assertEqual(status, 200)
        self.assertEqual(value["threads"], 10)
        self.assertEqual(value["input_source"], "manual")
        self.assertEqual(value["hardware_counts"], {"p": 4, "e": 8, "h": 4})
        self.assertAlmostEqual(value["estimated_percent"], 89.30441061722101)
        auto = api_result("/api/recommend?q=90", {"supported": True, "p": 4, "e": 8, "h": 4})[1]
        self.assertEqual(auto["input_source"], "auto")
        self.assertEqual(auto["threads"], value["threads"])

    def test_manual_rejects_invalid_counts_and_partial_modes(self):
        hardware = {"supported": False, "reason": "미탐지"}
        queries = ["mode=manual&p=0&e=8&h=0&q=90", "mode=manual&p=4&e=-1&h=0&q=90",
                   "mode=manual&p=4&e=8&h=5&q=90", "mode=manual&p=4.5&e=8&h=0&q=90",
                   "mode=manual&p=4&e=8&h=&q=90", "mode=manual&p=4&p=5&e=8&h=0&q=90",
                   "mode=manual&p=4&e=8&q=90", "p=4&e=8&h=4&q=90",
                   "mode=manual&p=4&e=8&h=0&q=nan", "mode=manual&p=4096&e=1&h=0&q=90"]
        for query in queries:
            with self.subTest(query=query):
                self.assertEqual(api_result('/api/recommend?' + query, hardware)[0], 400)

    def test_cli_without_measurement(self):
        hardware = {"supported": True, "p": 4, "e": 8, "h": 4}
        with patch("thread_app.detect_hardware", return_value=hardware), patch("sys.argv", ["thread_app.py", "--q", "90"]), patch("builtins.print") as output:
            main()
            self.assertEqual(json.loads(output.call_args.args[0])["threads"], 10)
        with patch("thread_app.detect_hardware", return_value={"supported": False, "reason": "미지원"}), patch("sys.argv", ["thread_app.py"]), patch("builtins.print"):
            with self.assertRaises(SystemExit) as error:
                main()
            self.assertEqual(error.exception.code, 1)

    def test_api_validation_and_unsupported(self):
        hardware = {"supported": True, "p": 4, "e": 8, "h": 4}
        for query in ("", "q=nan", "q=inf", "q=90&q=80", "q=", "q=49", "q=90&x=1"):
            self.assertEqual(api_result("/api/recommend?" + query, hardware)[0], 400)
        self.assertEqual(api_result("/missing", hardware)[0], 404)
        self.assertEqual(api_result("/api/hardware", hardware), (200, hardware))
        self.assertEqual(api_result("/api/recommend?q=90", {"supported": False, "reason": "미지원"})[0], 422)

    def test_http_ui_and_calculation(self):
        hardware = {"supported": True, "model": "Fixture CPU", "p": 4, "e": 8, "h": 4, "logical": 16}
        with patch("thread_app.detect_hardware", return_value=hardware):
            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base = f"http://127.0.0.1:{server.server_port}"
                with urlopen(base + "/") as response:
                    page = response.read().decode()
                    self.assertIn('id="q"', page)
                    self.assertIn("실제 측정이나 시스템 설정 변경은 하지 않습니다", page)
                    self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
                with urlopen(base + "/api/hardware") as response:
                    self.assertEqual(json.load(response), hardware)
                with urlopen(base + "/api/recommend?q=90") as response:
                    self.assertEqual(json.load(response)["threads"], 10)
                with urlopen(base + "/api/recommend?mode=manual&p=4&e=8&h=4&q=90") as response:
                    result = json.load(response)
                    self.assertEqual(result["threads"], 10)
                    self.assertEqual(result["input_source"], "manual")
                with self.assertRaises(HTTPError) as error:
                    urlopen(base + "/api/recommend?q=nan")
                self.assertEqual(error.exception.code, 400)
                error.exception.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join()


if __name__ == "__main__":
    unittest.main()

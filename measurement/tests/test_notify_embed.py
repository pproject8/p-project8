import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import notify

SETTINGS = {"discord_webhook_url": "https://discord.test/hook"}
META = {"pipeline_commit": "0963165abcdef", "pipeline_dirty": False, "cpu_governor": "performance"}
REQ = {"model": "m.gguf", "threads": [4, 12], "prompt_tokens": [512], "gen_tokens": [128], "repeat": 20, "warmup_s": 40}


def payload(call):
    with patch("notify.urllib.request.urlopen") as urlopen:
        call()
    return json.loads(urlopen.call_args.args[0].data)


def fields(data):
    return {f["name"]: f["value"] for f in data["embeds"][0]["fields"]}


class EmbedTests(unittest.TestCase):
    def test_color_follows_state(self):
        start = payload(lambda: notify.notify_start(SETTINGS, "r", "u", REQ, 4, META))
        self.assertEqual(start["embeds"][0]["color"], notify.COLORS["start"])
        for state in ("done", "partial", "failed"):
            with self.subTest(state=state):
                end = payload(lambda: notify.notify_end(SETTINGS, "r", state, meta=META))
                self.assertEqual(end["embeds"][0]["color"], notify.COLORS[state])

    def test_start_lists_request_conditions(self):
        f = fields(payload(lambda: notify.notify_start(SETTINGS, "r", "u", REQ, 4, META)))
        self.assertEqual((f["모델"], f["스레드"], f["입력 길이"], f["반복"], f["warmup_s"]),
                         ("m.gguf", "4, 12", "512", "20", "40"))

    def test_end_summarizes_each_condition_with_cv_and_truncates(self):
        rows = [{"test": "pp512", "threads": "12", "avg_ts": "74.84", "stddev_ts": "0.10"}]
        f = fields(payload(lambda: notify.notify_end(SETTINGS, "r", "done", meta=META, rows=rows)))
        self.assertEqual(f["결과 요약"], "pp512 t12: 74.84 tok/s (CV 0.13%)")
        many = rows * 100
        summary = fields(payload(lambda: notify.notify_end(SETTINGS, "r", "done", meta=META, rows=many)))["결과 요약"]
        self.assertLessEqual(len(summary), notify.FIELD_LIMIT)
        self.assertRegex(summary, r"외 \d+개$")

    def test_footer_has_commit_dirty_and_governor(self):
        data = payload(lambda: notify.notify_end(SETTINGS, "r", "done", meta=META))
        self.assertEqual(data["embeds"][0]["footer"]["text"], "commit 0963165 | dirty False | governor performance")

    def test_mentions_unchanged(self):
        start = payload(lambda: notify.notify_start(SETTINGS, "r", "u", REQ, 4, META))
        self.assertEqual((start["content"], start["allowed_mentions"]), ("@everyone\n", {"parse": ["everyone"]}))
        risk = payload(lambda: notify.risk_notifier(SETTINGS, "r")(
            dict(order=1, total=2, test="pp8", threads=1, reason="x")))
        self.assertNotIn("embeds", risk)
        self.assertEqual(risk["allowed_mentions"], {"parse": []})

    def test_broken_rows_and_values_never_raise(self):
        rows = [{"test": "pp512", "threads": "12", "avg_ts": None, "stddev_ts": ""},
                {"test": "pp512", "threads": "12", "load_mode": "mlock", "avg_ts": "10", "stddev_ts": "1"}]
        f = fields(payload(lambda: notify.notify_end(SETTINGS, "r", "done", note=ValueError("x"), rows=rows)))
        self.assertEqual(f["결과 요약"], "pp512 t12: 미기록 (CV 미기록)\npp512 t12 mlock: 10.00 tok/s (CV 10.00%)")
        self.assertEqual(f["사유"], "x")

    def test_footer_marks_missing_values(self):
        meta = {"pipeline_commit": None, "pipeline_dirty": None}
        data = payload(lambda: notify.notify_end(SETTINGS, "r", "done", meta=meta))
        self.assertEqual(data["embeds"][0]["footer"]["text"], "commit ? | dirty ? | governor ?")

    def test_corrupt_results_file_reads_as_empty(self):
        import tempfile, worker
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "results.csv").write_bytes(b"test,avg\n\xff\xfe\x00")
            self.assertEqual(worker.read_results(tmp), [])


if __name__ == "__main__":
    unittest.main()

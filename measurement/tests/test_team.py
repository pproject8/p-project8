import argparse
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import team
import notify


class TeamQueueTests(unittest.TestCase):
    def setUp(self):
        platform_patch = patch("worker.platform.platform", return_value="test-platform")
        platform_patch.start()
        self.addCleanup(platform_patch.stop)
        info_patch = patch("worker.system_info", return_value={"kernel": "test"})
        info_patch.start()
        self.addCleanup(info_patch.stop)
        version_patch = patch("worker.code_version", return_value={"pipeline_commit": "test-commit", "pipeline_dirty": False})
        version_patch.start()
        self.addCleanup(version_patch.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        (root / "model.gguf").write_bytes(b"fake model")
        (root / "bench").touch()
        self.settings = dict(bench_path=str(root / "bench"), models_dir=str(root),
                             work_dir=str(root / "work"), default_model="model.gguf")
        self.base = team.prepare(self.settings)

    def submit(self):
        args = argparse.Namespace(request="baseline", model=None, threads=[1],
                                  repeat=1, prompt_tokens=[8], gen_tokens=[4])
        with contextlib.redirect_stdout(io.StringIO()):
            return team.submit(args, self.settings, self.base)

    def success(self, cmd, *args, **kwargs):
        prompt = cmd[cmd.index("-p") + 1]
        gen = cmd[cmd.index("-n") + 1]
        csv = "n_prompt,n_gen,test_time,cpu_info,build_commit,model_filename,n_threads,avg_ts,stddev_ts\n"
        csv += f"{prompt},{gen},now,cpu,commit,model.gguf,1,10,1\n"
        return subprocess.CompletedProcess(cmd, 0, csv, "")

    def test_unique_atomic_submission(self):
        a, b = self.submit(), self.submit()
        self.assertNotEqual(a, b)
        self.assertEqual(len(list((self.base / "queue").glob("*.yaml"))), 2)
        self.assertFalse(list((self.base / "queue").glob("*.tmp")))

    def test_success_moves_to_done_and_saves_csv(self):
        ident = self.submit()
        with patch("worker.run_monitored", side_effect=self.success):
            team.process_one(self.base / "queue" / (ident + ".yaml"), self.settings, self.base)
        self.assertTrue((self.base / "done" / (ident + ".yaml")).is_file())
        meta = json.loads((self.base / "results" / ident / "meta.json").read_text())
        self.assertEqual((meta["ok"], meta["failed"]), (2, 0))
        self.assertEqual(meta["pipeline_commit"], "test-commit")
        # Missing optional server preserves successful TPS and records TTFT failure.
        self.assertEqual(meta["ttft_measurement"]["status"], "unavailable")
        self.assertTrue((self.base / "results" / ident / "ttft.csv").is_file())
        self.assertIn("pp8", (self.base / "results" / ident / "results.csv").read_text())

    def test_partial_failure_is_visible(self):
        ident = self.submit()
        calls = iter([False, True])
        def bench(cmd, *args, **kwargs):
            return self.success(cmd, **kwargs) if next(calls) else subprocess.CompletedProcess(cmd, 1, "", "bad")
        with patch("worker.run_monitored", side_effect=bench):
            team.process_one(self.base / "queue" / (ident + ".yaml"), self.settings, self.base)
        self.assertEqual(team.outcome(self.base, ident, "done"), "partial")

    def test_timeouts_move_request_to_failed(self):
        ident = self.submit()
        with patch("worker.run_monitored", side_effect=subprocess.TimeoutExpired("bench", 1)):
            team.process_one(self.base / "queue" / (ident + ".yaml"), self.settings, self.base)
        self.assertTrue((self.base / "failed" / (ident + ".yaml")).is_file())

    def test_reject_path_traversal_and_bad_numbers(self):
        req = dict(model="../model.gguf", repeat=1, threads=[1], prompt_tokens=[8], gen_tokens=[4])
        with self.assertRaises(ValueError):
            team.validate(req, self.settings)
        req.update(model="model.gguf", threads=[True])
        with self.assertRaises(ValueError):
            team.validate(req, self.settings)
        with self.assertRaises(ValueError):
            team.check_id("../private")

    def test_submit_rejects_explicit_cold_without_drop_helper(self):
        req = dict(model="model.gguf", repeat=1, threads=[1], prompt_tokens=[8], gen_tokens=[4], cache="cold")
        settings = {**self.settings, "drop_caches_path": str(self.base / "missing")}
        with self.assertRaisesRegex(ValueError, "캐시 비우기"):
            team.validate(req, settings)

    def run_with_webhook(self, bench, urlopen=None):
        self.settings["discord_webhook_url"] = "https://discord.test/hook"
        ident = self.submit()
        sent = []
        def fake(request, timeout):
            data = json.loads(request.data)
            text = data["content"].removeprefix("@everyone\n")
            for e in data.get("embeds", []):
                text += "\n".join([e["title"]] + [f"{f['name']}: {f['value']}" for f in e["fields"]])
            sent.append(text)
            return contextlib.nullcontext()
        with patch("worker.run_monitored", side_effect=bench), \
                patch("notify.urllib.request.urlopen", side_effect=urlopen or fake), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            team.process_one(self.base / "queue" / (ident + ".yaml"), self.settings, self.base)
        return ident, sent

    def test_webhook_gets_start_and_end_with_outcome_and_elapsed(self):
        ident, sent = self.run_with_webhook(self.success)
        self.assertEqual(len(sent), 2)
        self.assertIn(ident, sent[0]); self.assertIn("제출자:", sent[0]); self.assertIn("조건 수: 2", sent[0])
        self.assertIn("결과: done", sent[1]); self.assertIn("소요 시간:", sent[1])

    def test_webhook_gets_risk_signal_for_failed_and_timed_out_conditions(self):
        calls = iter(["fail", "timeout"])
        def bench(cmd, *args, **kwargs):
            if next(calls) == "fail":
                return subprocess.CompletedProcess(cmd, 1, "", "bad")
            raise subprocess.TimeoutExpired("bench", 1)
        _, sent = self.run_with_webhook(bench)
        risks = [m for m in sent if m.startswith("위험 신호")]
        self.assertEqual(len(risks), 2)
        self.assertIn("종료 코드 1", risks[0]); self.assertIn("시간 초과", risks[1])
        self.assertIn("결과: failed", sent[-1])

    def test_failure_before_start_notice_does_not_ping_everyone(self):
        ident = self.submit()
        self.settings["discord_webhook_url"] = "https://discord.test/hook"
        payloads = []
        def fake(request, timeout):
            payloads.append(json.loads(request.data)); return contextlib.nullcontext()
        with patch("worker.sha256_file", side_effect=OSError("disk")), \
                patch("notify.urllib.request.urlopen", side_effect=fake), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            team.process_one(self.base / "queue" / (ident + ".yaml"), self.settings, self.base)
        self.assertEqual(len(payloads), 1)
        self.assertEqual(payloads[0]["allowed_mentions"], {"parse": []})

    def test_partial_outcome_reaches_webhook(self):
        calls = iter([False, True])
        def bench(cmd, *args, **kwargs):
            return self.success(cmd) if next(calls) else subprocess.CompletedProcess(cmd, 1, "", "bad")
        _, sent = self.run_with_webhook(bench)
        self.assertIn("결과: partial", sent[-1])

    def test_webhook_failure_never_stops_measurement(self):
        import urllib.error
        ident, _ = self.run_with_webhook(self.success, urlopen=urllib.error.URLError("down"))
        self.assertTrue((self.base / "done" / (ident + ".yaml")).is_file())
        meta = json.loads((self.base / "results" / ident / "meta.json").read_text())
        self.assertEqual(meta["ok"], 2)

    @unittest.skipUnless(sys.platform == "linux", "Linux flock")
    def test_recovered_running_request_reaches_webhook_as_failed(self):
        self.settings["discord_webhook_url"] = "https://discord.test/hook"
        ident = self.submit()
        (self.base / "queue" / (ident + ".yaml")).rename(self.base / "running" / (ident + ".yaml"))
        with patch("notify.send") as send, patch("worker.run_monitored", side_effect=self.success), \
                contextlib.redirect_stdout(io.StringIO()):
            team.worker(self.settings, self.base, once=True)
        self.assertIn("결과: failed", send.call_args_list[0].args[1])
        self.assertIn(ident, send.call_args_list[0].args[1])

    def test_risk_notices_stop_at_limit_and_end_notice_counts_failures(self):
        self.settings["discord_webhook_url"] = "https://discord.test/hook"
        args = argparse.Namespace(request="baseline", model=None, threads=[1, 2, 4],
                                  repeat=1, prompt_tokens=[8], gen_tokens=[4])
        with contextlib.redirect_stdout(io.StringIO()):
            ident = team.submit(args, self.settings, self.base)
        sent = []
        with patch("worker.run_monitored", side_effect=lambda cmd, *a, **k: subprocess.CompletedProcess(cmd, 1, "", "bad")), \
                patch("notify.send", side_effect=lambda settings, text, **kw: sent.append(text)), \
                contextlib.redirect_stdout(io.StringIO()):
            team.process_one(self.base / "queue" / (ident + ".yaml"), self.settings, self.base)
        self.assertEqual(sum(m.startswith("위험 신호") for m in sent), notify.RISK_NOTICE_LIMIT)
        self.assertIn("실패 조건: 6개", sent[-1])

    def test_risk_notice_names_load_mode(self):
        notices = []
        with patch("notify.send", side_effect=lambda settings, text, **kw: notices.append(text)):
            notify.risk_notifier({}, "req")(dict(order=2, total=4, test="tg4", threads=1, reason="시간 초과", load_mode="dio"))
        self.assertIn("스레드 1 dio 실패 (시간 초과)", notices[0])

    def test_interrupt_before_finish_defers_end_notice_to_recovery(self):
        ident = self.submit()
        sent = []
        with patch("team.run_request", side_effect=KeyboardInterrupt), \
                patch("notify.send", side_effect=lambda settings, text, **kw: sent.append(text)), \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaises(KeyboardInterrupt):
            team.process_one(self.base / "queue" / (ident + ".yaml"), self.settings, self.base)
        self.assertTrue(sent[-1].startswith("측정 중단"))
        self.assertFalse(any(m.startswith("측정 종료") for m in sent))
        self.assertTrue((self.base / "running" / (ident + ".yaml")).is_file())

    def test_no_webhook_setting_sends_nothing(self):
        ident = self.submit()
        with patch("worker.run_monitored", side_effect=self.success), \
                patch("notify.urllib.request.urlopen") as urlopen, contextlib.redirect_stdout(io.StringIO()):
            team.process_one(self.base / "queue" / (ident + ".yaml"), self.settings, self.base)
        urlopen.assert_not_called()

    @unittest.skipUnless(sys.platform == "linux", "Linux flock")
    def test_second_worker_cannot_recover_running_request(self):
        import fcntl
        ident = self.submit()
        (self.base / "queue" / (ident + ".yaml")).rename(self.base / "running" / (ident + ".yaml"))
        with (self.base / "worker.lock").open("a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(ValueError):
                team.worker(self.settings, self.base, once=True)
        self.assertTrue((self.base / "running" / (ident + ".yaml")).exists())

    @unittest.skipUnless(sys.platform == "linux", "Linux worker")
    def test_restart_preserves_results_and_marks_interrupted_request(self):
        ident = self.submit()
        (self.base / "queue" / (ident + ".yaml")).rename(self.base / "running" / (ident + ".yaml"))
        folder = self.base / "results" / ident
        folder.mkdir()
        (folder / "results.csv").write_text("partial data", encoding="utf-8")
        team.worker(self.settings, self.base, once=True)
        self.assertTrue((self.base / "failed" / (ident + ".yaml")).exists())
        self.assertEqual((folder / "results.csv").read_text(), "partial data")


if __name__ == "__main__":
    unittest.main()

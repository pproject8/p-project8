import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import notify
import worker

HOOK = 'https://discord.test/hook'


def bench(cmd, *args, **kwargs):
    p = cmd[cmd.index('-p') + 1]; n = cmd[cmd.index('-n') + 1]
    out = 'n_prompt,n_gen,test_time,cpu_info,build_commit,model_filename,n_threads,avg_ts,stddev_ts\n'
    return subprocess.CompletedProcess(cmd, 0, out + f'{p},{n},now,cpu,build,model.gguf,1,10,1\n', '')


def failing_bench(cmd, *args, **kwargs):
    return subprocess.CompletedProcess(cmd, 1, '', 'boom')


class DirectRunNotifyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / 'model.gguf').write_bytes(b'fake'); (self.root / 'bench').touch()
        self.shared = self.root / 'shared.yaml'
        self.shared.write_text(yaml.safe_dump({'discord_webhook_url': HOOK}))
        self.settings = dict(bench_path=str(self.root / 'bench'), models_dir=str(self.root),
                             work_dir=str(self.root / 'work'))
        for target, value in [('worker.system_info', {}), ('worker.code_version', {}),
                              ('worker.platform.platform', 'test'),
                              ('worker.run_ttft', dict(status='disabled', conditions=[])),
                              ('worker.run_loading', dict(status='disabled', conditions=[]))]:
            p = patch(target, return_value=value); p.start(); self.addCleanup(p.stop)
        p = patch('notify.SHARED_SETTINGS', str(self.shared)); p.start(); self.addCleanup(p.stop)
        self.request = self.root / 'request.yaml'
        self.request.write_text(yaml.safe_dump(dict(name='n', model='model.gguf', repeat=1,
                                                    threads=[1, 2], prompt_tokens=[8], gen_tokens=[4])))

    def run_direct(self, side_effect=bench, settings=None):
        sent = []
        with contextlib.redirect_stdout(io.StringIO()), \
             patch('worker.run_monitored', side_effect=side_effect), \
             patch('notify.send', side_effect=lambda s, text, **kw: sent.append((s.get('discord_webhook_url'), text))):
            worker.run_direct(self.request, settings or self.settings)
        return sent

    def test_shared_webhook_reports_start_and_end_with_duration(self):
        sent = self.run_direct()
        self.assertEqual([url for url, _ in sent], [HOOK, HOOK])
        self.assertTrue(sent[0][1].startswith('측정 시작:'))
        self.assertIn('결과: done', sent[1][1]); self.assertIn('소요 시간:', sent[1][1])

    def test_condition_failures_are_capped_like_shared_worker(self):
        sent = self.run_direct(failing_bench)
        risks = [t for _, t in sent if t.startswith('위험 신호')]
        self.assertEqual(len(risks), notify.RISK_NOTICE_LIMIT)
        self.assertIn('결과: failed', sent[-1][1])

    def test_run_request_sends_nothing(self):
        with contextlib.redirect_stdout(io.StringIO()), patch('worker.run_monitored', side_effect=bench), \
             patch('notify.send') as send:
            worker.run_request(self.request, self.settings, req_id='r')
        send.assert_not_called()

    def test_empty_personal_value_disables_and_missing_everywhere_is_silent(self):
        self.assertEqual(notify.with_shared_webhook({'discord_webhook_url': ''}, str(self.shared))['discord_webhook_url'], '')
        self.assertNotIn('discord_webhook_url', notify.with_shared_webhook({}, str(self.root / 'none.yaml')))
        with patch('notify.urllib.request.urlopen') as urlopen:
            self.assertFalse(notify.send({'discord_webhook_url': ''}, 'x'))
        urlopen.assert_not_called()

    def test_invalid_request_fails_before_any_notice(self):
        self.request.write_text(yaml.safe_dump(dict(name='n', model='missing.gguf', repeat=1,
                                                    threads=[1], prompt_tokens=[8], gen_tokens=[4])))
        with patch('notify.send') as send, self.assertRaises(FileNotFoundError), \
             contextlib.redirect_stdout(io.StringIO()):
            worker.run_direct(self.request, self.settings)
        send.assert_not_called()

    def test_interrupt_after_tps_reports_preserved_result(self):
        sent = []
        with contextlib.redirect_stdout(io.StringIO()), patch('worker.run_monitored', side_effect=bench), \
             patch('worker.run_loading', side_effect=KeyboardInterrupt()), \
             patch('notify.send', side_effect=lambda s, text, **kw: sent.append(text)), \
             self.assertRaises(KeyboardInterrupt):
            worker.run_direct(self.request, self.settings)
        self.assertIn('결과: done', sent[-1]); self.assertIn('KeyboardInterrupt', sent[-1])


if __name__ == '__main__':
    unittest.main()

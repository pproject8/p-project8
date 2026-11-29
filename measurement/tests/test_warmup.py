import contextlib
import csv
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import worker


def bench_output(cmd):
    p = cmd[cmd.index('-p') + 1]; n = cmd[cmd.index('-n') + 1]
    out = 'n_prompt,n_gen,test_time,cpu_info,build_commit,model_filename,n_threads,avg_ts,stddev_ts\n'
    return subprocess.CompletedProcess(cmd, 0, out + f'{p},{n},now,cpu,build,model.gguf,1,10,1\n', '')


class FakeClock:
    def __init__(self, step):
        self.t, self.step = 0.0, step

    def __call__(self):
        return self.t

    def advance(self, *args, **kwargs):
        self.t += self.step
        return bench_output(args[0])


class WarmupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / 'model.gguf').write_bytes(b'fake'); (self.root / 'bench').touch()
        self.settings = dict(bench_path=str(self.root / 'bench'), models_dir=str(self.root),
                             work_dir=str(self.root / 'work'))
        for target, value in [('worker.system_info', {}), ('worker.code_version', {}),
                              ('worker.platform.platform', 'test'),
                              ('worker.run_ttft', dict(status='disabled', conditions=[])),
                              ('worker.run_loading', dict(status='disabled', conditions=[]))]:
            p = patch(target, return_value=value); p.start(); self.addCleanup(p.stop)

    def run_request(self, **extra):
        req = dict(name='w', model='model.gguf', repeat=1, threads=[2, 4], prompt_tokens=[8], gen_tokens=[4], **extra)
        path = self.root / 'request.yaml'; path.write_text(yaml.safe_dump(req))
        with contextlib.redirect_stdout(io.StringIO()), \
             patch('worker.run_monitored', side_effect=lambda cmd, *a, **k: bench_output(cmd)), \
             patch('worker.subprocess.run', side_effect=lambda cmd, **k: bench_output(cmd)) as warm:
            worker.run_request(path, self.settings, req_id='r')
        folder = self.root / 'work/results/r'
        rows = list(csv.DictReader(io.StringIO((folder / 'results.csv').read_text())))
        return warm, json.loads((folder / 'meta.json').read_text()), rows

    def test_warmup_runs_until_requested_seconds_at_max_threads(self):
        clock = FakeClock(15)
        with patch('worker.subprocess.run', side_effect=clock.advance) as run:
            info = worker.run_warmup('bench', 'm', {'threads': [2, 4]}, 40, io.StringIO(), clock=clock)
        self.assertEqual(run.call_count, 3)
        self.assertGreaterEqual(info['elapsed_s'], 40)
        cmd = run.call_args.args[0]
        self.assertEqual(cmd[cmd.index('-t') + 1], '4')

    def test_warmup_results_stay_out_of_results_csv(self):
        warm, meta, rows = self.run_request(warmup_s=1)
        self.assertGreaterEqual(warm.call_count, 1)
        self.assertEqual(meta['warmup']['status'], 'ok')
        self.assertEqual(sorted(r['test'] for r in rows), ['pp8', 'pp8', 'tg4', 'tg4'])

    def test_request_without_warmup_is_unchanged(self):
        warm, meta, rows = self.run_request()
        warm.assert_not_called()
        self.assertNotIn('warmup', meta)
        self.assertEqual(len(rows), 4)

    def test_failing_bench_stops_warmup_instead_of_spinning(self):
        fail = subprocess.CompletedProcess([], 1, '', 'boom')
        with patch('worker.subprocess.run', return_value=fail) as run:
            info = worker.run_warmup('bench', 'm', {'threads': [1]}, 40, io.StringIO(), clock=lambda: 0.0)
        self.assertEqual((run.call_count, info['status']), (1, 'failed'))

    def test_invalid_warmup_values_are_rejected(self):
        for value in (-1, 1.5, True, '40'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                worker.validate_warmup({'warmup_s': value})
        worker.validate_warmup({'warmup_s': 0})


if __name__ == '__main__':
    unittest.main()

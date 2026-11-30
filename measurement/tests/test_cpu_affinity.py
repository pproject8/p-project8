import argparse
import contextlib
import csv
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import cpu_affinity
import cpu_monitor
import summary
import team
import worker


class CPUListTests(unittest.TestCase):
    def test_submission_uses_target_cpu_numbers_without_local_linux_tools(self):
        with patch('cpu_affinity.sys.platform', 'win32'), \
                patch('cpu_affinity.os.sched_getaffinity', create=True) as affinity, \
                patch('cpu_affinity.shutil.which') as which:
            cpu_affinity.validate_cpus({'cpus': ['0-7', '8-15', '0,2-3']}, for_submission=True)
            for values in [['16'], ['0--7'], ['0-16'], [], '0-7']:
                with self.subTest(values=values), self.assertRaises(ValueError):
                    cpu_affinity.validate_cpus({'cpus': values}, for_submission=True)
        affinity.assert_not_called()
        which.assert_not_called()

    def test_ranges_and_lists(self):
        self.assertEqual(cpu_affinity.parse_cpu_list("0,2-4,4", set(range(16))), {0, 2, 3, 4})
        self.assertEqual(cpu_affinity.parse_cpu_list("8-15", set(range(16))), set(range(8, 16)))

    def test_invalid_or_unavailable_cpu_lists(self):
        for value in [None, True, 1, [], "", "-1", "0-", "3-1", "1,,2", "0;pwd",
                      "0 1", "0-7:2", "16", "0-9999999999", "0,16", "1\n"]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                cpu_affinity.parse_cpu_list(value, set(range(16)))
        # CPU numbering can contain holes and worker cpusets can be restricted.
        with self.assertRaises(ValueError):
            cpu_affinity.parse_cpu_list("0-3", {0, 1, 3})

    def test_omitted_cpus_needs_no_linux_tools(self):
        with patch('cpu_affinity.sys.platform', 'win32'), patch('cpu_affinity.shutil.which') as which:
            cpu_affinity.validate_cpus({})
        which.assert_not_called()

    def test_validation_requires_list_linux_and_taskset(self):
        for value in [[], "0-7", None, 8]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                cpu_affinity.validate_cpus({'cpus': value})
        with patch('cpu_affinity.sys.platform', 'win32'), self.assertRaisesRegex(ValueError, 'Linux'):
            cpu_affinity.validate_cpus({'cpus': ['0']})
        with patch('cpu_affinity.sys.platform', 'linux'), \
                patch('cpu_affinity.os.sched_getaffinity', return_value={0, 1}, create=True), \
                patch('cpu_affinity.shutil.which', return_value=None), self.assertRaisesRegex(ValueError, 'taskset'):
            cpu_affinity.validate_cpus({'cpus': ['0']})


class AffinityWorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / 'model.gguf').write_bytes(b'test model')
        (self.root / 'bench').touch()
        self.settings = dict(bench_path=str(self.root/'bench'), models_dir=str(self.root),
                             work_dir=str(self.root/'work'))
        self.req = dict(model='model.gguf', repeat=1, threads=[2], prompt_tokens=[8],
                        gen_tokens=[4], ttft=False, measure_loading=False)
        self.path = self.root / 'request.yaml'
        for mocked in [patch('cpu_affinity.sys.platform', 'linux'),
                       patch('cpu_affinity.os.sched_getaffinity', return_value=set(range(16)), create=True),
                       patch('cpu_affinity.shutil.which', return_value='/usr/bin/taskset'),
                       patch('worker.system_info', return_value={}),
                       patch('worker.code_version', return_value={}),
                       patch('worker.platform.platform', return_value='test')]:
            mocked.start()
            self.addCleanup(mocked.stop)

    def bench(self, cmd, monitor, context, timeout):
        p, n = cmd[cmd.index('-p') + 1], cmd[cmd.index('-n') + 1]
        text = ('n_prompt,n_gen,test_time,cpu_info,build_commit,model_filename,n_threads,avg_ts,stddev_ts\n'
                f'{p},{n},now,cpu,build,model.gguf,2,10,1\n')
        result = subprocess.CompletedProcess(cmd, 0, text, '')
        result.monitor_summary = {**context, 'status': 'ok', 'samples': 1}
        return result

    def run_request(self, ident='test', runner=None):
        self.path.write_text(yaml.safe_dump(self.req), encoding='utf-8')
        out = io.StringIO()
        with contextlib.redirect_stdout(out), \
                patch('worker.run_monitored', side_effect=runner or self.bench) as bench:
            worker.run_request(self.path, self.settings, ident)
        self.last_output = out.getvalue()
        return self.root/'work'/'results'/ident, bench

    def test_cpu_sets_multiply_conditions_and_preserve_load_mode_axis(self):
        self.req.update(cpus=['0-7', '8-15'], threads=[2, 4], load_mode=['auto', 'mmap'])
        self.assertEqual(len(worker.build_combos(self.req)), 16)
        folder, bench = self.run_request()
        rows = list(csv.DictReader(io.StringIO((folder/'results.csv').read_text(encoding='utf-8'))))
        self.assertEqual(len(rows), 16)
        for row, call in zip(rows, bench.call_args_list):
            cmd, _, context = call.args
            self.assertEqual(cmd[:3], ['taskset', '-c', row['cpus']])
            self.assertEqual(context['cpus'], row['cpus'])
            self.assertEqual(cmd[cmd.index('-lm')+1], row['load_mode'])
        for filename in ['monitor.csv', 'loading.csv']:
            self.assertIn('cpus', (folder/filename).read_text().splitlines()[0].split(','))
        meta = json.loads((folder/'meta.json').read_text())
        self.assertEqual([x['cpus'] for x in meta['cpu_monitor']['conditions']], [r['cpus'] for r in rows])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            summary.show(folder)
        self.assertIn('고정 CPU 집합       : 8-15', out.getvalue())

    def test_without_cpus_preserves_command_and_csv_headers(self):
        folder, bench = self.run_request()
        self.assertNotIn('cpus=', self.last_output)
        self.assertTrue(all(c.args[0][0] == self.settings['bench_path'] for c in bench.call_args_list))
        for name, fields in [('results.csv', worker.FIELDS), ('loading.csv', worker.LOADING_FIELDS),
                             ('monitor.csv', cpu_monitor.MONITOR_FIELDS)]:
            self.assertEqual((folder/name).read_text().splitlines()[0], ','.join(fields))
        self.assertEqual(len(worker.build_combos(self.req)), 2)

    def test_invalid_cpus_rejected_before_files_or_launch_in_both_entry_points(self):
        self.req['cpus'] = ['16']
        with self.assertRaises(ValueError):
            team.validate(self.req, self.settings)
        with patch('worker.run_monitored') as launch, self.assertRaises(ValueError):
            self.run_request()
        launch.assert_not_called()
        self.assertFalse((self.root/'work'/'results').exists())

    def test_queue_submission_validates_and_records_cpus(self):
        self.req['cpus'] = ['0-7', '8-15']
        self.path.write_text(yaml.safe_dump(self.req), encoding='utf-8')
        base = team.prepare(self.settings)
        import argparse
        with contextlib.redirect_stdout(io.StringIO()):
            ident = team.submit(argparse.Namespace(request=str(self.path)), self.settings, base)
        self.assertEqual(yaml.safe_load((base/'queue'/f'{ident}.yaml').read_text())['cpus'], self.req['cpus'])

    def test_failed_and_timeout_conditions_keep_cpu_identity(self):
        self.req['cpus'] = ['0-7', '8-15']
        calls = 0
        def failing(cmd, monitor, context, timeout):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise subprocess.TimeoutExpired(cmd, timeout)
            if calls == 2:
                return subprocess.CompletedProcess(cmd, 1, '', 'failure')
            return self.bench(cmd, monitor, context, timeout)
        folder, _ = self.run_request(runner=failing)
        meta = json.loads((folder/'meta.json').read_text())
        self.assertEqual((meta['ok'], meta['failed']), (2, 2))
        self.assertEqual([x['cpus'] for x in meta['cpu_monitor']['conditions']], ['0-7', '8-15', '0-7', '8-15'])
        self.assertIn('시간 초과: p=8 n=0 t=2 cpus=0-7', self.last_output)
        self.assertIn('실패: p=8 n=0 t=2 cpus=8-15', self.last_output)
        self.assertIn('tg4 스레드 2 cpus=0-7 10.0', self.last_output)
        self.assertIn('tg4 스레드 2 cpus=8-15 10.0', self.last_output)

    def test_narrow_submitter_can_queue_for_wider_worker(self):
        self.req['cpus'] = ['8-15']
        self.path.write_text(yaml.safe_dump(self.req), encoding='utf-8')
        base = team.prepare(self.settings)
        with contextlib.redirect_stdout(io.StringIO()), \
                patch('cpu_affinity.os.sched_getaffinity', return_value={0}) as affinity, \
                patch('cpu_affinity.shutil.which', return_value=None) as which:
            ident = team.submit(argparse.Namespace(request=str(self.path)), self.settings, base)
        affinity.assert_not_called()
        which.assert_not_called()
        with contextlib.redirect_stdout(io.StringIO()), \
                patch('worker.run_monitored', side_effect=self.bench) as bench, \
                patch('notify.send'):
            team.process_one(base/'queue'/f'{ident}.yaml', self.settings, base)
        self.assertTrue((base/'done'/f'{ident}.yaml').exists())
        self.assertEqual(bench.call_count, 2)
        self.assertTrue(all(c.args[0][:3] == ['taskset', '-c', '8-15'] for c in bench.call_args_list))

    def test_worker_rejects_queued_cpu_set_outside_its_own_affinity(self):
        self.req.update(cpus=['8-15'], warmup_s=40)
        self.path.write_text(yaml.safe_dump(self.req), encoding='utf-8')
        base = team.prepare(self.settings)
        with contextlib.redirect_stdout(io.StringIO()):
            ident = team.submit(argparse.Namespace(request=str(self.path)), self.settings, base)
        with contextlib.redirect_stdout(io.StringIO()), \
                patch('cpu_affinity.os.sched_getaffinity', return_value={0}), \
                patch('worker.run_monitored') as bench, patch('worker.run_warmup') as warmup, \
                patch('notify.notify_start') as start, patch('notify.notify_end') as end:
            team.process_one(base/'queue'/f'{ident}.yaml', self.settings, base)
        self.assertTrue((base/'failed'/f'{ident}.yaml').exists())
        self.assertIn('CPU', (base/'results'/ident/'error.txt').read_text(encoding='utf-8'))
        self.assertFalse((base/'results'/ident/'results.csv').exists())
        bench.assert_not_called()
        warmup.assert_not_called()
        start.assert_not_called()
        self.assertFalse(end.call_args.kwargs['everyone'])

    def test_shuffle_keeps_cpu_sets_and_is_repeatable(self):
        self.req.update(cpus=['0-7', '8-15'], threads=[2, 4], shuffle=True, seed=5)
        _, first = self.run_request('first')
        _, second = self.run_request('second')
        commands = [c.args[0] for c in first.call_args_list]
        self.assertEqual(commands, [c.args[0] for c in second.call_args_list])
        self.assertEqual(sum(c[2] == '0-7' for c in commands), 4)
        self.assertEqual(sum(c[2] == '8-15' for c in commands), 4)

    def test_warmup_precedes_pinned_conditions_and_stays_out_of_results(self):
        self.req.update(cpus=['0-7', '8-15'], warmup_s=40)
        events = []
        warmup = dict(requested_s=40, elapsed_s=42, runs=2, status='ok')
        def warm(*args):
            events.append('warmup')
            self.assertEqual(args[3], 40)
            return warmup
        def bench(cmd, monitor, context, timeout):
            events.append(context['cpus'])
            return self.bench(cmd, monitor, context, timeout)
        with patch('worker.run_warmup', side_effect=warm) as run_warmup:
            folder, calls = self.run_request(runner=bench)
        run_warmup.assert_called_once()
        self.assertEqual(events, ['warmup', '0-7', '8-15', '0-7', '8-15'])
        self.assertEqual(json.loads((folder/'meta.json').read_text())['warmup'], warmup)
        rows = list(csv.DictReader(io.StringIO((folder/'results.csv').read_text())))
        self.assertEqual(len(rows), 4)
        self.assertEqual(calls.call_count, 4)
        self.assertEqual({r['test'] for r in rows}, {'pp8', 'tg4'})

    def test_direct_run_announces_expanded_conditions_once(self):
        self.req['cpus'] = ['0-7', '8-15']
        self.path.write_text(yaml.safe_dump(self.req), encoding='utf-8')
        settings = {**self.settings, 'discord_webhook_url': ''}
        with contextlib.redirect_stdout(io.StringIO()), \
                patch('worker.run_monitored', side_effect=self.bench), \
                patch('notify.notify_start') as start, patch('notify.notify_end') as end:
            worker.run_direct(self.path, settings)
        start.assert_called_once()
        end.assert_called_once()
        self.assertEqual(start.call_args.args[4], 4)
        self.assertEqual(start.call_args.args[3]['cpus'], self.req['cpus'])
        self.assertEqual(end.call_args.args[2], 'done')
        rows = end.call_args.kwargs['rows']
        self.assertEqual(len(rows), 4)
        self.assertEqual({r['cpus'] for r in rows}, set(self.req['cpus']))

    def test_queue_run_preserves_cpu_sets_and_sends_single_start_and_end(self):
        self.req['cpus'] = ['0-7', '8-15']
        self.path.write_text(yaml.safe_dump(self.req), encoding='utf-8')
        base = team.prepare(self.settings)
        with contextlib.redirect_stdout(io.StringIO()), \
                patch('worker.run_monitored', side_effect=self.bench), \
                patch('notify.notify_start') as start, patch('notify.notify_end') as end:
            ident = team.submit(argparse.Namespace(request=str(self.path)), self.settings, base)
            team.process_one(base/'queue'/f'{ident}.yaml', self.settings, base)
        self.assertTrue((base/'done'/f'{ident}.yaml').exists())
        start.assert_called_once()
        end.assert_called_once()
        self.assertEqual(start.call_args.args[4], 4)
        self.assertEqual(end.call_args.args[2], 'done')
        self.assertEqual({r['cpus'] for r in end.call_args.kwargs['rows']}, set(self.req['cpus']))

    def test_invalid_affinity_or_warmup_never_announces_or_starts(self):
        for extra in [dict(cpus=['16'], warmup_s=40), dict(cpus=['0-7'], warmup_s=-1)]:
            with self.subTest(extra=extra):
                self.path.write_text(yaml.safe_dump({**self.req, **extra}), encoding='utf-8')
                with patch('notify.notify_start') as start, patch('notify.notify_end') as end, \
                        patch('worker.run_warmup') as warmup, patch('worker.run_monitored') as bench, \
                        self.assertRaises(ValueError):
                    worker.run_direct(self.path, {**self.settings, 'discord_webhook_url': ''})
                start.assert_not_called()
                end.assert_not_called()
                warmup.assert_not_called()
                bench.assert_not_called()
                self.assertFalse((self.root/'work'/'results').exists())


@unittest.skipUnless(sys.platform == 'linux' and shutil.which('taskset'), 'Linux taskset required')
class TasksetIntegrationTests(unittest.TestCase):
    def test_actual_affinity_survives_exec_and_monitor_records_cpu_set(self):
        available = sorted(os.sched_getaffinity(0))
        for cpu in available[:2]:
            with self.subTest(cpu=cpu), tempfile.TemporaryDirectory() as tmp:
                monitor = Path(tmp)/'monitor.csv'
                cpus = str(cpu)
                context = dict(request_id='test', order=1, test='pp8', threads=1, repeat=1, cpus=cpus)
                monitor.write_text(','.join(cpu_monitor.MONITOR_FIELDS + ['cpus'])+'\n')
                code = 'import os,json,time;print(json.dumps(sorted(os.sched_getaffinity(0))),flush=True);time.sleep(.2)'
                result = cpu_monitor.run_monitored(['taskset', '-c', cpus, sys.executable, '-c', code],
                                                   monitor, context, timeout=3, interval=.05)
                self.assertEqual(result.returncode, 0)
                self.assertEqual(json.loads(result.stdout), [cpu])
                rows = list(csv.DictReader(io.StringIO(monitor.read_text())))
                self.assertTrue(rows)
                self.assertTrue(all(r['cpus'] == cpus for r in rows))
                self.assertEqual(result.monitor_summary['cpus'], cpus)


if __name__ == '__main__':
    unittest.main()

import csv
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from power_monitor import PowerMonitor, attach_token_energy, read_energy, read_energies


@unittest.skipUnless(sys.platform.startswith('linux'), 'Linux sysfs filenames contain colons')
class PowerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.now = 0.
        self.zone("intel-rapl:0", "package-0", 10000000, 100000000)
        self.zone("intel-rapl:0:0", "core", 5000000, 100000000)

    def zone(self, path, name, energy, maximum):
        p = self.root / path
        p.mkdir(exist_ok=True)
        for field, value in (("name", name), ("energy_uj", energy), ("max_energy_range_uj", maximum)):
            (p / field).write_text(str(value))

    def monitor(self, reader=read_energies):
        with patch("power_monitor.sys.platform", "linux"):
            return PowerMonitor(self.root, clock=lambda: self.now, reader=reader)

    def energy(self, value):
        (self.root / "intel-rapl:0/energy_uj").write_text(str(value))

    def test_energy_delta_time_weighted_mean_and_missing_domain(self):
        m = self.monitor();first = m.sample()
        self.assertIsNone(first['cpu_package_power_w'])
        self.assertEqual(first['cpu_package_power_status'], 'baseline')
        self.now = 1; self.energy(30000000)
        self.assertEqual(m.sample()['cpu_package_power_w'], 20)
        self.now = 3; self.energy(90000000)
        row = m.sample(); self.assertEqual(row['cpu_package_power_w'], 30)
        self.assertIsNone(row['cpu_uncore_power_w'])
        self.assertEqual(row['cpu_uncore_power_status'], 'sensor_not_found')
        s = m.summary()['package']
        self.assertAlmostEqual(s['mean_w'], 80/3)
        self.assertEqual(s['max_w'], 30)
        self.assertEqual(s['sampled_energy_j'], 80)

    def test_wraparound_and_real_zero(self):
        self.energy(90000000);m = self.monitor();m.sample()
        self.now = 1;self.energy(10000000)
        self.assertEqual(m.sample()['cpu_package_power_w'], 20)
        self.now = 2
        self.assertEqual(m.sample()['cpu_package_power_w'], 0)

    def test_read_failure_resets_baseline_not_fake_zero(self):
        fail = [False]
        def reader(paths):return {p: (None, 'permission_denied') for p in paths} if fail[0] else read_energies(paths)
        m = self.monitor(reader);m.sample();self.now = 1;fail[0] = True
        row = m.sample();self.assertIsNone(row['cpu_package_power_w'])
        self.assertEqual(row['cpu_package_power_status'], 'permission_denied')
        self.now = 2;fail[0] = False;self.energy(50000000)
        self.assertEqual(m.sample()['cpu_package_power_status'], 'baseline')
        self.assertIsNone(m.summary()['package']['mean_w'])

    def test_invalid_counter_and_changed_range(self):
        m = self.monitor();m.sample();self.now = 1;self.energy(-1)
        self.assertEqual(m.sample()['cpu_package_power_status'], 'invalid_value')
        self.energy(10000000);self.now = 2;m.sample()
        (self.root/'intel-rapl:0/max_energy_range_uj').write_text('200000000')
        self.now = 3
        self.assertEqual(m.sample()['cpu_package_power_status'], 'counter_reset')

    def test_final_row_does_not_read_idle_energy(self):
        m = self.monitor();m.sample();self.now = 1;self.energy(30000000);m.sample()
        with patch.object(m, 'reader', side_effect=AssertionError('must not read')):
            row = m.sample(final=True)
        self.assertEqual(row['cpu_package_power_status'], 'process_exited')
        self.assertEqual(m.summary()['package']['samples'], 1)

    def test_estimate_and_legacy_result(self):
        s = {'power': {'package': {'mean_w': 2, 'measurement': {'mean_w': 20}}}}
        attach_token_energy(s, [{'avg_ts': 10}])
        self.assertEqual(s['power']['package']['joules_per_token'], 2)
        for rows in ([], [{'avg_ts': 0}], [{'avg_ts': 'nan'}]):
            attach_token_energy(s, rows)
            self.assertIsNone(s['power']['package']['joules_per_token'])
        old = {};attach_token_energy(old, [{'avg_ts': 10}]);self.assertEqual(old,{})
        legacy = {'power': {'package': {'mean_w': 20}}}
        attach_token_energy(legacy, [{'avg_ts': 10}])
        self.assertIsNone(legacy['power']['package']['joules_per_token'])

    def test_midpoint_removes_end_timestamp_bias(self):
        durations = iter([.07, .01])
        def reader(paths):
            self.now += next(durations)
            return read_energies(paths)
        m = self.monitor(reader); m.sample()
        self.now = 1; self.energy(37160000)
        row = m.sample()
        self.assertAlmostEqual(row['cpu_package_energy_start_s'], .035)
        self.assertAlmostEqual(row['cpu_package_energy_end_s'], 1.005)
        self.assertAlmostEqual(row['cpu_package_power_w'], 28)

    def test_post_warmup_excludes_crossing_interval_and_missing_marker(self):
        m = self.monitor(); m.sample()
        self.now = 1; self.energy(11000000); m.sample()
        self.now = 2; self.energy(31000000); m.sample()
        self.now = 3; self.energy(61000000); m.sample()
        s = m.summary(measurement_start_s=1.5)
        entry = s['package']['measurement']
        self.assertEqual(entry['samples'], 1)
        self.assertEqual(entry['sampled_energy_j'], 30)
        self.assertEqual(entry['mean_w'], 30)
        attach_token_energy({'power': s}, [{'avg_ts': 10}])
        self.assertEqual(s['package']['joules_per_token'], 3)
        self.assertIsNone(m.summary()['package']['measurement']['mean_w'])
        self.assertEqual(m.summary(3)['package']['measurement']['status'], 'no_complete_interval')

    def test_batch_reads_three_domains_with_one_subprocess(self):
        paths = [Path('/sys/class/powercap') / p / 'energy_uj' for p in
                 ('intel-rapl:0', 'intel-rapl:0:0', 'intel-rapl:0:1')]
        with patch.object(Path, 'read_text', side_effect=PermissionError()):
            with patch('power_monitor.subprocess.run', return_value=subprocess.CompletedProcess([],0,'123\n45\n0\n','')) as run:
                values = read_energies(paths)
                self.assertEqual([values[p] for p in paths], [(123,'ok'),(45,'ok'),(0,'ok')])
                run.assert_called_once_with(['sudo','-n','/bin/cat',*map(str,paths)], capture_output=True,text=True,timeout=.5)

    def test_partial_batch_cannot_shift_domain_values(self):
        paths = [Path('/sys/class/powercap') / p / 'energy_uj' for p in ('intel-rapl:0', 'intel-rapl:0:0')]
        with patch.object(Path, 'read_text', side_effect=PermissionError()):
            for result in (subprocess.CompletedProcess([],0,'123\n',''), subprocess.CompletedProcess([],1,'123\n','error')):
                with patch('power_monitor.subprocess.run', return_value=result):
                    self.assertTrue(all(v[0] is None for v in read_energies(paths).values()))
            with patch('power_monitor.subprocess.run', side_effect=subprocess.TimeoutExpired('sudo', .5)) as run:
                self.assertEqual(list(read_energies(paths).values()), [(None,'read_error')]*2)
                self.assertEqual(run.call_count, 1)

    def test_no_privileged_read_for_custom_path(self):
        with patch.object(Path, 'read_text', side_effect=PermissionError()), patch('power_monitor.subprocess.run') as run:
            self.assertEqual(read_energy(Path('/tmp/secret/energy_uj')), (None,'permission_denied'))
            run.assert_not_called()

    def test_existing_sudo_access_and_denial(self):
        p = Path('/sys/class/powercap/intel-rapl:0/energy_uj')
        with patch.object(Path, 'read_text', side_effect=PermissionError()):
            with patch('power_monitor.subprocess.run', return_value=subprocess.CompletedProcess([],0,'123','')) as run:
                self.assertEqual(read_energy(p),(123,'ok'))
                self.assertEqual(run.call_args.args[0],['sudo','-n','/bin/cat',str(p)])
            with patch('power_monitor.subprocess.run', return_value=subprocess.CompletedProcess([],1,'','denied')):
                self.assertEqual(read_energy(p),(None,'permission_denied'))

    def test_unsupported_and_no_sensors(self):
        with patch('power_monitor.sys.platform','win32'):
            m = PowerMonitor(self.root)
        self.assertEqual(m.sample()['cpu_package_power_status'],'unsupported')
        with tempfile.TemporaryDirectory() as d, patch('power_monitor.sys.platform','linux'):
            m = PowerMonitor(Path(d))
            self.assertIsNone(m.summary()['package']['mean_w'])


if __name__ == '__main__':
    unittest.main()

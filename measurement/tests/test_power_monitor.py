import csv
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from power_monitor import PowerMonitor, attach_token_energy, read_energy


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

    def monitor(self, reader=read_energy):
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
        def reader(p):return (None, 'permission_denied') if fail[0] else read_energy(p)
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
        s = {'power': {'package': {'mean_w': 20}}}
        attach_token_energy(s, [{'avg_ts': 10}])
        self.assertEqual(s['power']['package']['joules_per_token'], 2)
        for rows in ([], [{'avg_ts': 0}], [{'avg_ts': 'nan'}]):
            attach_token_energy(s, rows)
            self.assertIsNone(s['power']['package']['joules_per_token'])
        old = {};attach_token_energy(old, [{'avg_ts': 10}]);self.assertEqual(old,{})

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

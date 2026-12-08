import sys
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from thread_macos import detect_macos, read_sysctl
from thread_hardware import detect_hardware


class MacHardwareTests(unittest.TestCase):
    def apple(self, reverse=False):
        values = {'machdep.cpu.brand_string':'Apple Fixture','hw.physicalcpu':'10',
                  'hw.logicalcpu':'10','hw.nperflevels':'2'}
        for i, name, count in [(0,'Performance',4),(1,'Efficiency',6)]:
            if reverse:
                name, count = ('Efficiency',6) if i == 0 else ('Performance',4)
            values[f'hw.perflevel{i}.name'] = name
            values[f'hw.perflevel{i}.physicalcpu'] = str(count)
            values[f'hw.perflevel{i}.logicalcpu'] = str(count)
        return values

    def test_apple_counts_use_names_not_level_order(self):
        for reverse in (False,True):
            with patch('thread_macos.read_sysctl',side_effect=self.apple(reverse).__getitem__):
                result = detect_macos()
                self.assertTrue(result['supported'])
                self.assertEqual((result['p'],result['e'],result['h']),(4,6,0))
                self.assertEqual(detect_hardware(system='Darwin'),result)

    def test_intel_mac(self):
        values={'machdep.cpu.brand_string':'Intel Fixture','machdep.cpu.vendor':'GenuineIntel',
                'hw.physicalcpu':'4','hw.logicalcpu':'8'}
        with patch('thread_macos.read_sysctl',side_effect=values.__getitem__):
            result=detect_macos()
            self.assertEqual((result['p'],result['e'],result['h']),(4,0,4))

    def test_unknown_and_inconsistent_levels(self):
        for key,value in [('hw.perflevel0.name','Unknown'),('hw.physicalcpu','12'),
                          ('hw.nperflevels','99'),('hw.logicalcpu','0')]:
            values=self.apple(); values[key]=value
            with patch('thread_macos.read_sysctl',side_effect=values.__getitem__):
                self.assertFalse(detect_macos()['supported'])

    def test_missing_or_timeout_is_manual_fallback(self):
        for error in (OSError('missing'),subprocess.TimeoutExpired('sysctl',3),
                      subprocess.CalledProcessError(1,'sysctl')):
            with patch('thread_macos.read_sysctl',side_effect=error):
                self.assertFalse(detect_macos()['supported'])

    def test_sysctl_is_fixed_read_only_command(self):
        with patch('thread_macos.subprocess.run',return_value=subprocess.CompletedProcess([],0,'4\n')) as run:
            self.assertEqual(read_sysctl('hw.physicalcpu'),'4')
            self.assertEqual(run.call_args.args[0],['/usr/sbin/sysctl','-n','hw.physicalcpu'])
            self.assertTrue(run.call_args.kwargs['check'])


if __name__=='__main__':
    unittest.main()

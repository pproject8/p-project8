import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from thread_desktop import Session, DesktopApp


class SessionTests(unittest.TestCase):
    def test_no_read_before_choice_or_in_manual(self):
        detector = Mock()
        session = Session(detector)
        detector.assert_not_called()
        with self.assertRaises(ValueError):
            session.calculate('4', '8', '4', '90')
        session.choose('manual')
        self.assertEqual(session.calculate('4', '8', '4', '90')['threads'], 10)
        detector.assert_not_called()

    def test_auto_reads_once_and_ignores_edit_values(self):
        detector = Mock(return_value={'supported': True, 'p': 4, 'e': 8, 'h': 4})
        session = Session(detector)
        session.choose('auto')
        self.assertEqual(session.calculate('0', '0', '0', '90')['threads'], 10)
        detector.assert_called_once()
        session.reset()
        self.assertIsNone(session.hardware)
        session.choose('manual')
        session.calculate('4', '8', '4', '90')
        detector.assert_called_once()

    def test_failure_and_invalid_input(self):
        session = Session(Mock(return_value={'supported': False, 'reason': '미지원'}))
        session.choose('auto')
        with self.assertRaises(ValueError):
            session.calculate('', '', '', '90')
        session.choose('manual')
        for values in [('4.5','8','4','90'),('4','8','5','90'),('4','8','4','nan'),('4','8','4','bad')]:
            with self.assertRaises(ValueError):
                session.calculate(*values)
        with self.assertRaises(ValueError):
            session.choose('invalid')


@unittest.skipUnless(sys.platform == 'win32', 'Windows UI test')
class DesktopTests(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.detector = Mock(return_value={'supported': True, 'model':'Fixture', 'p':4, 'e':8, 'h':4})
        self.app = DesktopApp(self.root, Session(self.detector))

    def test_initial_manual_and_reset(self):
        self.detector.assert_not_called()
        self.app.manual_button.invoke()
        for k,v in [('p','4'),('e','8'),('h','4')]:
            self.app.fields[k].set(v)
        self.app.calculate_button.invoke()
        self.assertEqual(self.app.answer.get(), '10스레드')
        self.assertIn('직접 입력', self.app.detail.get())
        self.app.fields['h'].set('5')
        self.app.calculate_button.invoke()
        self.assertEqual(self.app.answer.get(), '')
        self.app.show_notice()
        self.detector.assert_not_called()

    def test_auto_and_failed_fallback(self):
        self.app.auto_button.invoke()
        self.assertEqual(self.app.answer.get(), '10스레드')
        self.detector.assert_called_once()
        self.app.show_notice()
        self.detector.return_value = {'supported':False, 'reason':'미지원'}
        self.app.auto_button.invoke()
        self.assertEqual(self.app.session.mode, 'auto')
        self.app.show_calculator('manual')
        self.assertTrue(all(v.get() == '' for v in self.app.fields.values()))


if __name__ == '__main__':
    unittest.main()

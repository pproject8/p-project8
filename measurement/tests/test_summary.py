import contextlib
import csv
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
import summary

class SummaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.results=self.root/'results';self.results.mkdir()
        self.settings=self.root/'settings.yaml';self.settings.write_text('work_dir: '+self.root.as_posix())
    def result(self,name='20261102-000000-test',meta=None):
        p=self.results/name;p.mkdir()
        data={'finished':'2026-11-02','ok':1,'failed':0,'model_file':'model.gguf'} if meta is None else meta
        (p/'meta.json').write_text(json.dumps(data))
        (p/'results.csv').write_text('order,test,threads,repeat,avg_ts,stddev_ts\n1,pp512,12,10,80,1\n')
        return p
    def run_summary(self,*args):
        output=io.StringIO();errors=io.StringIO()
        with contextlib.redirect_stdout(output),contextlib.redirect_stderr(errors):
            rc=summary.main(['--settings',str(self.settings),*args])
        return rc,output.getvalue(),errors.getvalue()
    def test_latest_and_explicit_id_use_personal_settings(self):
        older=self.result();newer=self.result('20261102-000001-new')
        rc,out,err=self.run_summary();self.assertEqual(rc,0);self.assertIn(newer.name,out);self.assertNotIn(older.name,out)
        rc,out,err=self.run_summary(older.name);self.assertEqual(rc,0);self.assertIn(older.name,out)
    def test_old_results_show_missing_not_fake_zero(self):
        self.result();rc,out,err=self.run_summary()
        self.assertEqual(rc,0);self.assertIn('미기록',out);self.assertIn('80.00 ± 1.00',out)
        self.assertNotIn('0 bytes',out)
    def test_power_summary_and_legacy_missing(self):
        self.result(meta={'finished':'yes','cpu_monitor':{'conditions':[
            {'order':1,'power':{'package':{'mean_w':20,'max_w':25,'joules_per_token':0.25}}}]}})
        rc,out,err=self.run_summary()
        self.assertEqual(rc,0,err)
        self.assertIn('20.00 W / 25.00 W',out)
        self.assertIn('0.2500 J/tok',out)
        self.result('20261102-000001-old')
        rc,out,err=self.run_summary()
        self.assertIn('패키지 전력 평균 / 최고: 미기록 / 미기록',out)

    def test_temperature_uses_condition_metadata(self):
        result = self.result(meta={
            'finished': 'yes', 'ok': 1, 'failed': 0,
            'cpu_monitor': {'conditions': [
                {'order': 2, 'temperature': {'first_c': 90, 'mean_c': 90, 'max_c': 90}},
                {'order': 1, 'temperature': {'samples': 2, 'first_c': 40, 'mean_c': 50, 'max_c': 60}},
            ]},
        })
        (result / "monitor.csv").write_text(
            "order,cpu_temp_c,cpu_temp_status\n"
            "1,99,read_error\n1,,ok\n1,nan,ok\n1,no,ok\n"
            "1,40,partial\n2,100,ok\n1,60,ok\n"
        )
        rc, out, _ = self.run_summary()
        self.assertEqual(rc, 0)
        self.assertIn("40.00 °C / 50.00 °C / 60.00 °C", out)

    def test_temperature_is_missing_for_legacy_and_failed_samples(self):
        result = self.result()
        for contents in ("order,pid\n1,99\n",
                         "order,cpu_temp_c,cpu_temp_status\n1,90,sensor_not_found\n"):
            with self.subTest(contents=contents):
                (result / "monitor.csv").write_text(contents)
                rc, out, _ = self.run_summary()
                self.assertEqual(rc, 0)
                self.assertIn("CPU 온도 시작 / 평균 / 최고: 미기록 / 미기록 / 미기록\n", out)

    def test_monitor_errors_do_not_hide_tps_or_other_sections(self):
        self.result()
        original = Path.open
        for error in (PermissionError(), UnicodeDecodeError('utf8', b'\xff', 0, 1, 'bad'),
                      csv.Error('bad CSV'), ValueError('bad stream')):
            def open_file(path, *args, **kwargs):
                if path.name == 'monitor.csv':
                    raise error
                return original(path, *args, **kwargs)

            with self.subTest(error=type(error).__name__), patch.object(Path, 'open', open_file):
                rc, out, err = self.run_summary()
                self.assertEqual(rc, 0, err)
                self.assertIn('80.00 ± 1.00', out)
                self.assertIn('RSS 평균', out)
                self.assertIn('TTFT', out)
                self.assertIn('미기록 / 미기록 / 미기록', out)

    def test_empty_temperature_metadata_has_no_fake_values(self):
        self.result(meta={'finished': 'yes', 'cpu_monitor': {'conditions': [
            {'order': 1, 'temperature': {'samples': 0, 'status_counts': {'read_error': 2},
                                        'first_c': None, 'mean_c': None, 'max_c': None}},
        ]}})
        rc, out, err = self.run_summary()
        self.assertEqual(rc, 0, err)
        self.assertIn('미기록 / 미기록 / 미기록', out)

    def test_zero_and_unconfirmed_io_remain_distinct(self):
        c={'order':1,'test':'pp512','io_and_faults':{'io_read_bytes':{'last_observed_total':0,'final_observed':False,'last_observed_elapsed_s':3},'major_faults':{'last_observed_total':0,'final_observed':True}}}
        self.result(meta={'finished':'yes','ok':1,'failed':0,'cpu_monitor':{'conditions':[c]}})
        rc,out,err=self.run_summary();self.assertEqual(rc,0)
        self.assertIn('0 bytes (마지막 관측값',out);self.assertIn('major 페이지 폴트: 0회',out)
    def test_incomplete_latest_does_not_silently_show_old_result(self):
        self.result();self.result('20261102-000002-running',{'finished':None})
        rc,out,err=self.run_summary();self.assertEqual(rc,1);self.assertIn('미완료',err);self.assertNotIn('TPS',out)
    def test_failure_without_tps_is_visible(self):
        self.result(meta={'finished':'yes','ok':0,'failed':1,'cpu_monitor':{'conditions':[{'order':2,'test':'tg128'}]}})
        rc,out,err=self.run_summary();self.assertEqual(rc,0);self.assertIn('실패 1',out);self.assertIn('결과 없음',out)
    def test_empty_or_bad_id_returns_readable_error(self):
        rc,out,err=self.run_summary();self.assertEqual(rc,1);self.assertIn('결과가 없습니다',err)
        rc,out,err=self.run_summary('../elsewhere');self.assertEqual(rc,1);self.assertIn('요청 ID',err)

if __name__=='__main__':unittest.main()

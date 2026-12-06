"""Settings reads and exports must not expose credentials, answers or verdicts."""
import csv,io,json,sys,tempfile,unittest,uuid
from datetime import datetime,timedelta,timezone
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent.parent/'engines/kbf'))
from service import App
from diagnostics import TaskLog
class SettingsTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
  self.app=App(self.root/'data',self.root/'refs',self.root/'home',codec=lambda *_:self.fail('Keychain touched'))
  self.tid=str(uuid.uuid4());self.rid=str(uuid.uuid4())
  created=datetime.now(timezone.utc).isoformat()
  self.task={'id':self.tid,'created':created,'status':'complete','kind':'audit','reference':None,'report':self.rid,'execution_profile':'codex-account-low-v1','connection':{'declared_model':'=formula','api_key':'must-not-export'},'confirmed_settings':{'api_key':'must-not-export'},'usage':{'price_source':'openrouter','requests':2,'reported_tokens':40,'estimated_cost':0.004,'price_model':'fixture/model'},'timing':{'elapsed_ms':1500,'network_ms':1000}}
  self.report={'id':self.rid,'created':created,'status':'complete','reference':None,'model':'fixture/ref','entry':'api','environment':{},'valid':1,'total':1,'version':'fixture','match':'No match','values':['private-answer'],'api_key':'must-not-export'}
  self.app.store.put('task',self.task);self.app.store.put('report',self.report)
 def tearDown(self):
  self.app.close();self.app.store.db.close();self.tmp.cleanup()
 def call(self,action,data=None):return self.app.dispatch(action,data or {})
 def test_history_deduplicates_linked_report_and_excludes_sensitive_fields(self):
  out=self.call('history_export');self.assertEqual(out['count'],1)
  row=out['records'][0];self.assertEqual(row['method'],'codex-account');self.assertEqual(row['estimated_cost_usd'],0.004)
  encoded=json.dumps(out);self.assertNotIn('must-not-export',encoded);self.assertNotIn('private-answer',encoded);self.assertNotIn('No match',encoded)
 def test_csv_quotes_formula_and_remains_valid_spreadsheet_data(self):
  out=self.call('history_export',{'format':'csv'})
  rows=list(csv.DictReader(io.StringIO(out['content'].lstrip('\ufeff'))))
  self.assertEqual(rows[0]['request_model'],"'=formula");self.assertEqual(len(rows),1)
 def test_history_range_failed_filter_and_empty_csv(self):
  self.task.update(status='upstream_error',created=(datetime.now(timezone.utc)-timedelta(days=45)).isoformat());self.app.store.put('task',self.task)
  self.assertEqual(self.call('history_export',{'range':'30'})['count'],0)
  self.assertEqual(self.call('history_export',{'include_failed':False})['count'],0)
  self.assertEqual(self.call('history_export',{'format':'csv','include_failed':False})['count'],0)
  with self.assertRaises(ValueError):self.call('history_export',{'range':'-1'})
 def test_manual_reports_and_tasks_without_reports_are_included(self):
  self.task.update(report=None,status='authentication_failed');self.app.store.put('task',self.task)
  self.report.update(entry='manual');self.app.store.put('report',self.report)
  rows=self.call('history_export')['records'];self.assertEqual(len(rows),2);self.assertIn('manual',[r['method'] for r in rows])
 def test_logs_only_list_existing_files_and_strip_non_allowed_fields(self):
  self.assertEqual(self.call('settings_logs'),[])
  log=TaskLog(self.app.store.root,self.tid);log.emit('http_end',status=200,elapsed_ms=1000)
  with log.path.open('a') as f:f.write(json.dumps({'event':'answer_validation','reason':'duplicate_numbers','api_key':'must-not-export','body':'private-answer'})+'\n{partial')
  rows=self.call('settings_logs');self.assertEqual(len(rows),1);self.assertEqual(rows[0]['requests'],2)
  detail=self.call('settings_log',{'id':self.tid});self.assertEqual(len(detail['events']),2)
  out=self.call('logs_export');encoded=json.dumps(out);self.assertNotIn('must-not-export',encoded);self.assertNotIn('private-answer',encoded)
 def test_log_reads_do_not_follow_symlinks_or_path_traversal(self):
  log=TaskLog(self.app.store.root,self.tid);outside=self.root/'secret';outside.write_text('private')
  log.path.symlink_to(outside)
  self.assertEqual(self.call('settings_logs'),[])
  with self.assertRaises(ValueError):self.call('settings_log',{'id':self.tid})
  with self.assertRaises(ValueError):self.call('settings_log',{'id':'../../secret'})
 def test_log_export_is_bounded_and_marks_truncation(self):
  log=TaskLog(self.app.store.root,self.tid)
  log.path.write_text((json.dumps({'event':'phase','phase':'audit'})+'\n')*10002)
  data=self.call('logs_export');self.assertEqual(len(data['logs'][0]['events']),10000);self.assertTrue(data['truncated'])
 def test_no_logs_export_is_explicitly_empty(self):
  out=self.call('logs_export');self.assertEqual(out['logs'],[]);self.assertFalse(out['truncated'])
if __name__=='__main__':unittest.main()

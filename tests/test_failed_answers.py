"""Failure evidence is preserved, bounded and sanitized, including native requests."""
import json,sys,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'engines/kbf'))
from diagnostics import TaskLog,MAX_FAILED_ANSWER_CHARS
from settings_data import read_log,logs_export
from service import App

class FailedAnswerTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
  self.id='00000000-0000-4000-8000-000000000001'
  self.log=TaskLog(self.root,self.id,secrets=['known-private-key'])
 def tearDown(self):self.tmp.cleanup()
 def events(self):return [json.loads(x) for x in self.log.path.read_text().splitlines()]
 def test_failed_text_roundtrips_newlines_unicode_and_long_content(self):
  answer='(1) 10\n(1) 20\n原始内容 <script>alert(1)</script>\n'+'后续内容'*500
  App.failed_answer({'reference':'fixture'},SimpleNamespace(diagnostics=self.log,stage='audit',current_request=7),22,[(397,{'domain':'forest'})],2,answer,'duplicate_numbers')
  app=SimpleNamespace(store=SimpleNamespace(root=self.root,get=lambda *_:{}))
  event=read_log(app,self.id)['events'][0]
  self.assertEqual(event['raw_answer'],answer);self.assertEqual(event['probe_indices'],'398')
  self.assertEqual((event['batch'],event['attempt'],event['request']),(22,2,7))
  self.assertEqual(logs_export(app,{'id':self.id})['logs'][0]['events'][0],event)
  self.assertEqual(self.log.path.stat().st_mode & 0o777,0o600)
 def test_removes_known_credentials_bearer_and_hidden_thinking(self):
  self.log.emit('failed_answer',raw_answer='known-private-key\nBearer xyz.secret-token\napi_key="other-key"\n<think>hidden reasoning</think>\n(1) 42\n<analysis>unclosed secret')
  event=self.events()[0];text=event['raw_answer']
  for secret in ('known-private-key','xyz.secret-token','other-key','hidden reasoning','unclosed secret'):self.assertNotIn(secret,text)
  self.assertIn('(1) 42',text);self.assertTrue(event['answer_redacted'])
 def test_limits_long_failed_answers_and_marks_truncation(self):
  self.log.emit('failed_answer',raw_answer='x'*(MAX_FAILED_ANSWER_CHARS+10))
  e=self.events()[0];self.assertEqual(len(e['raw_answer']),MAX_FAILED_ANSWER_CHARS)
  self.assertTrue(e['answer_truncated']);self.assertEqual(e['answer_chars'],MAX_FAILED_ANSWER_CHARS+10)
 def test_ordinary_events_cannot_persist_answers_or_headers(self):
  self.log.emit('http_end',status=200,raw_answer='private-success',body='private-body',headers='private-header')
  self.assertNotIn('private',self.log.path.read_text())
 def test_unwritable_log_does_not_break_detection(self):
  with patch.object(Path,'open',side_effect=OSError('fixture')):self.log.emit('failed_answer',raw_answer='(1) 2')
  self.assertFalse(self.log.available)
 def test_native_numbering_failure_is_captured(self):
  from codex_jobs import run_account
  probes=[{'domain':'chemistry_bp','name':'fixture','cloze_consensus':10}]
  app=SimpleNamespace(store=SimpleNamespace(reference=lambda _:dict(probes=probes)),resume_state=lambda *_:([None],set()),checkpoint=lambda *_:None,
   local_connections=SimpleNamespace(resolve=lambda _:{'_codex_home':'/unused'}),codex_mock_upstream=None,failed_answer=App.failed_answer,validation_event=App.validation_event)
  usage=SimpleNamespace(check_forecast=lambda:None,diagnostics=self.log,stage='audit',current_request=1,missing_usage_events=0,cancel=SimpleNamespace(is_set=lambda:False),public=lambda _:{})
  task={};data={'reference':'fixture','batch_size':10,'model':'fixture'}
  with patch('codex_jobs.execute_batch',return_value=('(1) 10\n(1) 20',{})):
   with self.assertRaisesRegex(ValueError,'numbering_conflict'):run_account(app,task,data,usage,lambda _:None)
  self.assertEqual(self.events()[0]['raw_answer'],'(1) 10\n(1) 20')
  self.assertEqual(self.events()[0]['reason'],'duplicate_numbers')
if __name__=='__main__':unittest.main()

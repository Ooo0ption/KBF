"""Target disagreement must not be treated as broken question numbering."""
import json,tempfile,time,unittest
from pathlib import Path
from unittest.mock import patch
from test_product import App,MockUpstream,environment,kbf,parse_answers
from service import batches

CONS=[58,98,98,98,60,2,18,16,32,10]
# Correct 1..10 numbering; different values, not a shifted response.
ANS=[98,98,98,99,61,3,19,17,33,11]
class FormatGuardTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();r=Path(self.tmp.name)
  self.app=App(r/'data',r/'bundled',r/'home')
  self.ref={'reference_model':'test/model','probes':[{'domain':'biology','name':f'probe-{i}','value':x} for i,x in enumerate(CONS)],'target_results':{'model':{'total':10,'hamming':0}}}
  self.rid=self.app.store.import_reference(self.ref)
  self.app.store.calibrate(self.rid,CONS,environment('api'),'fixture')
  self.text='\n'.join(f'({i+1}) {v}' for i,v in enumerate(ANS))
  self.server=MockUpstream(responder=lambda *_:self.text)
  self.data={'base_url':self.server.url,'model':'test/model','protocol':'openai-chat','api_key':'synthetic','reference':self.rid,'kind':'audit','request_limit':20,'token_limit':100000,'task_origin':'api'}
 def tearDown(self):self.server.close();self.app.close();self.app.store.db.close();self.tmp.cleanup()
 def run_task(self,**changes):
  data={**self.data,**changes};estimate=self.app.estimate(data)
  with patch.object(kbf,'discover_thinking_strategy',return_value='bare'):
   t=self.app.start({**data,'consent':True,'confirmation':estimate['confirmation']})
   deadline=time.monotonic()+5
   while self.app.worker_lock.locked() and time.monotonic()<deadline:time.sleep(.01)
  self.assertFalse(self.app.worker_lock.locked());return self.app.store.get('task',t['id'])
 def test_unambiguous_count_intro_is_ignored_but_other_numeric_content_is_not(self):
  for intro in ['以下是 10 道题的答案：','Here are the answers to the 10 questions:']:
   values,info=parse_answers(intro+'\n'+self.text,self.ref['probes']);self.assertFalse(info['blocked']);self.assertEqual(values,ANS)
  for extra in ['10\n20','补充答案是 50','Here are the answers to the 20 questions:','(1) 44','(11) 44']:
   _,info=parse_answers(self.text+'\n'+extra,self.ref['probes']);self.assertTrue(info['blocked'],extra)
 def test_three_shared_values_do_not_abort_or_retry_target_audit(self):
  values,info=parse_answers(self.text,self.ref['probes']);self.assertFalse(info['blocked'])
  valid,issue=kbf.validate_batch(values,batches(self.ref['probes'])[0],CONS)
  self.assertFalse(valid);self.assertEqual(issue,'shifted (own=2, shift=3/9)')
  task=self.run_task();self.assertEqual(task['status'],'complete');self.assertEqual(self.server.calls,1)
  self.assertEqual(task['alignment_hint_count'],1)
  self.assertEqual(self.app.store.get('partial',task['id'])['values'],ANS)
  report=self.app.public_report(self.app.store.get('report',task['report']))
  self.assertAlmostEqual(report['metrics']['error_rate'],.8)
  logs=self.app.dispatch('task_log_export',{'id':task['id']})
  self.assertTrue(any(e['event']=='answer_alignment_hint' for e in logs['events']))
 def test_preflight_keeps_numbered_target_answers(self):
  task=self.run_task(kind='check',preflight=True)
  self.assertEqual(task['status'],'complete');self.assertEqual(self.server.calls,1);self.assertEqual(task['sample_usage']['requests'],1)
 def test_reference_calibration_keeps_existing_alignment_guard(self):
  task=self.run_task(kind='calibrate',task_origin='maintenance',trusted=True,purpose='trusted-reference',source_note='fixture')
  self.assertEqual(task['status'],'numbering_conflict');self.assertEqual(self.server.calls,2);self.assertEqual(task['failure_detail']['reason'],'suspected_shift')

if __name__=='__main__':unittest.main()

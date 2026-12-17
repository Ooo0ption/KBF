"""A failed strategy request must not erase a fully metered preflight sample."""
import sys,tempfile,time,json,unittest
from pathlib import Path
from unittest.mock import patch
import requests
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'engines/kbf'))
from service import App
from core import kbf,environment
class Response:
 def __init__(self,status=200,missing=False):
  self.status_code=status;self.content=b'fixture';self.text='synthetic error'
  self.data={'error':{'type':'invalid_request'}} if status!=200 else {'content':[{'type':'text','text':'\n'.join(f'({i+1}) 10' for i in range(10))}],'stop_reason':'end_turn','usage':{} if missing else {'input_tokens':100,'output_tokens':20}}
 def json(self):return self.data
 def close(self):pass
class SampleCostScopeTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();root=Path(self.tmp.name)
  self.app=App(root/'data',root/'bundled',root/'home',codec=lambda b,**kw:b)
  self.app.prices.snapshot={'fetched_at':'2026-12-06T00:00:00+00:00','models':{'test/fixture':{'prompt':'0.000004','completion':'0.000020'}}}
  rid=self.app.store.import_reference({'reference_model':'test/fixture','probes':[{'domain':'physics','name':f'item-{i}','value':10} for i in range(12)]})
  self.app.store.calibrate(rid,[10]*12,environment('api',{'protocol':'anthropic-messages'}),'fixture')
  self.data=dict(reference=rid,base_url='https://fixture.invalid',model='test/fixture',api_key='synthetic',protocol='anthropic-messages',request_limit=20,token_limit=100000,task_origin='api')
  self.effects=[Response(400),Response(400),Response()];self.calls=0;owner=self
  class Session:
   def post(self,*a,**kw):
    owner.calls+=1;e=owner.effects.pop(0)
    if isinstance(e,Exception):raise e
    return e
   def close(self):pass
  self.patches=[patch('service.requests.Session',Session),patch.object(kbf.time,'sleep')]
  for p in self.patches:p.start()
 def tearDown(self):
  for p in reversed(self.patches):p.stop()
  self.app.close();self.app.store.db.close();self.tmp.cleanup()
 def prepare(self,**kwargs):
  d={**self.data,'kind':'check','preflight':True,**kwargs};e=self.app.estimate(d);t=self.app.start({**d,'confirmation':e['confirmation'],'consent':True})
  deadline=time.monotonic()+3
  while self.app.worker_lock.locked() and time.monotonic()<deadline:time.sleep(.005)
  self.assertFalse(self.app.worker_lock.locked());t=self.app.store.get('task',t['id']);self.assertEqual(t['status'],'complete',t);return t
 def quote(self,t):return self.app.estimate({**self.data,'kind':'audit','preparation_id':t['id']})
 def test_strategy_errors_leave_complete_sample_estimable(self):
  t=self.prepare();self.assertTrue(t['usage']['unknown_usage']);self.assertFalse(t['sample_usage']['unknown_usage'])
  # Two inputs at 100 each plus 12 questions at two output tokens each.
  e=self.quote(t);self.assertEqual(e['projected_audit_tokens'],224);self.assertAlmostEqual(e['projected_audit_cost'],.00128)
  self.assertIsNone(e['preparation_cost']);self.assertIsNone(t['usage']['estimated_cost']);self.assertEqual(self.calls,3)
 def test_missing_sample_usage_stays_unknown(self):
  self.effects[-1]=Response(missing=True);t=self.prepare();self.assertTrue(t['sample_usage']['unknown_usage']);self.assertIsNone(self.quote(t)['projected_audit_cost'])
 def test_timeout_inside_sample_cannot_be_ignored(self):
  self.effects=[Response(400),Response(400),requests.Timeout('fixture'),Response()]
  t=self.prepare();self.assertTrue(t['sample_usage']['unknown_usage']);self.assertEqual(t['sample_usage']['requests'],2);self.assertIsNone(self.quote(t)['projected_audit_cost'])
 def test_legacy_complete_single_sample_recovered_without_mutating_history(self):
  t=self.prepare();t['sample_usage'].pop('scope');t['sample_usage']['unknown_usage']=True;self.app.store.put('task',t)
  before=json.dumps(self.app.store.get('task',t['id']),sort_keys=True)
  self.assertAlmostEqual(self.quote(t)['projected_audit_cost'],.00128)
  self.assertEqual(json.dumps(self.app.store.get('task',t['id']),sort_keys=True),before)
 def test_new_scoped_unknown_sample_is_never_overridden(self):
  t=self.prepare();t['sample_usage']['unknown_usage']=True;self.app.store.put('task',t)
  self.assertIsNone(self.quote(t)['projected_audit_cost'])
 def test_inherited_unknown_usage_does_not_taint_repeated_sample(self):
  first=self.prepare();self.effects=[Response()]
  second=self.prepare(preparation_id=first['id']);self.assertTrue(second['usage']['unknown_usage']);self.assertFalse(second['sample_usage']['unknown_usage']);self.assertAlmostEqual(self.quote(second)['projected_audit_cost'],.00128)
if __name__=='__main__':unittest.main()

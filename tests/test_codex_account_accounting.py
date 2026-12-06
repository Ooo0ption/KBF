"""Exercise the real native executor with a relay callback on another thread."""
import json,sys,tempfile,threading,unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'engines/kbf'))
from service import Usage,TaskStop
from codex_account import execute_batch

class NativeAccountingTests(unittest.TestCase):
 def run_native(self,stage='preflight_sample',usage_data=None,exitcode=0,token_limit=100000,interrupt=False):
  usage=Usage({'request_limit':5,'token_limit':token_limit});usage.stage=stage;phases=[];threads=[];owner=self
  if usage_data is None:usage_data={'input_tokens':20,'output_tokens':10}
  class Relay:
   def __init__(self,**kw):
    self.base_url='http://127.0.0.1:1/fixture';self.events=[];self.admit=kw['admit'];owner.relay=self
   def close(self):pass
  class Process:
   returncode=exitcode
   def __init__(self,*a,**kw):
    def accept():
     threads.append(threading.get_ident())
     if owner.relay.admit(b'{"input":"fixture"}'):
      owner.relay.events.append({'method':'POST','status':200,'complete':True})
    worker=threading.Thread(target=accept);worker.start();worker.join()
   def communicate(self,**kw):
    if interrupt:raise RuntimeError('fixture_private_error')
    return '\n'.join([json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'(1) 10'}}),json.dumps({'type':'turn.completed','usage':usage_data})]),''
   def poll(self):return exitcode
  with tempfile.TemporaryDirectory() as tmp,patch('codex_account.installed_cli',return_value=('/usr/bin/true','codex-cli fixture')),patch('codex_account.CodexOAuthRelay',Relay),patch('codex_account.subprocess.Popen',Process):
   if token_limit==1:
    with self.assertRaises(TaskStop) as e:execute_batch(tmp,'fixture','(1) question','fixture',usage,phases.append)
    self.assertEqual(str(e.exception),'budget_exhausted')
   elif interrupt:
    with self.assertRaises(RuntimeError):execute_batch(tmp,'fixture','(1) question','fixture',usage,phases.append)
   elif exitcode:
    with self.assertRaisesRegex(ValueError,'upstream_error'):execute_batch(tmp,'fixture','(1) question','fixture',usage,phases.append)
   else:
    answer,evidence=execute_batch(tmp,'fixture','(1) question','fixture',usage,phases.append)
    self.assertEqual(answer,'(1) 10');self.assertEqual(evidence['model_requests'],1)
  self.assertTrue(all(t!=threading.get_ident() for t in threads))
  return usage,phases
 def test_preflight_settles_on_original_phase_across_threads(self):
  u,p=self.run_native();self.assertEqual(p,['preflight_sample'])
  self.assertEqual(u.public()['stages'],{'preflight_sample':{'requests':1,'reported_tokens':30}})
  self.assertEqual(u.estimated,30);self.assertEqual(u.reported,30);self.assertFalse(u.unknown)
 def test_audit_releases_native_reservation_after_settlement(self):
  u,p=self.run_native(stage='audit');self.assertEqual(u.estimated,30);self.assertEqual(u.stages['audit']['reported_tokens'],30)
 def test_missing_usage_keeps_reservation_and_marks_unknown(self):
  u,p=self.run_native(usage_data={});self.assertTrue(u.unknown);self.assertGreater(u.estimated,2000);self.assertEqual(u.reported,0)
 def test_failed_process_still_accounts_for_reported_usage(self):
  u,p=self.run_native(exitcode=1);self.assertEqual(u.reported,30);self.assertEqual(u.estimated,30)
 def test_budget_stop_has_no_admitted_request(self):
  u,p=self.run_native(token_limit=1);self.assertEqual(u.requests,0);self.assertEqual(u.estimated,0);self.assertEqual(p,[])
 def test_failure_before_usage_marks_cross_thread_reservation_unknown(self):
  u,p=self.run_native(interrupt=True);self.assertEqual(u.requests,1);self.assertTrue(u.unknown);self.assertGreater(u.estimated,2000)

if __name__=='__main__':unittest.main()

import json,sys,tempfile,time,unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parent.parent/'engines/kbf'))
from service import App,Usage,TaskStop
from core import environment

class CodexAccountTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.home=self.root/'home';self.config=self.home/'.codex/config.toml';self.config.parent.mkdir(parents=True);self.config.write_text('model="gpt-test"\n')
  self.auth=self.config.with_name('auth.json');self.login={'auth_mode':'chatgpt','tokens':{'access_token':'private-token','account_id':'account-one'}};self.auth.write_text(json.dumps(self.login))
  bundled=self.root/'bundled';bundled.mkdir();self.ref={'reference_model':'openai/gpt-test','probes':[{'domain':'chemistry_bp','name':f'Probe-{i}','cloze_consensus':30+i} for i in range(12)],'target_results':{'gpt-test':{'total':12,'hamming':0}}};(bundled/'fixture.json').write_text(json.dumps(self.ref))
  self.cli=patch('local_connections.installed_cli',return_value=('/synthetic/codex','codex-cli 0.172.0'));self.cli.start()
  self.app=App(self.root/'data',bundled,home=self.home,codec=lambda *_:self.fail('Keychain used'))
  row=self.app.local_connections.scan()[0];self.data={'local_id':row['id'],'configuration_id':row['configuration_id'],'reference':self.app.store.catalog()[0]['id'],'kind':'check','preflight':True,'request_limit':10,'token_limit':1000000}
 def tearDown(self):self.app.close();self.app.store.db.close();self.cli.stop();self.tmp.cleanup()
 def finish(self,data):
  e=self.app.dispatch('estimate',data);task=self.app.dispatch('start',{**data,'consent':True,'confirmation':e['confirmation']})
  until=time.monotonic()+5
  while self.app.worker_lock.locked() and time.monotonic()<until:time.sleep(.01)
  self.assertFalse(self.app.worker_lock.locked());return self.app.store.get('task',task['id'])
 def batch(self,home,model,text,system,usage,progress,**kw):
  import re
  usage.admit({'native':'synthetic','max_output_tokens':100});usage.record({'usage':{'input_tokens':20,'output_tokens':10}})
  values=[30+int(n) for n in re.findall(r'Probe-(\d+)',text)]
  return '\n'.join(f'({i+1}) {v}' for i,v in enumerate(values)),{'model_requests':1,'catalog_requests':0,'status':200}
 def test_full_preflight_audit_reports_native_conditions_and_preserves_auth(self):
  original=self.auth.read_bytes()
  with patch('codex_jobs.execute_batch',side_effect=self.batch):
   prep=self.finish(self.data);self.assertEqual(prep['status'],'complete',prep)
   audit={**self.data,'kind':'audit','preflight':False,'preparation_id':prep['id']}
   e=self.app.dispatch('estimate',audit);self.assertTrue(e['baseline_available']);self.assertEqual(e['projected_audit_tokens'],60)
   task=self.finish(audit);self.assertEqual(task['status'],'complete',task);self.assertEqual(task['usage']['requests'],3);self.assertEqual(task['usage']['billing'],'account-plan')
   report=self.app.store.public_report(self.app.store.get('report',task['report']));self.assertEqual(report['metrics']['error_rate'],0);self.assertEqual(report['environment'],environment('codex-account'));self.assertIn('not individually validated',report['limitation'])
  self.assertEqual(self.auth.read_bytes(),original);self.assertNotIn('private-token',json.dumps(self.app.dispatch('bootstrap',{})))
 def test_alignment_hint_does_not_change_native_numbered_answers(self):
  with patch('codex_jobs.execute_batch',side_effect=self.batch),patch.object(__import__('core').kbf,'validate_batch',return_value=(False,'shifted (synthetic)')):
   prep=self.finish(self.data);self.assertEqual(prep['status'],'complete')
   task=self.finish({**self.data,'kind':'audit','preflight':False,'preparation_id':prep['id']})
   self.assertEqual(task['status'],'complete');self.assertEqual(task['usage']['requests'],3)
   self.assertEqual(task['alignment_hint_count'],2)
   report=self.app.public_report(self.app.store.get('report',task['report']));self.assertEqual(report['metrics']['error_rate'],0)
 def test_native_disconnect_resume_keeps_completed_batch_and_usage(self):
  from core import kbf
  ref={**self.ref,'probes':[{'domain':'chemistry_bp','name':f'Probe-{i}','cloze_consensus':30+i} for i in range(205)],'target_results':{'gpt-test':{'total':205,'hamming':0}}}
  rid=self.app.store.import_reference(ref);data={**self.data,'reference':rid,'task_origin':'local','request_limit':50}
  with patch('codex_jobs.execute_batch',side_effect=self.batch):prep=self.finish(data)
  audit={**data,'kind':'audit','preflight':False,'preparation_id':prep['id']}
  calls=[]
  def fail(home,model,text,system,usage,progress,**kw):
   calls.append(kw['probe_count'])
   result=self.batch(home,model,text,system,usage,progress,**kw)
   if len(calls)>1:raise ValueError('upstream_error')
   return result
  with patch('codex_jobs.execute_batch',side_effect=fail),patch.object(kbf.time,'sleep'):
   first=self.finish(audit)
  self.assertEqual(first['status'],'upstream_error',first);self.assertEqual(first['done'],1)
  self.assertEqual(calls,[10,10,10,10]);self.assertEqual(first['usage']['requests'],5)
  with patch('codex_jobs.execute_batch',side_effect=self.batch) as execute:
   resumed=self.finish({**audit,'resume_from':first['id'],'preparation_id':''})
  # Three paid retry attempts leave room for 17 more samples, not 20.
  self.assertEqual(resumed['status'],'forecast_limit',resumed)
  self.assertEqual(resumed['usage']['requests'],22)
  self.assertEqual(resumed['usage']['audit_budget']['used_tokens'],630)
  self.assertEqual(resumed['usage']['audit_budget']['limit_tokens'],630)
  self.assertEqual([c.kwargs['probe_count'] for c in execute.call_args_list],[10]*18)
  self.assertEqual(resumed['done'],18)
  self.assertEqual(len(self.app.store.get('partial',resumed['id'])['completed']),180)
 def test_account_switch_invalidates_previous_confirmation(self):
  self.login['tokens']['account_id']='another';self.auth.write_text(json.dumps(self.login))
  with self.assertRaisesRegex(ValueError,'client_configuration_changed'):self.app.dispatch('estimate',self.data)
 def test_refresh_does_not_invalidate_same_account(self):
  self.login['tokens']['access_token']='rotated';self.auth.write_text(json.dumps(self.login));self.app.dispatch('estimate',self.data)
 def test_cli_missing_and_proxy_route_are_not_advertised_ready(self):
  with patch('local_connections.installed_cli',return_value=(None,None)):
   self.assertEqual(self.app.local_connections.scan()[0]['reason'],'codex_cli_required')
  self.config.write_text('model="gpt-test"\nopenai_base_url="http://127.0.0.1:15721"\n');self.assertEqual(self.app.local_connections.scan()[0]['reason'],'codex_route_unsupported')
 def test_budget_stop_produces_no_fabricated_result(self):
  def stop(*a,**kw):raise TaskStop('budget_exhausted')
  with patch('codex_jobs.execute_batch',side_effect=stop):
   task=self.finish(self.data);self.assertEqual(task['status'],'budget_exhausted');self.assertIsNone(task['report']);self.assertEqual(task['usage']['requests'],0)
 def test_cancel_and_auth_error_are_classified(self):
  for exc,status in [(TaskStop('cancelled'),'cancelled'),(ValueError('authentication_failed'),'authentication_failed')]:
   with patch('codex_jobs.execute_batch',side_effect=exc):
    task=self.finish(self.data);self.assertEqual(task['status'],status);self.assertIsNone(task['report'])
 def test_account_transport_cannot_be_injected_from_renderer(self):
  with patch.object(self.app,'estimate',return_value={}) as estimate:
   self.app.dispatch('estimate',{'transport':'codex-account','_codex_home':'/elsewhere'})
   self.assertNotIn('_codex_home',estimate.call_args.args[0]);self.assertNotIn('transport',estimate.call_args.args[0])

class CodexRuntimeTests(unittest.TestCase):
 def test_npm_launcher_finds_runtime_with_desktop_path(self):
  import os
  from codex_account import runtime_env,_version
  with tempfile.TemporaryDirectory() as tmp:
   cli=Path(tmp)/'codex';node=Path(tmp)/'node'
   cli.write_text('#!/usr/bin/env node\nfixture\n');cli.chmod(0o755)
   node.write_text('#!/bin/sh\necho "codex-cli 0.172.0"\n');node.chmod(0o755)
   with patch.dict(os.environ,{'PATH':'/usr/bin:/bin'}):
    env=runtime_env(str(cli))
    self.assertIn(tmp,env['PATH'].split(os.pathsep))
    self.assertEqual(_version(str(cli),cli.stat().st_mtime_ns,env['PATH']),'codex-cli 0.172.0')
    self.assertEqual(os.environ['PATH'],'/usr/bin:/bin')

if __name__=='__main__':unittest.main()

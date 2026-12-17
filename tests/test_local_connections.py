"""Local discovery and memory-only execution; never calls a live upstream."""
import json,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT/'engines/kbf'))
from connections import Recovery,Relay
from local_connections import LocalConnections
from service import App,LOCAL,MeteredRequests

class LocalDiscoveryTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
  self.key='synthetic-existing-private'
  self.recovery=Recovery(self.root,self.root,codec=lambda *a:(_ for _ in ()).throw(AssertionError('must not access keychain')))
  self.path=self.recovery.paths()['claude'];self.path.parent.mkdir()
  self.original={'env':{'ANTHROPIC_BASE_URL':'https://example.invalid/api/plan','ANTHROPIC_AUTH_TOKEN':self.key,'ANTHROPIC_MODEL':'ark-code-latest','ANTHROPIC_DEFAULT_HAIKU_MODEL':'ark-code-latest'},'permissions':{'allow':['Read']}}
  self.path.write_text(json.dumps(self.original));self.discovery=LocalConnections(self.recovery)
 def tearDown(self):self.tmp.cleanup()
 def test_kimi_default_only_and_current_file_precedence(self):
  path=self.root/'.kimi/config.toml';path.parent.mkdir()
  config='default_model="selected"\n[models.selected]\nprovider="moonshot"\nmodel="kimi-test"\n[models.backup]\nprovider="backup"\nmodel="unused"\n[providers.moonshot]\ntype="kimi"\nbase_url="https://api.example.invalid/v1"\napi_key="synthetic-kimi-key"\n'
  path.write_text(config)
  rows=[r for r in self.discovery.scan() if r['client']=='kimi']
  self.assertEqual(len(rows),1);row=rows[0];self.assertTrue(row['ready']);self.assertEqual(row['model'],'kimi-test')
  self.assertNotIn('synthetic-kimi-key',json.dumps(rows))
  resolved=self.discovery.resolve({'local_id':row['id'],'configuration_id':row['configuration_id'],'base_url':'https://evil.invalid'})
  self.assertEqual(resolved['base_url'],'https://api.example.invalid/v1/chat/completions')
  path.write_text(config.replace('kimi-test','kimi-changed'))
  with self.assertRaisesRegex(ValueError,'client_configuration_changed'):self.discovery.resolve({'local_id':row['id'],'configuration_id':row['configuration_id']})
  modern=self.root/'.kimi-code/config.toml';modern.parent.mkdir();modern.write_text(config.replace('kimi-test','modern'))
  rows=[r for r in self.discovery.scan() if r['client']=='kimi'];self.assertEqual(len(rows),1);self.assertEqual(rows[0]['model'],'modern')
 def test_kimi_modern_openai_alias_uses_chat_completions(self):
  p=self.root/'.kimi-code/config.toml';p.parent.mkdir()
  p.write_text('default_model="ark"\n[models.ark]\nprovider="ark"\nmodel="ark-code-latest"\n[providers.ark]\ntype="openai"\nbase_url="https://ark.cn-beijing.volces.com/api/plan/v3"\napi_key="synthetic-modern-key"\n')
  row=next(r for r in self.discovery.scan() if r['client']=='kimi')
  self.assertTrue(row['ready']);self.assertEqual(row['protocol'],'openai-chat')
  from connections import endpoint_url
  resolved=self.discovery.resolve({'local_id':row['id'],'configuration_id':row['configuration_id']})
  self.assertEqual(endpoint_url(resolved['base_url'],resolved['protocol']),'https://ark.cn-beijing.volces.com/api/plan/v3/chat/completions')
  self.assertEqual(resolved['api_key'],'synthetic-modern-key');self.assertNotIn('synthetic-modern-key',json.dumps(row))
 def test_kimi_missing_login_and_malformed_config_are_unconfirmed(self):
  p=self.root/'.kimi-code/config.toml';p.parent.mkdir();p.write_text('default_model="managed"\n')
  row=next(r for r in self.discovery.scan() if r['client']=='kimi');self.assertFalse(row['ready'])
  p.write_text('not valid [ toml')
  row=next(r for r in self.discovery.scan() if r['client']=='kimi');self.assertFalse(row['ready']);self.assertEqual(row['reason'],'invalid_configuration')
 def test_manual_connection_memory_only_and_revalidation(self):
  files={str(p):p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
  row=self.discovery.add_manual({'name':'Manual','client':'kimi','base_url':'https://api.example.invalid/v1','model':'fixture','protocol':'openai-chat','api_key':'synthetic-manual-secret'})
  self.assertNotIn('synthetic-manual-secret',json.dumps(self.discovery.scan()))
  resolved=self.discovery.resolve({'local_id':row['id'],'configuration_id':row['configuration_id'],'base_url':'https://evil.invalid','api_key':'bad'})
  self.assertEqual(resolved['api_key'],'synthetic-manual-secret');self.assertEqual(resolved['base_url'],'https://api.example.invalid/v1')
  self.assertEqual(files,{str(p):p.read_bytes() for p in self.root.rglob('*') if p.is_file()})
  self.assertFalse(any(r['scope']=='manual' for r in LocalConnections(self.recovery).scan()))
  with self.assertRaisesRegex(ValueError,'client_configuration_changed'):self.discovery.resolve({'local_id':row['id'],'configuration_id':'stale'})
 def test_scan_is_read_only_and_returns_no_credentials(self):
  before=self.path.read_bytes();rows=self.discovery.scan()
  self.assertEqual(len(rows),1);self.assertTrue(rows[0]['ready'])
  self.assertEqual(rows[0]['auth_scheme'],'bearer');self.assertNotIn(self.key,json.dumps(rows))
  self.assertEqual(self.path.read_bytes(),before)
  resolved=self.discovery.resolve({'local_id':rows[0]['id'],'configuration_id':rows[0]['configuration_id'],'api_key':'malicious-override','base_url':'https://other.invalid'})
  self.assertEqual(resolved['api_key'],self.key)
  self.assertEqual(rows[0]['base_url'],'https://example.invalid/api/plan')
  self.assertEqual(resolved['base_url'],'https://example.invalid/api/plan/v1/messages')
 def test_manual_claude_is_a_literal_api_base_not_an_sdk_root(self):
  from connections import endpoint_url
  for base in ('https://example.invalid/api/plan', 'https://example.invalid/api/plan/v3'):
   row=self.discovery.add_manual({'name':'Manual','client':'claude','base_url':base,'model':'fixture',
       'protocol':'anthropic-messages','api_key':'synthetic'})
   resolved=self.discovery.resolve({'local_id':row['id'],'configuration_id':row['configuration_id']})
   self.assertEqual(endpoint_url(resolved['base_url'],resolved['protocol']),base+'/messages')
 def test_claude_single_allowed_model_is_used_without_modifying_config(self):
  self.original['env'].pop('ANTHROPIC_MODEL')
  self.original['availableModels']=['claude-opus-5-5']
  self.path.write_text(json.dumps(self.original));before=self.path.read_bytes()
  row=self.discovery.scan()[0]
  self.assertTrue(row['ready']);self.assertEqual(row['model'],'claude-opus-5-5')
  self.assertEqual(row['model_source'],'single_available_model')
  conn=self.discovery.resolve({'local_id':row['id'],'configuration_id':row['configuration_id']})
  self.assertEqual(conn['model'],'claude-opus-5-5');self.assertEqual(conn['api_key'],self.key)
  self.assertEqual(self.path.read_bytes(),before);self.assertNotIn(self.key,json.dumps(row))
 def test_claude_explicit_model_wins_over_single_allowed_model(self):
  self.original['availableModels']=['claude-opus-5-5'];self.path.write_text(json.dumps(self.original))
  row=self.discovery.scan()[0];self.assertEqual(row['model'],'ark-code-latest')
  self.assertFalse(row['model_source'])
 def test_claude_multiple_or_invalid_allowed_models_are_not_guessed(self):
  self.original['env'].pop('ANTHROPIC_MODEL')
  for allowed in [[],['opus','sonnet'],[''],[{}],'opus']:
   self.original['availableModels']=allowed;self.path.write_text(json.dumps(self.original))
   row=self.discovery.scan()[0];self.assertFalse(row['ready']);self.assertEqual(row['model'],'')
 def test_changed_key_or_path_invalidates_confirmation(self):
  row=self.discovery.scan()[0];self.original['env']['ANTHROPIC_AUTH_TOKEN']='changed';self.path.write_text(json.dumps(self.original))
  with self.assertRaisesRegex(ValueError,'client_configuration_changed'):self.discovery.resolve({'local_id':row['id'],'configuration_id':row['configuration_id']})
 def test_codex_oauth_is_not_misrepresented_as_api_key(self):
  p=self.recovery.paths()['codex'];p.parent.mkdir();p.write_text('model="gpt-test"\n')
  p.with_name('auth.json').write_text(json.dumps({'auth_mode':'chatgpt','tokens':{'access_token':'synthetic-oauth-secret'}}))
  with patch('local_connections.installed_cli',return_value=('/synthetic/codex','codex-cli 0.172.0')):
   row=next(r for r in self.discovery.scan() if r['client']=='codex')
  self.assertTrue(row['ready']);self.assertEqual(row['transport'],'codex-account');self.assertEqual(row['auth_kind'],'account')
  self.assertNotIn('synthetic-oauth-secret',json.dumps(row))
 def test_explicit_directory_is_not_recursively_scanned(self):
  p=self.root/'project/.claude/settings.json';p.parent.mkdir(parents=True);p.write_text(json.dumps(self.original))
  self.discovery.add_directory(p.parent.parent);rows=self.discovery.scan()
  self.assertEqual(len(rows),2);self.assertEqual(sum(r['scope']=='selected' for r in rows),1)
 def test_local_proxy_placeholder_does_not_become_upstream_key(self):
  self.original['env']['ANTHROPIC_BASE_URL']='http://127.0.0.1:15721';self.path.write_text(json.dumps(self.original))
  row=self.discovery.scan()[0];self.assertFalse(row['ready']);self.assertEqual(row['reason'],'local_proxy_pending')
 def test_route_only_recovery_survives_restart_without_crypto(self):
  conn=self.recovery.prepare('claude');self.assertTrue(conn['preserve_client_auth'])
  relay=SimpleNamespace(config=conn,base='http://127.0.0.1:18888',token='synthetic-local')
  self.recovery.takeover('claude',relay)
  live=json.loads(self.path.read_text());self.assertEqual(live['env']['ANTHROPIC_AUTH_TOKEN'],self.key)
  self.assertNotIn('ANTHROPIC_API_KEY',live['env']);self.assertEqual(live['env']['ANTHROPIC_DEFAULT_HAIKU_MODEL'],'ark-code-latest')
  self.assertFalse(self.recovery.file.exists());self.assertNotIn(self.key,self.recovery.route_file.read_text())
  restarted=Recovery(self.root,self.root,codec=self.recovery.codec)
  self.assertTrue(restarted.restore()['restored']);self.assertEqual(json.loads(self.path.read_text()),self.original)
 def test_route_restore_preserves_external_credential_edit(self):
  conn=self.recovery.prepare('claude');self.recovery.takeover('claude',SimpleNamespace(config=conn,base='http://127.0.0.1:18888',token='local'))
  data=json.loads(self.path.read_text());data['env']['ANTHROPIC_AUTH_TOKEN']='user-new-key';self.path.write_text(json.dumps(data))
  self.assertTrue(self.recovery.restore()['restored']);after=json.loads(self.path.read_text());self.assertEqual(after['env']['ANTHROPIC_AUTH_TOKEN'],'user-new-key');self.assertEqual(after['env']['ANTHROPIC_BASE_URL'],self.original['env']['ANTHROPIC_BASE_URL'])
 def test_dispatch_resolves_private_credentials_and_keeps_origin(self):
  app=App(self.root/'data',ROOT/'resources/references',home=self.root,codec=self.recovery.codec)
  row=app.local_connections.scan()[0]
  data={'local_id':row['id'],'configuration_id':row['configuration_id'],'kind':'check','request_limit':10,'token_limit':10000}
  estimate=app.dispatch('estimate',data)
  self.assertEqual(estimate['summary']['task_origin'],'local');self.assertEqual(estimate['summary']['local_id'],row['id']);self.assertNotIn(self.key,json.dumps(estimate))
  with patch.object(app,'start',return_value={'status':'running'}) as start:
   app.dispatch('start',data);self.assertEqual(start.call_args.args[0]['api_key'],self.key)
  app.close()
 def test_metered_request_uses_bearer_only_for_matching_credential(self):
  class Usage:
   requests=0;current_request=0
   def admit(self,p):pass
   def record(self,p,**kwargs):pass
  LOCAL.usage=Usage();LOCAL.auth_scheme='bearer';LOCAL.auth_key=self.key;LOCAL.auth_endpoint='https://example.invalid/v1/messages';LOCAL.via_proxy=False;LOCAL.proxy_base=None;LOCAL.progress=None;LOCAL.contrast_model=None
  response=SimpleNamespace(status_code=200,json=lambda:{})
  try:
   with patch('service.requests.post',return_value=response) as post:
    MeteredRequests().post(LOCAL.auth_endpoint,headers={'x-api-key':self.key},json={})
    self.assertEqual(post.call_args.kwargs['headers'],{'Authorization':'Bearer '+self.key})
    MeteredRequests().post(LOCAL.auth_endpoint,headers={'x-api-key':'contrast-key'},json={})
    self.assertEqual(post.call_args.kwargs['headers'],{'x-api-key':'contrast-key'})
  finally:
   LOCAL.usage=None;LOCAL.auth_key=None;LOCAL.auth_scheme=None;LOCAL.auth_endpoint=None

 def test_preflight_then_audit_reuses_credentials_and_accounts_for_usage(self):
  import time,re
  import requests
  import service
  app=App(self.root/'flow',ROOT/'resources/references',home=self.root,codec=self.recovery.codec)
  row=app.local_connections.scan()[0]
  ref=next(r['id'] for r in app.store.catalog() if r['baseline_available'])
  data={'local_id':row['id'],'configuration_id':row['configuration_id'],'reference':ref,'request_limit':100,'token_limit':100000,'kind':'check','preflight':True}
  # Use valid answers for every domain so the connection test does not
  # accidentally spend its quote retrying out-of-range year answers.
  from service import batches, prompt as group_prompt
  replies={}
  for group in batches(app.store.reference(ref)['probes']):
   probes=[p for _,p in group]
   replies[group_prompt(probes)]='\n'.join(f'({i+1}) {service.kbf.probe_consensus(p)}' for i,p in enumerate(probes))
  sent=[]
  def respond(url,**kwargs):
   self.assertEqual(url,'https://example.invalid/api/plan/v1/messages')
   self.assertEqual(kwargs['headers'].get('Authorization'),'Bearer '+self.key)
   self.assertNotIn('x-api-key',kwargs['headers']);sent.append(kwargs['json'])
   prompt=kwargs['json']['messages'][-1]['content']
   text=replies[prompt]
   response=requests.Response();response.status_code=200;response._content=json.dumps({'content':[{'type':'text','text':text}],'usage':{'input_tokens':20,'output_tokens':20}}).encode();return response
  def wait(task):
   end=time.monotonic()+15
   while time.monotonic()<end:
    current=app.store.get('task',task['id'])
    if current['status']!='running':return current
    time.sleep(.02)
   self.fail('worker did not finish')
  original=self.path.read_bytes()
  with patch('service.requests.Session.post',side_effect=respond),patch.object(service.kbf,'discover_thinking_strategy',return_value='bare'):
   e=app.dispatch('estimate',data)
   prep=wait(app.dispatch('start',{**data,'consent':True,'confirmation':e['confirmation']}))
   self.assertEqual(prep['status'],'complete',prep)
   data.update(kind='audit',preflight=False,preparation_id=prep['id'])
   e=app.dispatch('estimate',data);self.assertTrue(e['baseline_available']);self.assertGreater(e['projected_audit_tokens'],0)
   task=wait(app.dispatch('start',{**data,'consent':True,'confirmation':e['confirmation']}))
   self.assertEqual(task['status'],'complete',task);self.assertEqual(task['usage']['requests'],len(sent))
   self.assertEqual(task['origin'],'local');self.assertTrue(task['report'])
   self.assertNotIn(self.key,json.dumps(app.dispatch('bootstrap',{})))
  self.assertEqual(self.path.read_bytes(),original);self.assertFalse(self.recovery.file.exists());app.close()

if __name__=='__main__':unittest.main(verbosity=2)

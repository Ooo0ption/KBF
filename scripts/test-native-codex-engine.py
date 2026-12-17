"""Packaged engine + installed native Codex + isolated fake login + loopback SSE."""
import base64,json,os,re,subprocess,sys,tempfile,threading,time
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
# --benchmark runs an uninterrupted preflight plus six batches with known delays.
benchmark = '--benchmark' in sys.argv
size = 60 if benchmark else 12
ROOT=Path(__file__).resolve().parents[1]
exe=Path(os.environ.get('MODELMONITOR_ENGINE',str(ROOT/'build/engine/modelmonitor-engine/modelmonitor-engine')))
with tempfile.TemporaryDirectory(prefix='mm-native-account-') as folder:
 root=Path(folder);home=root/'home';ch=home/'.codex';ch.mkdir(parents=True);refs=root/'references';refs.mkdir()
 def b64(x):return base64.urlsafe_b64encode(json.dumps(x).encode()).decode().rstrip('=')
 token=b64({'alg':'none'})+'.'+b64({'exp':int(time.time())+3600,'https://api.openai.com/auth':{'chatgpt_account_id':'synthetic-account','chatgpt_plan_type':'plus'}})+'.synthetic'
 auth=json.dumps({'auth_mode':'chatgpt','tokens':{'id_token':token,'access_token':token,'refresh_token':'synthetic-refresh','account_id':'synthetic-account'},'last_refresh':time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime())})
 (ch/'auth.json').write_text(auth);config='model="gpt-account-fixture"\n';(ch/'config.toml').write_text(config)
 ref={'reference_model':'openai/gpt-account-fixture','timestamp':'2026-12-05','probes':[{'domain':'chemistry_bp','name':f'Probe-{i}','cloze_consensus':30+i} for i in range(size)],'target_results':{'gpt-account-fixture':{'total':size,'hamming':0}}}
 (refs/'fixture.json').write_text(json.dumps(ref));calls=[];authorized=[];api_calls=[];catalogs=[];groups=[];private_headers=[]
 class Model(BaseHTTPRequestHandler):
  def log_message(self,*a):pass
  def do_GET(self):
   catalogs.append(self.path.split('?')[0])
   if benchmark:time.sleep(.15)
   self.send_response(200);self.send_header('Content-Type','application/json');self.end_headers();self.wfile.write(b'{"models":[]}')
  def do_POST(self):
   body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
   if not self.path.endswith('/responses'):
    api_calls.append(self.path)
    prompt=json.dumps(body.get('messages',[]))
    nums=list(dict.fromkeys(int(n) for n in re.findall(r'Probe-(\d+)',prompt)))
    answer='\n'.join(f'({i+1}) {30+n}' for i,n in enumerate(nums)) if nums else '\n'.join(f'({i+1}) {i+1}' for i in range(10))
    data=({'content':[{'type':'text','text':answer}],'stop_reason':'end_turn','usage':{'input_tokens':20,'output_tokens':10}} if self.path.endswith('/messages') else {'choices':[{'message':{'content':answer},'finish_reason':'stop'}],'usage':{'prompt_tokens':20,'completion_tokens':10}})
    self.send_response(200);self.send_header('Content-Type','application/json');self.end_headers();self.wfile.write(json.dumps(data).encode());return
   if benchmark:time.sleep(.1)
   authorized.append(self.headers.get('Authorization')=='Bearer '+token and self.headers.get('chatgpt-account-id')=='synthetic-account')
   ids=list(dict.fromkeys(int(n) for n in re.findall(r'Probe-(\d+)',json.dumps(body.get('input')))));calls.append(len(ids));groups.append(ids);private_headers.append(bool(self.headers.get("x-mm-turn")))
   answer='\n'.join(f'({i+1}) {30+n}' for i,n in enumerate(ids))
   item={'id':'msg_fixture','type':'message','role':'assistant','status':'completed','content':[{'type':'output_text','text':answer,'annotations':[]}]}
   response={'id':'resp_fixture','object':'response','created_at':int(time.time()),'model':body['model'],'status':'completed','output':[item],'usage':{'input_tokens':20,'output_tokens':10,'total_tokens':30,'input_tokens_details':{'cached_tokens':0},'output_tokens_details':{'reasoning_tokens':0}}}
   events=[{'type':'response.created','response':{**response,'status':'in_progress','output':[]}},{'type':'response.output_item.added','output_index':0,'item':{**item,'status':'in_progress','content':[]}},{'type':'response.output_text.delta','item_id':item['id'],'output_index':0,'content_index':0,'delta':answer},{'type':'response.output_item.done','output_index':0,'item':item},{'type':'response.completed','response':response}]
   self.send_response(200);self.send_header('Content-Type','text/event-stream');self.end_headers()
   self.wfile.write(''.join('event: '+e['type']+'\ndata: '+json.dumps({**e,'sequence_number':i})+'\n\n' for i,e in enumerate(events)).encode())
 server=ThreadingHTTPServer(('127.0.0.1',0),Model);threading.Thread(target=server.serve_forever,daemon=True).start()
 env={**os.environ,'PATH':'/usr/bin:/bin:/usr/sbin:/sbin','MODELMONITOR_TEST_HOME':str(home),'MODELMONITOR_TEST_CODEX_UPSTREAM':f'http://127.0.0.1:{server.server_port}'}
 for proxy_name in ('HTTP_PROXY','HTTPS_PROXY','ALL_PROXY'):
  env[proxy_name]=env[proxy_name.lower()]='http://127.0.0.1:1'
 env['NO_PROXY']=env['no_proxy']='127.0.0.1,localhost'
 proc=subprocess.Popen([str(exe),'--data',str(root/'data'),'--references',str(refs)],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,env=env)
 try:
  assert json.loads(proc.stdout.readline())['ready']
  def call(action,data=None):
   proc.stdin.write(json.dumps({'id':1,'action':action,'data':data or {}})+'\n');proc.stdin.flush();result=json.loads(proc.stdout.readline());assert 'error' not in result,result;return result['result']
  def finish(data):
   e=call('estimate',data);t=call('start',{**data,'consent':True,'confirmation':e['confirmation']});end=time.monotonic()+90
   while time.monotonic()<end:
    t=next(x for x in call('bootstrap')['tasks'] if x['id']==t['id'])
    if t['status']!='running':return t
    time.sleep(.05)
   raise AssertionError('native task timeout')
  state=call('bootstrap');c=next(x for x in state['local_connections'] if x['client']=='codex');assert c['ready'],c
  opts={'local_id':c['id'],'configuration_id':c['configuration_id'],'reference':state['references'][0]['id'],'kind':'check','preflight':True,'request_limit':10,'token_limit':1000000}
  started=time.monotonic()
  prep=finish(opts)
  assert prep['status']=='complete',{'status':prep['status'],'usage':prep['usage'],'calls':calls}
  assert prep['usage']['stages']=={'preflight_sample':{'requests':1,'reported_tokens':30}},prep['usage']
  assert prep['usage']['reserved_tokens']==30 and prep['sample_usage']['reported_tokens']==30,prep['usage']
  if benchmark:
   audited=finish({**opts,'kind':'audit','preflight':False,'preparation_id':prep['id']})
   elapsed=round(1000*(time.monotonic()-started))
   assert audited['status']=='complete' and audited['usage']['reported_tokens']==210,audited['status']
   assert groups==[list(range(10))]+[list(range(i,i+10)) for i in range(0,60,10)] and not any(private_headers) and all(authorized),groups
   rows=call('task_log_export',{'id':audited['id']})['events']
   sessions=[e for e in rows if e['event']=='native_session_end']
   assert len(sessions)==7
   print(json.dumps(dict(elapsed_ms=elapsed,preflight_ms=prep['timing']['elapsed_ms'],audit_ms=audited['timing']['elapsed_ms'],
                         catalog_requests=len(catalogs),model_requests=len(calls),reported_tokens=audited['usage']['reported_tokens'],
                         worker_starts=sum(not e.get('worker_reused') for e in sessions),cli_ms=[e['cli_ms'] for e in sessions],
                         catalog_delay_ms=150,model_delay_ms=100)))
   raise SystemExit(0)
  def verify_api(protocol):
   before=len(api_calls)
   checked=finish({'kind':'check','preflight':True,'task_origin':'api','reference':opts['reference'],
     'base_url':f'http://127.0.0.1:{server.server_port}','api_key':'synthetic-api','model':'api-fixture','protocol':protocol,'request_limit':5,'token_limit':10000})
   detail={'protocol':protocol,'status':checked['status'],'requests':checked['usage']['requests'],'mock_calls':len(api_calls)-before}
   print('CROSS_TRANSPORT_CHECK',json.dumps(detail),flush=True)
   if os.environ.get('EXPECT_OLD_ROUTE_BUG'):
    assert detail['status']=='protocol_incompatible' and detail['requests']==detail['mock_calls']==0,detail
    print('REPRODUCED: native Codex succeeds; following API is blocked locally with zero requests',flush=True)
    return False
   assert checked['status']=='complete' and detail['requests']==detail['mock_calls']==1,detail
   assert checked['usage']['stages']=={'preflight_sample':{'requests':1,'reported_tokens':30}},checked['usage']
   return True
  if not verify_api('anthropic-messages'):raise SystemExit(0)
  verify_api('openai-chat')

  audited=finish({**opts,'kind':'audit','preflight':False,'preparation_id':prep['id']})
  assert audited['status']=='complete',audited
  assert calls==[10,10,2] and all(authorized),calls
  verify_api('anthropic-messages');verify_api('openai-chat')
  assert audited['usage']['requests']==3 and audited['usage']['reported_tokens']==90 and audited['usage']['reserved_tokens']==90,audited['usage']
  assert audited['usage']['stages']=={'preflight_sample':{'requests':1,'reported_tokens':30},'audit':{'requests':2,'reported_tokens':60}},audited['usage']
  result=next(r for r in call('bootstrap')['reports'] if r['id']==audited['report']);assert result['metrics']['error_rate']==0,result
  logs=call('task_log_export',{'id':audited['id']});assert len([e for e in logs['events'] if e['event']=='native_usage_settled'])==3
  sessions=[e for e in logs['events'] if e['event']=='native_session_end']
  assert groups==[list(range(10)),list(range(10)),[10,11]],groups
  assert not any(private_headers)
  print('NATIVE_TRANSPORT',json.dumps(dict(worker_reused=[e.get('worker_reused') for e in sessions],catalog_requests=len(catalogs),calls=calls,cli_ms=[e.get('cli_ms') for e in sessions])),flush=True)
  assert len(sessions)==3 and sessions[-1].get('worker_reused'),sessions
  assert len(catalogs)<=2,catalogs
  assert token not in json.dumps(logs) and 'synthetic-refresh' not in json.dumps(logs)
  # No intervening connections. The just-confirmed preflight and both audit batches
  # must use the same process but separate prompts and metering.
  catalogs.clear();calls.clear();groups.clear()
  warm=finish(opts)
  repeat=finish({**opts,'kind':'audit','preflight':False,'preparation_id':warm['id']})
  assert warm['status']==repeat['status']=='complete' and repeat['usage']['reported_tokens']==90,repeat
  rows=call('task_log_export',{'id':repeat['id']})['events']
  assert [e.get('worker_reused') for e in rows if e['event']=='native_session_end']==[False,True,True]
  assert groups==[list(range(10)),list(range(10)),[10,11]] and not any(private_headers),groups
  assert len(catalogs)<=1,catalogs
  budget=finish({**opts,'token_limit':1})
  assert budget['status']=='budget_exhausted' and budget['usage']['requests']==0,budget
  assert calls==[10,10,2]
  assert (ch/'auth.json').read_text()==auth and (ch/'config.toml').read_text()==config
  print('NATIVE_CODEX_PACKAGED_PASS: real CLI, isolated synthetic login, 2 runs of preflight + 2 audit batches, 6 loopback model calls, 90 tokens per run, reservations released, zero-error report, budget blocks extra calls, auth/config unchanged',flush=True)
 finally:
  if proc.poll() is None:
   try:call('shutdown');proc.wait(timeout=10)
   except Exception:proc.kill();proc.wait()
  server.shutdown();server.server_close()

"""Packaged discovery and native Codex execution with desktop PATH; synthetic credentials only."""
import json,os,subprocess,tempfile,threading,time,re,base64
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
root=Path(__file__).resolve().parent.parent
exe=root/'build/package/mac-arm64/ModelMonitor.app/Contents/Resources/engine/modelmonitor-engine'
calls=[]
class Server(BaseHTTPRequestHandler):
 def log_message(self,*args):pass
 def do_GET(self):
  self.send_response(200);self.send_header('Content-Type','application/json');self.end_headers();self.wfile.write(b'{"models":[]}')
 def do_POST(self):
  data=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
  calls.append(self.path)
  parts=[]
  def walk(v):
   if isinstance(v,str):parts.append(v)
   elif isinstance(v,list):
    for x in v:walk(x)
   elif isinstance(v,dict):
    for x in v.values():walk(x)
  walk(data.get('input',data.get('messages',[])))
  ids=list(dict.fromkeys(re.findall(r'Probe-(\d+)','\n'.join(parts))))
  answer='\n'.join(f'({i+1}) {30+int(n)}' for i,n in enumerate(ids)) or 'OK'
  self.send_response(200)
  if self.path.endswith('/responses'):
   self.send_header('Content-Type','text/event-stream');self.end_headers()
   item={'id':'msg_fixture','type':'message','role':'assistant','status':'completed','content':[{'type':'output_text','text':answer,'annotations':[]}]}
   response={'id':'resp_fixture','object':'response','created_at':int(time.time()),'model':data['model'],'status':'completed','output':[item],'usage':{'input_tokens':20,'output_tokens':10,'total_tokens':30,'input_tokens_details':{'cached_tokens':0},'output_tokens_details':{'reasoning_tokens':0}}}
   events=[{'type':'response.created','response':{**response,'status':'in_progress','output':[]}},{'type':'response.output_item.added','output_index':0,'item':{**item,'status':'in_progress','content':[]}},{'type':'response.output_text.delta','item_id':item['id'],'output_index':0,'content_index':0,'delta':answer},{'type':'response.output_item.done','output_index':0,'item':item},{'type':'response.completed','response':response}]
   self.wfile.write(''.join('event: '+e['type']+'\ndata: '+json.dumps({**e,'sequence_number':i})+'\n\n' for i,e in enumerate(events)).encode())
  else:
   self.send_header('Content-Type','application/json');self.end_headers();self.wfile.write(json.dumps({'content':[{'type':'text','text':answer}],'usage':{'input_tokens':20,'output_tokens':10}}).encode())
server=ThreadingHTTPServer(('127.0.0.1',0),Server);threading.Thread(target=server.serve_forever,daemon=True).start()
with tempfile.TemporaryDirectory(prefix='mm-runtime-check-') as tmp:
 p=Path(tmp);home=p/'home';(home/'.codex').mkdir(parents=True);(home/'.claude').mkdir();refs=p/'refs';refs.mkdir()
 jwt=lambda d:base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip('=')
 token=jwt({'alg':'none'})+'.'+jwt({'exp':int(time.time())+3600,'https://api.openai.com/auth':{'chatgpt_account_id':'synthetic-account','chatgpt_plan_type':'plus'}})+'.synthetic'
 (home/'.codex/auth.json').write_text(json.dumps({'auth_mode':'chatgpt','tokens':{'id_token':token,'access_token':token,'refresh_token':'synthetic-refresh','account_id':'synthetic-account'},'last_refresh':'2026-12-02T00:00:00Z'}))
 (home/'.codex/config.toml').write_text('model="gpt-runtime-fixture"\n')
 # A public-looking address is discovery-only; loopback testing is sent separately below.
 (home/'.claude/settings.json').write_text(json.dumps({'availableModels':['claude-runtime-fixture'],'env':{'ANTHROPIC_BASE_URL':'https://example.invalid/v1','ANTHROPIC_AUTH_TOKEN':'synthetic'}}))
 originals={str(f):f.read_bytes() for f in home.rglob('*') if f.is_file()}
 (refs/'fixture.json').write_text(json.dumps({'reference_model':'openai/gpt-runtime-fixture','timestamp':'2026-12-02','probes':[{'domain':'chemistry_bp','name':f'Probe-{i}','cloze_consensus':30+i} for i in range(12)],'target_results':{'gpt-runtime-fixture':{'total':12,'hamming':0}}}))
 env={**os.environ,'PATH':'/usr/bin:/bin:/usr/sbin:/sbin','MODELMONITOR_TEST_HOME':str(home),'MODELMONITOR_TEST_CODEX_UPSTREAM':f'http://127.0.0.1:{server.server_port}'}
 proc=subprocess.Popen([str(exe),'--data',str(p/'data'),'--references',str(refs)],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,env=env)
 try:
  assert json.loads(proc.stdout.readline())['ready']
  def call(action,data={}):
   proc.stdin.write(json.dumps({'id':1,'action':action,'data':data})+'\n');proc.stdin.flush();r=json.loads(proc.stdout.readline());assert 'error' not in r,r;return r['result']
  state=call('bootstrap');rows=state['local_connections'];assert all(x['ready'] for x in rows),rows
  claude=next(x for x in rows if x['client']=='claude');assert claude['model']=='claude-runtime-fixture' and claude['model_source']=='single_available_model'
  codex=next(x for x in rows if x['client']=='codex');ref=state['references'][0]['id']
  settings={'local_id':codex['id'],'configuration_id':codex['configuration_id'],'reference':ref,'kind':'check','preflight':True,'request_limit':10,'token_limit':1000000}
  estimate=call('estimate',settings);task=call('start',{**settings,'consent':True,'confirmation':estimate['confirmation']})
  deadline=time.monotonic()+90
  while time.monotonic()<deadline:
   task=next(t for t in call('bootstrap')['tasks'] if t['id']==task['id'])
   if task['status']!='running':break
   time.sleep(.1)
  assert task['status']=='complete',(task['status'],task.get('failure_detail'))
  assert task['usage']['requests']==1,task['usage']
  assert all(Path(f).read_bytes()==b for f,b in originals.items())
  call('shutdown');proc.wait(timeout=15)
  print(json.dumps({'result':'PASS','packaged_version':'0.2.19','desktop_PATH':env['PATH'],'Codex':'ready + native CLI preflight complete','Claude':'single-model configuration ready','loopback_requests':len(calls),'original_configs_unchanged':True}))
 finally:
  if proc.poll() is None:proc.kill()
server.shutdown();server.server_close()

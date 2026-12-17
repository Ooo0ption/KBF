"""Packaged estimate after strategy rejection; synthetic loopback only."""
import json,os,subprocess,tempfile,threading,time
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
root=Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory(prefix='mm-price-scope-') as tmp:
 folder=Path(tmp);refs=folder/'refs';refs.mkdir();data=folder/'data';data.mkdir()
 ref={'reference_model':'test/fixture','probes':[{'domain':'physics','name':f'item-{i}','value':10} for i in range(20)],'target_results':{'test/fixture':{'total':20,'hamming':0}}}
 (refs/'fixture.json').write_text(json.dumps(ref));(data/'openrouter-prices.json').write_text(json.dumps({'fetched_at':'2026-12-06T00:00:00+00:00','models':{'test/fixture':{'prompt':'0.000004','completion':'0.000020'}}}))
 calls=[]
 class Mock(BaseHTTPRequestHandler):
  def log_message(self,*a):pass
  def do_POST(self):
   body=json.loads(self.rfile.read(int(self.headers['Content-Length'])));calls.append((body.get('thinking'),body.get('output_config')))
   status=400 if len(calls)<=2 else 200
   payload={'error':{'type':'invalid_request'}} if status==400 else {'content':[{'type':'text','text':'\n'.join(f'({i+1}) 10' for i in range(10))}],'stop_reason':'end_turn','usage':{'input_tokens':100,'output_tokens':20}}
   self.send_response(status);self.send_header('Content-Type','application/json');self.end_headers();self.wfile.write(json.dumps(payload).encode())
 server=ThreadingHTTPServer(('127.0.0.1',0),Mock);threading.Thread(target=server.serve_forever,daemon=True).start()
 env={**os.environ,'MODELMONITOR_TEST_HOME':str(folder/'home'),'PATH':'/usr/bin:/bin'}
 proc=subprocess.Popen([str(root/'build/engine/modelmonitor-engine/modelmonitor-engine'),'--data',str(data),'--references',str(refs)],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,env=env)
 try:
  assert json.loads(proc.stdout.readline())['ready']
  def call(action,data=None):
   proc.stdin.write(json.dumps({'id':1,'action':action,'data':data or {}})+'\n');proc.stdin.flush();r=json.loads(proc.stdout.readline());assert 'error' not in r,r;return r['result']
  refid=call('bootstrap')['references'][0]['id']
  opts={'reference':refid,'kind':'check','preflight':True,'model':'test/fixture','protocol':'anthropic-messages','base_url':f'http://127.0.0.1:{server.server_port}','api_key':'synthetic','request_limit':20,'token_limit':100000,'task_origin':'api'}
  estimate=call('estimate',opts);t=call('start',{**opts,'consent':True,'confirmation':estimate['confirmation']});deadline=time.monotonic()+15
  while time.monotonic()<deadline:
   t=next(x for x in call('bootstrap')['tasks'] if x['id']==t['id'])
   if t['status']!='running':break
   time.sleep(.02)
  assert t['status']=='complete' and len(calls)==3,t
  assert calls==[({'type':'disabled'},None),({'type':'adaptive'},{'effort':'low'}),(None,{'effort':'low'})],calls
  assert t['usage']['unknown_usage'] and not t['sample_usage']['unknown_usage'],t
  cost=call('estimate',{**opts,'kind':'audit','preflight':False,'preparation_id':t['id']})
  assert abs(cost['projected_audit_cost']-.0016)<1e-12 and cost['projected_audit_tokens']==240,cost
  assert cost['preparation_cost'] is None,cost
  assert len(calls)==3,'estimate must not issue model requests'
  print('PACKAGED_SAMPLE_PRICE_PASS: two rejected strategies + complete sample; audit USD 0.0016, preparation cost remains unknown, exactly three loopback calls')
 finally:
  if proc.poll() is None:
   try:call('shutdown');proc.wait(timeout=10)
   except Exception:proc.kill();proc.wait()
  server.shutdown();server.server_close()

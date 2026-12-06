import json, sys, tempfile, threading, time, unittest, uuid
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parent.parent/'engines/kbf'))
from pricing import Prices
from diagnostics import TaskLog
from service import App, Usage, LOCAL, MeteredRequests, kbf, TaskStop
import requests

class PricingDiagnosticsTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.prices=Prices(self.root)
  self.prices.snapshot={'fetched_at':'2026-12-02T00:00:00+00:00','models':{'vendor/model-1.0':{'prompt':'0.000002','completion':'0.000008'},'vendor/free':{'prompt':'0','completion':'0'}}}
 def tearDown(self):self.tmp.cleanup()
 def test_alias_reference_fallback_and_unknown(self):
  p=self.prices.quote('model-1-0');self.assertEqual(p['input_price'],2);self.assertEqual(p['price_basis'],'requested-model')
  p=self.prices.quote('ark-code-latest','vendor/model-1.0');self.assertEqual(p['price_basis'],'reference-model');self.assertEqual(p['output_price'],8)
  self.assertIsNone(self.prices.quote('missing')['input_price']);self.assertEqual(self.prices.quote('vendor/free')['input_price'],0)
 def test_account_price_equal_api_and_no_caller_override(self):
  app=App(self.root/'data',self.root/'bundled',self.root/'home');app.prices=self.prices
  try:
   data={'model':'vendor/model-1.0','kind':'check','input_price':999,'output_price':999}
   e=app.estimate(data);self.assertEqual(e['summary']['input_price'],2);self.assertEqual(e['price_source'],'openrouter')
   u=Usage({});u.stage='audit';u.admit({});u.record({'usage':{'input_tokens':20,'output_tokens':20}})
   expected=.0002
   for transport in [None,'codex-account']:
    self.assertAlmostEqual(u.public({**app.priced(data),'transport':transport})['estimated_cost'],expected)
   old={'id':'old','reference':None,'confirmed_settings':data,'usage':{'input_tokens':20,'output_tokens':20,'unknown_usage':False,'price_source':'user','estimated_cost':999}}
   self.assertAlmostEqual(app.public_task(old)['usage']['estimated_cost'],expected)
   self.assertEqual(old['usage']['estimated_cost'],999) # historical store unchanged
  finally:app.close();app.store.db.close()
 def test_network_time_connection_reuse_and_secret_redaction(self):
  peers=[]
  class Handler(BaseHTTPRequestHandler):
   protocol_version='HTTP/1.1'
   def log_message(self,*args):pass
   def do_POST(self):
    peers.append(self.client_address);self.rfile.read(int(self.headers['Content-Length']))
    time.sleep(.04)
    body=json.dumps({'choices':[{'message':{'content':'private response'}}],'usage':{'prompt_tokens':20,'completion_tokens':10}}).encode()
    self.send_response(200);self.send_header('Content-Length',str(len(body)));self.end_headers();time.sleep(.04);self.wfile.write(body)
  server=ThreadingHTTPServer(('127.0.0.1',0),Handler);threading.Thread(target=server.serve_forever,daemon=True).start()
  LOCAL.usage=Usage({});LOCAL.session=requests.Session();LOCAL.diagnostics=TaskLog(self.root,str(uuid.uuid4()));LOCAL.stage='audit';LOCAL.progress=None;LOCAL.contrast_model=None;LOCAL.auth_scheme=None;LOCAL.proxy_base=None
  log=LOCAL.diagnostics
  try:
   for _ in range(2):MeteredRequests().post('http://127.0.0.1:'+str(server.server_port)+'/v1?secret=url-secret',headers={'Authorization':'Bearer private-token'},json={'model':'fixture','messages':[{'role':'user','content':'private prompt'}],'max_tokens':100})
   rows=[json.loads(x) for x in log.path.read_text().splitlines()];ends=[x for x in rows if x['event']=='http_end']
   self.assertEqual(len(ends),2);self.assertEqual(peers[0],peers[1]);self.assertGreater(ends[0]['headers_ms'],30);self.assertGreater(ends[0]['body_ms'],30)
   for secret in ['private-token','private prompt','private response','url-secret','Authorization']:self.assertNotIn(secret,log.path.read_text())
   print('TIMING_FIXTURE',json.dumps({'network_ms':log.summary()['network_ms'],'total_ms':log.summary()['elapsed_ms'],'same_tcp_connection':peers[0]==peers[1]}))
  finally:LOCAL.session.close();LOCAL.session=None;LOCAL.usage=None;LOCAL.diagnostics=None;server.shutdown();server.server_close()
 def test_error_category_without_raw_error(self):
  LOCAL.usage=Usage({});LOCAL.session=requests.Session();LOCAL.diagnostics=TaskLog(self.root,str(uuid.uuid4()));LOCAL.stage='audit';LOCAL.progress=None;LOCAL.contrast_model=None;LOCAL.auth_scheme=None;LOCAL.proxy_base=None
  log=LOCAL.diagnostics
  try:
   with patch.object(LOCAL.session,'post',side_effect=requests.ReadTimeout('secret-key and private URL')):
    with self.assertRaises(requests.ReadTimeout):MeteredRequests().post('https://example.invalid',json={})
   text=log.path.read_text();self.assertIn('ReadTimeout',text);self.assertNotIn('secret-key',text)
  finally:LOCAL.session.close();LOCAL.session=None;LOCAL.usage=None;LOCAL.diagnostics=None
 def test_cancel_interrupts_retry_delay(self):
  LOCAL.usage=Usage({});LOCAL.diagnostics=TaskLog(self.root,str(uuid.uuid4()));LOCAL.usage.cancel.set();start=time.monotonic()
  try:
   with self.assertRaises(TaskStop):kbf.time.sleep(15)
   self.assertLess(time.monotonic()-start,.2);self.assertIn('retry_wait',LOCAL.diagnostics.path.read_text())
  finally:LOCAL.usage=None;LOCAL.diagnostics=None
 def test_unwritable_log_location_does_not_break_detection(self):
  (self.root/'logs').write_text('not a directory')
  log=TaskLog(self.root,str(uuid.uuid4()));log.emit('http_end',elapsed_ms=12)
  self.assertFalse(log.summary()['log_available']);self.assertEqual(log.summary()['network_ms'],12)
 def test_validation_reason_is_saved_without_answer_text(self):
  from core import parse_answers
  task={};u=Usage({});u.diagnostics=TaskLog(self.root,str(uuid.uuid4()))
  group=[(0,{'domain':'chemistry'}),(1,{'domain':'chemistry'})]
  # Construct only sanitized structural information, never persist raw replies.
  info={'valid':1,'duplicates':[1],'outside':[],'unnumbered':0,'missing':[2]}
  App.validation_event(task,u,6,group,2,info,'duplicate_numbers',True)
  self.assertEqual(task['failure_detail']['batch'],6);self.assertEqual(task['failure_detail']['duplicate_count'],1)
  event=json.loads(u.diagnostics.path.read_text());self.assertEqual(event['event'],'answer_validation');self.assertEqual(event['reason'],'duplicate_numbers')
 def test_log_retention_and_allowlist(self):
  log=TaskLog(self.root,str(uuid.uuid4()));log.emit('test',headers='private',body='private',phase='audit',elapsed_ms=1)
  self.assertNotIn('private',log.path.read_text())
  for n in range(105):(self.root/'logs'/('task-fixture'+str(n)+'.jsonl')).write_text('{}')
  TaskLog(self.root,str(uuid.uuid4())).emit('task_start')
  self.assertLessEqual(len(list((self.root/'logs').glob('*.jsonl'))),100)

if __name__=='__main__':unittest.main()

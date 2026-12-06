"""Real HTTP boundaries of the experimental relay, with synthetic credentials."""
import json,sys,threading,unittest
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
sys.path.insert(0,str(Path(__file__).resolve().parent.parent/'engines/kbf'))
import requests
from codex_oauth_relay import CodexOAuthRelay

class OfficialRelayTests(unittest.TestCase):
 def setUp(self):
  self.received=[];self.release=threading.Event();owner=self
  class Mock(BaseHTTPRequestHandler):
   def log_message(self,*a):pass
   def do_POST(self):
    body=self.rfile.read(int(self.headers['Content-Length']))
    owner.received.append((dict(self.headers),body))
    if body==b'redirect':
     self.send_response(302);self.send_header('Location','http://127.0.0.1:1/do-not-follow');self.send_header('Content-Length','0');self.end_headers();return
    self.send_response(200);self.send_header('Content-Type','text/event-stream');self.end_headers()
    self.wfile.write(b'data: first\n\n');self.wfile.flush()
    if body==b'stream':owner.release.wait(5)
    self.wfile.write(b'data: done\n\n');self.wfile.flush()
  self.mock=ThreadingHTTPServer(('127.0.0.1',0),Mock);threading.Thread(target=self.mock.serve_forever,daemon=True).start()
  self.relay=CodexOAuthRelay(mock_upstream=f'http://127.0.0.1:{self.mock.server_port}')
  self.url=self.relay.base_url+'/responses';self.headers={'Authorization':'Bearer synthetic-only','chatgpt-account-id':'synthetic-account','x-codex-test':'preserve','Cookie':'do-not-forward','x-api-key':'do-not-forward'}
 def tearDown(self):
  self.release.set();self.relay.close();self.mock.shutdown();self.mock.server_close()
 def test_auth_body_identity_preserved_but_cookies_and_keys_removed(self):
  payload=b'{"input":"private prompt","stream":true}'
  r=requests.post(self.url,headers=self.headers,data=payload,timeout=5);self.assertEqual(r.status_code,200)
  h,b=self.received[0];self.assertEqual(h['Authorization'],self.headers['Authorization']);self.assertEqual(h['chatgpt-account-id'],'synthetic-account');self.assertEqual(h['x-codex-test'],'preserve');self.assertEqual(b,payload)
  self.assertNotIn('Cookie',h);self.assertNotIn('x-api-key',h)
  saved=json.dumps(self.relay.events);self.assertNotIn('synthetic-only',saved);self.assertNotIn('private prompt',saved);self.assertNotIn('synthetic-account',saved)
 def test_unauthenticated_and_placeholder_requests_never_reach_upstream(self):
  for headers in ({},{'Authorization':'Bearer PROXY_MANAGED'},{'Authorization':'Bearer '}):
   self.assertEqual(requests.post(self.url,headers=headers,data=b'{}',timeout=5).status_code,401)
  self.assertEqual(self.received,[])
 def test_second_model_request_is_blocked(self):
  self.assertEqual(requests.post(self.url,headers=self.headers,data=b'{}',timeout=5).status_code,200)
  self.assertEqual(requests.post(self.url,headers=self.headers,data=b'{}',timeout=5).status_code,429);self.assertEqual(len(self.received),1)
 def test_unknown_path_and_redirect_cannot_change_destination(self):
  self.assertEqual(requests.post(self.relay.base_url+'/https://other.invalid',headers=self.headers,data=b'{}',timeout=5).status_code,404)
  r=requests.post(self.url,headers=self.headers,data=b'redirect',timeout=5,allow_redirects=False)
  self.assertEqual(r.status_code,302);self.assertNotIn('Location',r.headers);self.assertEqual(len(self.received),1)
 def test_first_stream_chunk_arrives_before_upstream_finishes(self):
  with requests.post(self.url,headers=self.headers,data=b'stream',stream=True,timeout=3) as response:
   self.assertEqual(response.raw.read1(13),b'data: first\n\n');self.assertFalse(self.release.is_set());self.release.set();self.assertEqual(response.raw.read(),b'data: done\n\n')
 def test_nonlocal_mock_override_is_rejected(self):
  with self.assertRaises(ValueError):CodexOAuthRelay(mock_upstream='https://other.invalid')

if __name__=='__main__':unittest.main()

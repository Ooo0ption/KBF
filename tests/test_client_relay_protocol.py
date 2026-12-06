"""Relay protocol regressions: synthetic tools, auxiliary endpoints and failures."""
import json
import sys
import threading
import unittest
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT/'engines/kbf'))
from connections import Relay

class ClientProtocolTests(unittest.TestCase):
    def setUp(self):
        self.seen=[];self.status=200;self.mime='application/json';self.reply=b'{"ok":true}'
        case=self
        class Upstream(BaseHTTPRequestHandler):
            def log_message(self,*args): pass
            def do_POST(self):
                body=self.rfile.read(int(self.headers['Content-Length']))
                case.seen.append((self.path,dict(self.headers),body))
                self.send_response(case.status)
                self.send_header('Content-Type',case.mime)
                self.send_header('Content-Length',str(len(case.reply)))
                self.end_headers();self.wfile.write(case.reply)
        self.upstream=ThreadingHTTPServer(('127.0.0.1',0),Upstream)
        threading.Thread(target=self.upstream.serve_forever,daemon=True).start()
        self.relays=[]
    def tearDown(self):
        for relay in self.relays: relay.close()
        self.upstream.shutdown();self.upstream.server_close()
    def relay(self,protocol):
        relay=Relay({'base_url':f'http://127.0.0.1:{self.upstream.server_port}/custom/v1','protocol':protocol,'api_key':'synthetic-upstream','model':'synthetic-model'})
        self.relays.append(relay);return relay
    def send(self,relay,path,body,headers=None):
        headers={'Authorization':'Bearer '+relay.token,'Content-Type':'application/json',**(headers or {})}
        return requests.post(relay.base+path,headers=headers,data=body,timeout=5)
    def test_codex_tool_definitions_and_outputs_are_byte_preserved(self):
        r=self.relay('openai-responses')
        for items in [[{'role':'user','content':'synthetic private prompt'}],[{'type':'function_call_output','call_id':'call_synthetic','output':'synthetic private tool output'}]]:
            body=json.dumps({'model':'synthetic-model','tools':[{'type':'function','name':'read_fixture','description':'fixture','parameters':{'type':'object'}}], 'input':items,'parallel_tool_calls':True,'reasoning':{'effort':'low'},'metadata':{'fixture':True}},ensure_ascii=False,indent=2).encode()
            response=self.send(r,'/v1/responses',body)
            self.assertEqual(response.status_code,200);self.assertEqual(self.seen[-1][2],body)
            self.assertEqual(self.seen[-1][1]['Authorization'],'Bearer synthetic-upstream')
        observation=json.dumps(r.observations())
        for secret in ['synthetic private','read_fixture','synthetic-upstream',r.token]:self.assertNotIn(secret,observation)
    def test_claude_tool_use_results_and_beta_header_are_preserved(self):
        r=self.relay('anthropic-messages')
        body=json.dumps({'model':'synthetic-model','max_tokens':100,'tools':[{'name':'read_fixture','input_schema':{'type':'object'}}], 'messages':[{'role':'assistant','content':[{'type':'tool_use','id':'tool_synthetic','name':'read_fixture','input':{}}]}, {'role':'user','content':[{'type':'tool_result','tool_use_id':'tool_synthetic','content':'synthetic private tool output'}]}]}).encode()
        response=self.send(r,'/v1/messages',body,{'anthropic-beta':'tools-fixture','anthropic-version':'2023-06-01'})
        self.assertEqual(response.status_code,200);self.assertEqual(self.seen[-1][2],body)
        headers={k.lower():v for k,v in self.seen[-1][1].items()}
        self.assertEqual(headers['x-api-key'],'synthetic-upstream');self.assertNotIn('authorization',headers)
        self.assertEqual(headers['anthropic-beta'],'tools-fixture')
        self.assertNotIn('synthetic private',json.dumps(r.observations()))
    def test_tool_call_sse_events_are_byte_preserved(self):
        for protocol,path,events in [('openai-responses','/v1/responses',[{'type':'response.function_call_arguments.delta','delta':'{"path":'},{'type':'response.function_call_arguments.done','arguments':'{"path":"fixture.txt"}'}]),('anthropic-messages','/v1/messages',[{'type':'content_block_start','index':0,'content_block':{'type':'tool_use','id':'tool_synthetic','name':'read_fixture','input':{}}},{'type':'content_block_delta','index':0,'delta':{'type':'input_json_delta','partial_json':'{"path":"fixture.txt"}'}}])]:
            with self.subTest(protocol=protocol):
                r=self.relay(protocol);self.mime='text/event-stream'
                self.reply=''.join('event: '+e['type']+'\ndata: '+json.dumps(e)+'\n\n' for e in events).encode()
                result=self.send(r,path,b'{"model":"synthetic-model","stream":true}')
                self.assertEqual(result.content,self.reply);self.assertEqual(result.headers['Content-Type'],'text/event-stream')
    def test_compact_and_count_tokens_keep_full_endpoint_path(self):
        for protocol,path,expected in [('openai-responses','/v1/responses/compact','/custom/v1/responses/compact'),('anthropic-messages','/v1/messages/count_tokens','/custom/v1/messages/count_tokens')]:
            with self.subTest(protocol=protocol):
                r=self.relay(protocol);result=self.send(r,path,b'{"model":"synthetic-model"}')
                self.assertEqual(result.status_code,200);self.assertEqual(self.seen[-1][0],expected)
                self.assertIsNone(r.last_ordinary)
    def test_upstream_errors_preserve_status_and_body(self):
        r=self.relay('openai-responses')
        for status in [401,429,500]:
            with self.subTest(status=status):
                self.status=status;self.reply=b'{"error":{"message":"synthetic failure"}}'
                response=self.send(r,'/v1/responses',b'{"model":"synthetic-model"}')
                self.assertEqual(response.status_code,status);self.assertEqual(response.content,self.reply)
                self.assertEqual(r.observations()[0]['status'],status)
    def test_unauthorized_and_wrong_route_do_not_reach_upstream(self):
        r=self.relay('openai-responses')
        self.assertEqual(self.send(r,'/v1/responses',b'{}',{'Authorization':'Bearer invalid'}).status_code,401)
        self.assertEqual(self.send(r,'/v1/messages',b'{}').status_code,404)
        self.assertEqual(self.seen,[])

if __name__=='__main__':unittest.main(verbosity=2)

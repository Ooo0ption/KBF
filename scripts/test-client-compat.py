"""Installed Codex / Claude Code -> real relay -> loopback mock; no paid calls."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path

ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT/'engines/kbf'))
from connections import Relay,Recovery

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def do_POST(self):
        data=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        model=data.get('model','synthetic');events=[]
        # Kimi-style bearer-only gateway; reject the old x-api-key rewrite.
        if model == 'kimi-test' and (self.headers.get('Authorization') not in ('Bearer synthetic-original','Bearer synthetic-upstream') or not self.headers.get('User-Agent', '').startswith('claude-cli/')):
            self.send_response(401);self.send_header('Content-Length','0');self.end_headers();return
        if self.path.endswith('/count_tokens'):
            payload={'input_tokens':10}
        elif self.path.endswith('/responses'):
            item={'id':'msg_qa','type':'message','role':'assistant','status':'completed','content':[{'type':'output_text','text':'OK','annotations':[]}]}
            response={'id':'resp_qa','object':'response','created_at':int(time.time()),'model':model,'status':'completed','output':[item],
                'usage':{'input_tokens':10,'output_tokens':2,'total_tokens':12,'input_tokens_details':{'cached_tokens':0},'output_tokens_details':{'reasoning_tokens':0}}}
            payload=response
            events=[{'type':'response.created','response':dict(response,status='in_progress',output=[])},
                {'type':'response.output_item.added','output_index':0,'item':dict(item,status='in_progress',content=[])},
                {'type':'response.content_part.added','item_id':'msg_qa','output_index':0,'content_index':0,'part':{'type':'output_text','text':'','annotations':[]}},
                {'type':'response.output_text.delta','item_id':'msg_qa','output_index':0,'content_index':0,'delta':'OK'},
                {'type':'response.output_text.done','item_id':'msg_qa','output_index':0,'content_index':0,'text':'OK'},
                {'type':'response.output_item.done','output_index':0,'item':item},
                {'type':'response.completed','response':response}]
        else:
            payload={'id':'msg_qa','type':'message','role':'assistant','model':model,'content':[{'type':'text','text':'OK'}],
                'stop_reason':'end_turn','stop_sequence':None,'usage':{'input_tokens':10,'output_tokens':2}}
            events=[{'type':'message_start','message':dict(payload,content=[],stop_reason=None,usage={'input_tokens':10,'output_tokens':1})},
                {'type':'content_block_start','index':0,'content_block':{'type':'text','text':''}},
                {'type':'content_block_delta','index':0,'delta':{'type':'text_delta','text':'OK'}},
                {'type':'content_block_stop','index':0},
                {'type':'message_delta','delta':{'stop_reason':'end_turn','stop_sequence':None},'usage':{'output_tokens':2}},
                {'type':'message_stop'}]
        if data.get('stream') and events:
            for n,event in enumerate(events):event['sequence_number']=n
            encoded=''.join('event: '+e['type']+'\ndata: '+json.dumps(e)+'\n\n' for e in events).encode()
            mime='text/event-stream'
        else:encoded=json.dumps(payload).encode();mime='application/json'
        self.send_response(200);self.send_header('Content-Type',mime);self.send_header('Content-Length',str(len(encoded)));self.end_headers()
        self.wfile.write(encoded);self.wfile.flush()

def command(client):
    if os.name != 'nt':
        executable=shutil.which(client)
        return [executable] if executable else None
    launcher=shutil.which(client+'.cmd')
    if not launcher:return None
    modules=Path(launcher).parent/'node_modules'
    if client=='codex':return [shutil.which('node'),str(modules/'@openai/codex/bin/codex.js')]
    return [str(modules/'@anthropic-ai/claude-code/bin/claude.exe')]

server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
threading.Thread(target=server.serve_forever,daemon=True).start()
results=[]
try:
    with tempfile.TemporaryDirectory(prefix='modelmonitor-client-') as tmp:
        folder=Path(tmp)
        for client,protocol,model in [('codex','openai-responses','synthetic-model'),('claude','anthropic-messages','claude-sonnet-4-5'),('claude','anthropic-messages','kimi-test')]:
            executable=command(client)
            if not executable:
                results.append({'client':client,'status':'not_installed'});continue
            home=folder/(client+'-'+model);home.mkdir();(home/'work').mkdir()
            recovery=Recovery(home,home,codec=lambda b,decrypt=False:b)
            path=recovery.paths()[client]
            path.parent.mkdir(parents=True,exist_ok=True)
            original=(f'model="{model}"\nmodel_provider="original"\n# preserve original connection\n'
                f'[model_providers.original]\nname="Original mock"\nbase_url="http://127.0.0.1:{server.server_port}/v1"\n'
                'wire_api="responses"\nexperimental_bearer_token="synthetic-original"\n') if client=='codex' else json.dumps({
                    'env':{'ANTHROPIC_MODEL':model,'ANTHROPIC_BASE_URL':f'http://127.0.0.1:{server.server_port}',
                           ('ANTHROPIC_AUTH_TOKEN' if model=='kimi-test' else 'ANTHROPIC_API_KEY'):'synthetic-original'},'unrelated':'keep'})
            path.write_text(original,'utf-8')
            relay=Relay({'base_url':f'http://127.0.0.1:{server.server_port}','protocol':protocol,'api_key':'synthetic-upstream','model':model,'auth_scheme':'bearer' if model=='kimi-test' else 'x-api-key'})
            try:
                env={k:v for k,v in os.environ.items() if not k.startswith(('ANTHROPIC_','CLAUDE','CODEX','OPENAI_')) and k!='NODE_OPTIONS'}
                env.update(HOME=str(home),USERPROFILE=str(home),CODEX_HOME=str(home/'.codex'),CLAUDE_CONFIG_DIR=str(home/'.claude'),
                    CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1',DISABLE_TELEMETRY='1',DISABLE_AUTOUPDATER='1',DISABLE_ERROR_REPORTING='1')
                version=subprocess.run(executable+['--version'],capture_output=True,text=True,encoding='utf-8',errors='replace',env=env,timeout=15).stdout.strip()
                args=['exec','--skip-git-repo-check','--ephemeral','--ignore-rules','--sandbox','read-only','--json','-c','model_reasoning_effort="none"','Reply with exactly OK. Do not use tools.'] if client=='codex' else [
                    '-p','--bare','--tools','','--no-session-persistence','--settings',str(path),'--output-format','json','--system-prompt','Reply with exactly OK. Do not use tools.','Reply with exactly OK.']
                def invoke():
                    return subprocess.run(executable+args,capture_output=True,text=True,encoding='utf-8',errors='replace',env=env,cwd=home/'work',timeout=45)
                before=invoke()
                recovery.takeover(client,relay)
                run=invoke()
                clean=(run.stdout+'\n'+run.stderr).replace(relay.token,'[redacted]').replace('synthetic-upstream','[synthetic]')
                observations=relay.observations()
                ok=run.returncode==0 and 'OK' in run.stdout and bool(observations)
                restored=recovery.restore()
                after=invoke()
                before_ok=before.returncode==0 and 'OK' in before.stdout
                after_ok=after.returncode==0 and 'OK' in after.stdout
                # Both ordinary connections must still work, and the restored
                # request must bypass the app relay. Only temporary configs exist.
                restoration_ok=restored['restored'] and len(relay.observations())==len(observations)
                ok=ok and before_ok and after_ok and restoration_ok
                results.append({'client':client,'model':model,'version':version,'status':'passed' if ok else 'failed','exit_code':run.returncode,
                    'requests':len(observations),'observations':observations,'restored':restored['restored'],
                    'usable_before_takeover':before_ok,'usable_after_restore':after_ok,
                    'restored_request_bypasses_relay':restoration_ok,'output':clean[-7000:]})
                print(client,results[-1]['status'],version,'requests',len(observations),flush=True)
            finally:
                recovery.restore(preserve_external=True);relay.close()
    output=Path(sys.argv[1]) if len(sys.argv)>1 else ROOT/'build/qa/client-compatibility.json'
    output.parent.mkdir(parents=True,exist_ok=True);output.write_text(json.dumps(results,ensure_ascii=False,indent=2),'utf-8')
    print('Evidence:',output)
    if any(r['status']=='failed' for r in results):raise SystemExit(1)
finally:server.shutdown();server.server_close()

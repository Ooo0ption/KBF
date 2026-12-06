"""Run an isolated Codex process through the official-auth experimental relay.
Default is loopback simulation. --live sends at most one upstream model request.
No edits to user config/auth; no credentials in arguments, output, or reports.
"""
import argparse,base64,hashlib,json,os,shutil,subprocess,sys,tempfile,threading,time,tomllib
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT/'engines/kbf'))
from codex_oauth_relay import CodexOAuthRelay

def digest(path): return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None

def run(args):
    mock=None
    received=[]
    with tempfile.TemporaryDirectory(prefix='modelmonitor-codex-oauth-') as tmp:
        work=Path(tmp); (work/'work').mkdir()
        instructions=work/'instructions.txt';instructions.write_text('This is a connectivity test. Reply with exactly OK. Do not call any tools.')
        if args.live:
            auth_home=Path(os.environ.get('CODEX_HOME') or Path.home()/'.codex')
            auth=json.loads((auth_home/'auth.json').read_text())
            if auth.get('auth_mode')!='chatgpt' or not auth.get('tokens',{}).get('access_token'):
                raise RuntimeError('File-based ChatGPT login required for this experiment; Keychain is not accessed')
            del auth
            config=tomllib.loads((auth_home/'config.toml').read_text())
            model=args.model or config.get('model')
            if not model: raise RuntimeError('model is required')
        else:
            auth_home=work/'codex-home';auth_home.mkdir()
            def jwt(data): return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip('=')
            token=jwt({'alg':'none'})+'.'+jwt({'exp':int(time.time())+3600,'https://api.openai.com/auth':{'chatgpt_account_id':'synthetic-account','chatgpt_plan_type':'plus'}})+'.synthetic'
            (auth_home/'auth.json').write_text(json.dumps({'auth_mode':'chatgpt','tokens':{'id_token':token,'access_token':token,'refresh_token':'synthetic-refresh','account_id':'synthetic-account'},'last_refresh':time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime())}))
            (auth_home/'config.toml').write_text('model="synthetic-model"\n# must remain unchanged\n')
            model='synthetic-model'
            class Mock(BaseHTTPRequestHandler):
                def log_message(self,*a):pass
                def do_GET(self):
                    data=json.dumps({'models':[]}).encode();self.send_response(200);self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
                def do_POST(self):
                    raw=self.rfile.read(int(self.headers['Content-Length']))
                    received.append({'auth_unchanged':self.headers.get('Authorization')=='Bearer '+token,'account_unchanged':self.headers.get('chatgpt-account-id')=='synthetic-account','path':self.path,'body_nonempty':bool(raw)})
                    item={'id':'msg_test','type':'message','role':'assistant','status':'completed','content':[{'type':'output_text','text':'OK','annotations':[]}]}
                    response={'id':'resp_test','object':'response','created_at':int(time.time()),'model':model,'status':'completed','output':[item],'usage':{'input_tokens':10,'output_tokens':2,'total_tokens':12,'input_tokens_details':{'cached_tokens':0},'output_tokens_details':{'reasoning_tokens':0}}}
                    events=[{'type':'response.created','response':dict(response,status='in_progress',output=[])},{'type':'response.output_item.added','output_index':0,'item':dict(item,status='in_progress',content=[])},{'type':'response.output_text.delta','item_id':'msg_test','output_index':0,'content_index':0,'delta':'OK'},{'type':'response.output_item.done','output_index':0,'item':item},{'type':'response.completed','response':response}]
                    encoded=''.join('event: '+e['type']+'\ndata: '+json.dumps(dict(e,sequence_number=i))+'\n\n' for i,e in enumerate(events)).encode()
                    self.send_response(200);self.send_header('Content-Type','text/event-stream');self.send_header('Content-Length',str(len(encoded)));self.end_headers();self.wfile.write(encoded)
            mock=ThreadingHTTPServer(('127.0.0.1',0),Mock);threading.Thread(target=mock.serve_forever,daemon=True).start()
        original={n:digest(auth_home/n) for n in ('config.toml','auth.json')}
        relay=CodexOAuthRelay(mock_upstream=f'http://127.0.0.1:{mock.server_port}' if mock else None)
        try:
            env={k:v for k,v in os.environ.items() if not k.startswith(('OPENAI_','ANTHROPIC_','CODEX_','CLAUDE_')) and k not in ('NODE_OPTIONS','RUST_LOG')}
            env['CODEX_HOME']=str(auth_home)
            overrides={'model_provider':'modelmonitor_experiment','model_providers.modelmonitor_experiment':{'name':'ModelMonitor official-auth experiment','base_url':relay.base_url,'wire_api':'responses','requires_openai_auth':True,'supports_websockets':False,'request_max_retries':0,'stream_max_retries':0},'model_reasoning_effort':'low','model_instructions_file':str(instructions),'project_doc_max_bytes':0,'features.shell_tool':False,'features.shell_snapshot':False,'features.apps':False,'features.plugins':False,'features.multi_agent':False,'web_search':'disabled','approval_policy':'never','cli_auth_credentials_store':'file','history.persistence':'none','analytics.enabled':False,'feedback.enabled':False,'log_dir':str(work/'logs'),'sqlite_home':str(work/'sqlite')}
            def toml(value):
                if isinstance(value,dict):return '{'+','.join(k+'='+toml(v) for k,v in value.items())+'}'
                return json.dumps(value)
            cli=shutil.which('codex');command=[cli,'exec','--ignore-user-config','--ignore-rules','--ephemeral','--skip-git-repo-check','--sandbox','read-only','--json','-C',str(work/'work'),'-m',model]
            for k,v in overrides.items():command+=['-c',k+'='+toml(v)]
            command+=['Reply with exactly OK. Do not use tools.']
            timed_out=False
            try: completed=subprocess.run(command,env=env,cwd=work/'work',capture_output=True,text=True,timeout=115)
            except subprocess.TimeoutExpired as exc:
                timed_out=True;completed=subprocess.CompletedProcess(command,-1,exc.stdout.decode() if isinstance(exc.stdout,bytes) else exc.stdout or '',exc.stderr.decode() if isinstance(exc.stderr,bytes) else exc.stderr or '')
            final=[];errors=[];item_types=[]
            for line in completed.stdout.splitlines():
                try:
                    e=json.loads(line)
                    if e.get('type') in ('item.started','item.completed'):item_types.append(e.get('item',{}).get('type'))
                    if e.get('type')=='item.completed' and e.get('item',{}).get('type')=='agent_message':final.append(e['item'].get('text',''))
                    if e.get('type') in ('error','turn.failed'):errors.append(e.get('type'))
                except ValueError:pass
            success=completed.returncode==0 and final==['OK'] and any(e['status']==200 and e['path']=='/responses' and e.get('complete') for e in relay.events)
            result={'mode':'live' if args.live else 'mock','success':success,'model':model,'exit_code':completed.returncode,'timed_out':timed_out,'reply_is_OK':final==['OK'],'events':relay.events,'mock_received':received,'mock_item_types':item_types if not args.live else [],'original_config_unchanged':original['config.toml']==digest(auth_home/'config.toml'),'original_auth_unchanged':original['auth.json']==digest(auth_home/'auth.json'),'error_events':errors,'credential_copy_created':False,'cc_switch_compatibility':'not_in_scope'}
            # Raw CLI output is deliberately not persisted: upstream errors may echo credentials.
            if not args.live and not success:result['mock_diagnostics']=(completed.stdout+'\n'+completed.stderr).replace(token,'[synthetic-token]')[-6000:]
            output=Path(args.output);output.parent.mkdir(parents=True,exist_ok=True);output.write_text(json.dumps(result,ensure_ascii=False,indent=2))
            print(json.dumps(result,ensure_ascii=False,indent=2))
            return 0 if success else 1
        finally:
            relay.close()
            if mock:mock.shutdown();mock.server_close()

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--live',action='store_true');p.add_argument('--model');p.add_argument('--output',default='build/qa/codex-oauth-experiment.json');args=p.parse_args();raise SystemExit(run(args))

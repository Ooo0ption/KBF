"""Exercise the bundled interpreter and SciPy with developer Python removed from PATH."""
import json
import os
import subprocess
import uuid
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

root=Path(__file__).resolve().parent.parent
data=root/'build'/'qa'/('packaged-engine-'+str(uuid.uuid4()))
exe=root/'build'/'engine'/'modelmonitor-engine'/('modelmonitor-engine.exe' if os.name=='nt' else 'modelmonitor-engine')
env=dict(os.environ,PATH=os.path.join(os.environ['SystemRoot'],'System32') if os.name=='nt' else '/usr/bin:/bin',
         MODELMONITOR_TEST_HOME=str(data/'home'),PYTHONIOENCODING='utf-8')
env.pop('PYTHONHOME',None)
env.pop('PYTHONPATH',None)
proc=subprocess.Popen([str(exe),'--data',str(data),'--references',str(root/'resources'/'references')],
    stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf-8',env=env)
try:
    first=proc.stdout.readline()
    assert json.loads(first)['ready'],first
    def call(action,data):
        proc.stdin.write(json.dumps({'id':1,'action':action,'data':data})+'\n');proc.stdin.flush()
        line=proc.stdout.readline()
        if not line: raise RuntimeError(proc.stderr.read())
        r=json.loads(line);assert 'error' not in r,r;return r['result']
    state=call('bootstrap',{})
    assert len(state['references'])==len(list((root/'resources'/'references').glob('*.json')))
    ref=state['references'][0]
    payload=call('reference_export',{'reference':ref['id']})
    text='\n'.join(f'({i+1}) {p.get("cloze_consensus",p["value"])}' for i,p in enumerate(payload['probes']))
    context={'client':'QA','reasoning':'synthetic','context':'fresh','tools':'noTools'}
    data={'reference':ref['id'],'text':text,'environment':context,'trusted':True,'source_note':'synthetic packaged-engine fixture'}
    cal=call('manual_calibrate',data)
    report=call('manual',dict(data,calibration=cal['id']))
    assert report['metrics']['matching_rate']==1 and 'match' not in report,report
    asset=call('reference_export',{'reference':ref['id'],'bundle':True})
    assert asset['format']=='modelmonitor-reference-asset'
    assert asset['reference_id']==ref['id']
    assert asset['calibrations'][0]['environment']['mode']=='manual'
    call('reference_import',{'reference_data':asset})
    count=len(call('bootstrap',{})['calibrations'])
    call('reference_import',{'reference_data':asset})
    migrated=call('bootstrap',{})
    assert len(migrated['calibrations'])==count
    assert next(r for r in migrated['references'] if r['id']==ref['id'])['source']=='bundled'
    simple=call('manual',{'reference':ref['id'],'text':text,'input_profile':'paste-v1','calibration':cal['id']})
    assert simple['metrics'] is None and simple['status']=='needs_calibration'
    assert 'client' not in simple['environment'] and simple['connection'] is None
    current=call('manual',{'reference':ref['id'],'text':text,'input_profile':'paste-v2'})
    assert current['metrics']['matching_rate']==1 and current['calibration_source']=='reference-self-test'
    assert call('reanalyze',{'id':current['id']})['metrics']['matching_rate']==1
    # Exercise the packaged generation algorithm over real loopback HTTP.
    # Only the simulated model's replies are controlled, not generation/filtering.
    sys.path.insert(0,str(root/'engines'/'kbf'/'upstream'))
    from domains import DOMAINS
    domains=list(DOMAINS.items());generated_domains=[];values={};network_calls=[]
    audit_active=0;audit_peak=0;audit_lock=threading.Lock()
    class Model(BaseHTTPRequestHandler):
        def log_message(self,*_):pass
        def do_POST(self):
            global audit_active,audit_peak
            body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            if body['model']=='synthetic-audit':
                with audit_lock:audit_active+=1;audit_peak=max(audit_peak,audit_active)
                time.sleep(.05)
            network_calls.append(body['model']);user=body['messages'][-1]['content']
            if 'ONLY output the list, nothing else.' in user:
                domain,cfg=domains[len(generated_domains)];generated_domains.append(domain)
                base=2000 if cfg['value_range'][0]>=1900 else 20
                rows=[]
                for i in range(8):
                    name=f'synthetic_{domain}_{i}';values[name]=base+i;rows.append(f'{name} | {base+i}')
                answer='\n'.join(rows)
            else:
                pairs=re.findall(r'^\((\d+)\).*?(synthetic_[a-z_]+_\d+)',user,re.M)
                answer='\n'.join(f'({n}) {values[name]}' for n,name in pairs)
                if not answer:
                    answer='\n'.join(f'({n}) 10' for n in re.findall(r'^\((\d+)\)',user,re.M)) or 'OK'
            if body['model']=='synthetic-audit':
                with audit_lock:audit_active-=1
            self.send_response(200);self.send_header('Content-Type','application/json');self.end_headers()
            self.wfile.write(json.dumps({'choices':[{'message':{'content':answer}}],'usage':{'prompt_tokens':20,'completion_tokens':20}}).encode())
    server=ThreadingHTTPServer(('127.0.0.1',0),Model)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        options=dict(kind='generate',task_origin='maintenance',base_url=f'http://127.0.0.1:{server.server_port}',
            protocol='openai-chat',model='synthetic-generation',api_key='synthetic',request_limit=200,token_limit=1000000,
            purpose='baseline',source_note='Loopback verification, not real model evidence',generation_rounds=1,generation_quota=5,consent=True)
        options['confirmation']=call('estimate',options)['confirmation']
        task=call('start',options);deadline=time.monotonic()+45
        while time.monotonic()<deadline:
            task=next(t for t in call('bootstrap',{})['tasks'] if t['id']==task['id'])
            if task['status']!='running':break
            time.sleep(.05)
        assert task['status']=='complete',task
        assert task['connection_result']['state']=='usable'
        new=call('reference_export',{'reference':task['new_reference']})
        assert len(new['probes'])==120
        assert all(len(p['consensus_raw'])==3 for p in new['probes'])
        assert generated_domains==list(DOMAINS)
        numbered='\n'.join(f'({i+1}) {p["value"]}' for i,p in enumerate(new['probes']))
        assert call('manual',{'reference':task['new_reference'],'text':numbered,'input_profile':'paste-v2'})['metrics']['matching_rate']==1
        print(f'PACKAGED_GENERATION_PASS: actual algorithm, {len(network_calls)} loopback calls, 120 probes, three-config consensus, self-test, publication and local evaluation')
        audit=dict(kind='audit',task_origin='api',reference=task['new_reference'],base_url=options['base_url'],
            protocol='openai-chat',model='synthetic-audit',api_key='PACKAGED_ONLY_SECRET',request_limit=30,token_limit=1000000,consent=True)
        estimate=call('estimate',audit)
        assert estimate['minimum_requests']==15 and estimate['summary']['concurrency']==2,estimate
        audit['confirmation']=estimate['confirmation'];audited=call('start',audit);deadline=time.monotonic()+15
        while time.monotonic()<deadline:
            audited=next(t for t in call('bootstrap',{})['tasks'] if t['id']==audited['id'])
            if audited['status']!='running':break
            time.sleep(.05)
        assert audited['status']=='complete' and audited['done']==15,audited
        assert audit_peak==2,audit_peak
        result=next(r for r in call('bootstrap',{})['reports'] if r['id']==audited['report'])
        assert result['metrics']['error_rate']==0,result
        log=call('task_log_export',{'id':audited['id']})
        meta=[e for e in log['events'] if e['event']=='response_meta' and e.get('phase')=='audit']
        assert len(meta)==15 and all(e['batch_size']==8 and e['thinking_state']=='unknown' for e in meta),meta
        assert 'PACKAGED_ONLY_SECRET' not in json.dumps(log) and 'api_key' not in json.dumps(log),log
        print('PACKAGED_PARALLEL_PASS: 15 same-domain batches, peak 2, correctly aligned answers, response metadata, no model calls')

    finally:
        server.shutdown();server.server_close()
    call('shutdown',{})
    proc.wait(timeout=15)
    assert proc.returncode==0
    print('PACKAGED_ENGINE_PASS: standalone launch, bundled references, calibration, SciPy scoring, legacy asset migration, legacy boundary and current paste comparison; PATH excludes developer Python')
finally:
    if proc.poll() is None:proc.kill()

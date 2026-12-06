"""Explicit, bounded official DeepSeek audit. Credentials arrive on stdin only.

This script never generates references or edits a real client's configuration.
The caller supplies a single JSON line with api_key and an output directory.
"""
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT/'engines/kbf'))
from service import App

print('WAITING_FOR_PRIVATE_INPUT',flush=True)
incoming=json.loads(sys.stdin.readline())
folder=Path(incoming['output'])
app=App(folder,ROOT/'resources/references',home=folder/'isolated-home')
try:
    ref=next(r for r in app.store.catalog() if 'deepseek-v4.1-flash' in r['model'].lower())
    limit=min(60000,int(incoming.get('token_limit',60000)))
    data=dict(reference=ref['id'],kind='audit',base_url='https://api.deepseek.com',
        api_key=incoming.pop('api_key'),model='deepseek-flash',protocol='openai-chat',
        request_limit=60,token_limit=limit,input_price=.3,output_price=1.2,consent=True)
    estimate=app.estimate(data)
    data['confirmation']=estimate['confirmation']
    print(json.dumps({'reference':ref['model'],'reference_date':ref['date'],'probes':ref['count'],
        'requests_cap':60,'reserved_tokens_cap':limit,'price_ceiling_usd':estimate['estimated_ceiling_usd']}),flush=True)
    task=app.start(data)
    deadline=time.monotonic()+1200
    previous=None
    while True:
        current=app.store.get('task',task['id'])
        status=(current['status'],current.get('phase'),current['done'])
        if status!=previous:
            print(json.dumps({'status':status[0],'phase':status[1],'done':status[2],
                'total':current['total'],'usage':current.get('usage')}),flush=True)
            previous=status
        if current['status']!='running':break
        if time.monotonic()>deadline:
            app.dispatch('cancel',{'id':task['id']})
        time.sleep(.3)
    report=app.store.get('report',current['report']) if current.get('report') else None
    evidence={'task':current,'report':report,'reference_date':ref['date'],
        'pricing_source':'https://api-docs.deepseek.com/quick_start/pricing/',
        'price_basis':'peak USD input=0.3, output=1.2 per million; estimate, not bill',
        'limitation':'Published reference predates current model revision; not identity authentication.'}
    (folder/'public-result.json').write_text(json.dumps(evidence,ensure_ascii=False,indent=2),'utf-8')
    print('LIVE_AUDIT_RESULT',json.dumps({'status':current['status'],'match':report.get('match') if report else None,
        'valid':report.get('valid') if report else None,'total':ref['count'],'usage':current['usage']}),flush=True)
finally:
    app.close()

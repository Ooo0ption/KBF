"""Two explicit, 1-request protocol checks on official DeepSeek; stdin key only."""
import json
import sys
import time
from pathlib import Path

ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT/'engines/kbf'))
from service import App

incoming=json.loads(sys.stdin.readline())
folder=Path(incoming['output'])
app=App(folder,ROOT/'resources/references',home=folder/'isolated-home')
results=[]
try:
    rid=next(iter(app.store.refs))
    for protocol,base in [('openai-responses','https://api.deepseek.com'),('anthropic-messages','https://api.deepseek.com/anthropic')]:
        data=dict(reference=rid,kind='check',base_url=base,api_key=incoming['api_key'],model='deepseek-flash',
            protocol=protocol,request_limit=1,token_limit=1000,consent=True,input_price=.3,output_price=1.2)
        data['confirmation']=app.estimate(data)['confirmation']
        task=app.start(data)
        while True:
            task=app.store.get('task',task['id'])
            if task['status']!='running':break
            time.sleep(.1)
        results.append({'protocol':protocol,'status':task['status'],'usage':task['usage']})
        print(json.dumps(results[-1]),flush=True)
        time.sleep(.05)
    (folder/'protocol-results.json').write_text(json.dumps(results,indent=2),'utf-8')
finally:app.close()

import sys,json,tempfile,subprocess,os,uuid
from pathlib import Path
ROOT=Path(__file__).resolve().parent.parent
os.chdir(ROOT)
sys.path.insert(0,str(ROOT/'engines/kbf'))
from service import App
from diagnostics import TaskLog
with tempfile.TemporaryDirectory(prefix='mm-settings-') as tmp:
 root=Path(tmp);app=App(root/'data',root/'refs',root/'home');identifier=str(uuid.uuid4())
 app.store.put('task',{'id':identifier,'created':'2026-12-03T00:00:00Z','status':'numbering_conflict','kind':'audit','connection':{'declared_model':'synthetic-model'},'usage':None,'timing':{'elapsed_ms':1234}})
 TaskLog(app.store.root,identifier).emit('answer_validation',reason='duplicate_numbers',batch=2)
 app.close();app.store.db.close()
 exe=Path('build/package/mac-arm64/ModelMonitor.app/Contents/Resources/engine/modelmonitor-engine').resolve()
 proc=subprocess.Popen([str(exe),'--data',str(root/'data'),'--references',str(root/'refs')],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,env={**os.environ,'MODELMONITOR_TEST_HOME':str(root/'home')})
 try:
  assert json.loads(proc.stdout.readline())['ready']
  def call(action,data={}):
   proc.stdin.write(json.dumps({'id':1,'action':action,'data':data})+'\n');proc.stdin.flush();resp=json.loads(proc.stdout.readline());assert 'error' not in resp,resp;return resp['result']
  assert len(call('settings_logs'))==1
  assert call('settings_log',{'id':identifier})['events'][0]['reason']=='duplicate_numbers'
  assert call('history_export')['count']==1
  assert 'synthetic-model' in call('history_export',{'format':'csv'})['content']
  assert call('logs_export')['logs'][0]['available']
  call('shutdown');proc.wait(timeout=15)
  print('PASS packaged settings: log listing/details, JSON/CSV history and log export; no model calls')
 finally:
  if proc.poll() is None:proc.kill()

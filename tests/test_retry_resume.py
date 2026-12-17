"""Deterministic fault injection; no external network or real credentials."""
import json, re, tempfile, time, unittest, sys
from pathlib import Path
from unittest.mock import patch
import requests
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'engines/kbf'))
from service import App, batches, LOCAL
from core import environment, kbf

class Response:
    def __init__(self, n=100, status=200, text=None):
        self.status_code=status; self.content=b'fixture'
        self.payload={'choices':[{'message':{'content':text if text is not None else '\n'.join(f'({i+1}) 10' for i in range(n))}}], 'usage':{'prompt_tokens':20,'completion_tokens':20}}
    def json(self): return self.payload
    def close(self): pass

class Session:
    def __init__(self, owner): self.owner=owner
    def post(self, url, **kwargs):
        data=kwargs['json']; self.owner.calls.append(data)
        if self.owner.effects:
            effect=self.owner.effects.pop(0)
            if isinstance(effect,Exception): raise effect
            if isinstance(effect,int): return Response(status=effect)
        user=data['messages'][-1]['content']
        return Response(len(re.findall(r'^\(\d+\) ',user,re.M)))
    def close(self): pass

class RetryResumeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.app=App(self.root/'data',self.root/'bundled',self.root/'home',codec=lambda b,**kw:b)
        self.ref={'reference_model':'fixture','probes':[{'domain':'physics','name':f'item-{i}','value':10} for i in range(205)]}
        self.rid=self.app.store.import_reference(self.ref)
        self.app.store.calibrate(self.rid,[10]*205,environment('api'),'fixture')
        self.data=dict(kind='audit',reference=self.rid,protocol='openai-chat',model='fixture',api_key='synthetic-key',base_url='https://fixture.invalid/v1',request_limit=30,token_limit=1000000,consent=True,task_origin='api')
        self.calls=[];self.effects=[]
        self.session=patch('service.requests.Session',side_effect=lambda:Session(self));self.session.start()
        self.strategy=patch.object(self.app,'strategy',return_value='chat_none');self.strategy.start()
        self.sleep=patch.object(kbf.time,'sleep');self.sleep.start()
        original_priced=self.app.priced
        self.priced=patch.object(self.app,'priced',side_effect=lambda d:dict(original_priced(d),concurrency=1));self.priced.start()
    def tearDown(self):
        self.app.close();self.app.store.db.close();self.strategy.stop();self.session.stop();self.sleep.stop();self.priced.stop();self.tmp.cleanup()
    def finish(self, data=None):
        data=data or self.data
        e=self.app.estimate(data)
        task=self.app.start({**data,'confirmation':e['confirmation']})
        until=time.monotonic()+5
        while self.app.worker_lock.locked() and time.monotonic()<until:time.sleep(.005)
        self.assertFalse(self.app.worker_lock.locked())
        return self.app.store.get('task',task['id'])
    def test_standard_batches_preserve_indices_and_keep_domains_separate(self):
        probes=self.ref['probes'][:]
        probes[50]={**probes[50],'domain':'chemistry_bp'}
        groups=batches(probes)
        self.assertTrue(all(len(g)<=10 and len({p['domain'] for _,p in g})==1 for g in groups))
        self.assertEqual(sorted(i for g in groups for i,_ in g),list(range(205)))
        task=self.finish();self.assertEqual(task['status'],'complete',task)
        self.assertEqual(task['usage']['requests'],21);self.assertEqual(task['done'],21)
        self.assertEqual([x['max_tokens'] for x in self.calls],[900]*20+[450])
        report=self.app.public_report(self.app.store.get('report',task['report']))
        self.assertEqual(report['metrics']['error_rate'],0)
        self.assertEqual(report['environment']['layout'],'domain-batch-10-v1')
    def test_network_and_503_recover_without_rerunning_completed_batch(self):
        self.effects=[None,requests.ConnectionError('synthetic'),503]
        task=self.finish();self.assertEqual(task['status'],'complete',task)
        self.assertEqual(task['usage']['requests'],23)
        names=[re.findall(r'item-\d+',x['messages'][-1]['content'])[0] for x in self.calls]
        self.assertEqual(names,['item-0','item-10','item-10','item-10']+[f'item-{i}' for i in range(20,205,10)])
        events=[json.loads(s) for s in (self.root/'data/logs'/f"task-{task['id']}.jsonl").read_text().splitlines()]
        self.assertEqual(sum(x['event']=='batch_retry' for x in events),2)
        self.assertNotIn('synthetic-key',json.dumps(events))
    def test_auth_failure_is_not_retried(self):
        self.effects=[401]
        task=self.finish();self.assertEqual(task['status'],'authentication_failed')
        self.assertEqual(len(self.calls),1);self.assertFalse(self.app.public_task(task)['resumable'])
    def test_resume_after_disconnect_skips_checkpoint_and_counts_old_usage(self):
        self.effects=[None]+[requests.Timeout('fixture')]*3
        first=self.finish();self.assertEqual(first['status'],'connection_failed')
        self.assertEqual(first['done'],1);self.assertEqual(first['usage']['requests'],4)
        checkpoint=self.app.store.get('partial',first['id']);self.assertEqual(len(checkpoint['completed']),10)
        self.assertTrue(self.app.public_task(first)['resumable'])
        self.calls=[]
        resumed=self.finish({**self.data,'resume_from':first['id']})
        self.assertEqual(resumed['status'],'complete',resumed)
        self.assertEqual(resumed['done'],21);self.assertEqual(resumed['usage']['requests'],24)
        self.assertTrue(resumed['usage']['unknown_usage'])
        self.assertEqual(len(self.calls),20)
        self.assertNotIn('item-0\n',self.calls[0]['messages'][-1]['content'])
        old=self.app.store.get('task',first['id']);self.assertEqual(old['resumed_by'],resumed['id'])
        with self.assertRaisesRegex(ValueError,'resume_changed'):
            self.app.estimate({**self.data,'resume_from':first['id']})
        exported=self.app.dispatch('history_export',{'format':'json','range':'all','include_failed':True})
        self.assertNotIn('synthetic-key',json.dumps(exported))
    def test_resume_rejects_different_connection_model_reference_and_calibration(self):
        self.effects=[requests.Timeout('fixture')]*3;first=self.finish()
        for key,value in [('model','other'),('base_url','https://other.invalid/v1'),('api_key','other'),('reference','other'),('calibration','other')]:
            with self.subTest(key=key),self.assertRaisesRegex(ValueError,'resume_changed'):
                self.app.estimate({**self.data,'resume_from':first['id'],key:value})
        self.assertNotIn('resume_binding',self.app.public_task(first))
    def test_restart_marks_running_interrupted_then_resumes(self):
        self.effects=[None]+[requests.Timeout('fixture')]*3;first=self.finish()
        first['status']='running';self.app.store.put('task',first)
        self.app.close();self.app.store.db.close();self.strategy.stop()
        self.app=App(self.root/'data',self.root/'bundled',self.root/'home',codec=lambda b,**kw:b)
        self.strategy=patch.object(self.app,'strategy',return_value='chat_none');self.strategy.start()
        self.priced.stop();original_priced=self.app.priced
        self.priced=patch.object(self.app,'priced',side_effect=lambda d:dict(original_priced(d),concurrency=1));self.priced.start()
        interrupted=self.app.store.get('task',first['id']);self.assertEqual(interrupted['status'],'interrupted')
        self.calls=[];task=self.finish({**self.data,'resume_from':first['id']})
        self.assertEqual(task['status'],'complete',task);self.assertEqual(len(self.calls),20)
    def test_refresh_does_not_send_requests(self):
        self.app.dispatch('bootstrap',{});self.app.dispatch('bootstrap',{})
        self.assertEqual(self.calls,[])
    def test_default_budgets_and_explicit_overrides(self):
        from service import Usage
        self.assertEqual(Usage({}).limit_tokens,500000)
        self.assertEqual(Usage({'transport':'codex-account'}).limit_tokens,1000000)
        self.assertEqual(Usage({'token_limit':12345}).limit_tokens,12345)
        self.assertEqual(Usage({}).limit_requests,100)
    def test_old_token_budget_can_resume_with_new_default(self):
        original=Session.post
        def expensive(session,url,**kwargs):
            response=original(session,url,**kwargs)
            response.payload['usage']={'prompt_tokens':6000,'completion_tokens':10}
            return response
        with patch.object(Session,'post',new=expensive):
            first=self.finish({**self.data,'token_limit':100000})
            self.assertEqual(first['status'],'budget_exhausted');self.assertGreater(first['done'],0);self.assertLess(first['done'],21)
            old_calls=len(self.calls);self.calls=[]
            resumed={**self.data,'resume_from':first['id']};resumed.pop('token_limit')
            task=self.finish(resumed)
        self.assertEqual(task['status'],'complete',task)
        self.assertEqual(task['usage']['token_limit'],500000)
        self.assertEqual(len(self.calls),21-first['done'])
        self.assertEqual(task['usage']['requests'],old_calls+len(self.calls))
        self.assertGreater(task['usage']['reported_tokens'],100000)
    def test_retries_obey_budget(self):
        self.effects=[429]*3
        task=self.finish({**self.data,'request_limit':2})
        self.assertEqual(task['status'],'budget_exhausted');self.assertEqual(len(self.calls),2)
    def test_cancel_interrupts_backoff(self):
        from service import retry_wait, Usage, TaskStop, TracedTime
        self.sleep.stop()
        usage=Usage(self.data);usage.cancel.set();LOCAL.usage=usage;LOCAL.progress=None;LOCAL.diagnostics=None
        try:
            with self.assertRaises(TaskStop):retry_wait('connection_failed',0)
        finally:LOCAL.usage=None
    def test_preflight_stays_small_and_estimate_scales_by_probe_count(self):
        prep=self.finish({**self.data,'kind':'check','preflight':True})
        self.assertEqual(prep['status'],'complete',prep);self.assertEqual(prep['sample_probe_count'],10)
        e=self.app.estimate({**self.data,'preparation_id':prep['id']})
        self.assertEqual(e['minimum_requests'],21)
        self.assertEqual(e['projected_audit_tokens'],840)
        self.assertEqual(self.calls[0]['max_tokens'],900)

if __name__=='__main__':unittest.main()

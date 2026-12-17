"""Forecasts are advisory. Only explicit user limits can stop a full audit."""
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'engines/kbf'))
from audit_budget import audit_estimate
from core import environment
from service import App, Usage, TaskStop


class EstimateTests(unittest.TestCase):
    def test_last_three_after_legacy_pause(self):
        legacy = dict(sample_input=280, sample_output=84, limit_tokens=25116, used_tokens=24629,
                      peak_input=521, limit_cost=96600000000, used_cost=81674000000)
        e = audit_estimate(None, {'usage': {'audit_budget':legacy}}, 1, 3, (2, 10))
        self.assertEqual(e['tokens'], 306)
        self.assertAlmostEqual(e['cost'], .00082)
        u = Usage({'kind':'audit', '_audit_budget':legacy})
        for key in ('max_tokens','max_output_tokens','max_completion_tokens'):
            body = {key:270, 'messages':[{'content':'x'*733}]}
            u.admit(body)
            self.assertEqual(body[key], 270)
            u.record({'usage':{'input_tokens':521, 'output_tokens':84}})
        self.assertEqual(u.requests,3)
        self.assertEqual(u.reported,1815)

    def test_legacy_forecast_is_never_a_gate_even_if_empty_or_unpriced(self):
        for priced in (False, True):
            u = Usage({'_audit_budget':dict(priced=priced,limit_cost=0,limit_tokens=0)})
            for _ in range(105):
                body={'max_tokens':900}
                u.admit(body)
                self.assertEqual(body['max_tokens'],900)
                u.record({'usage':dict(input_tokens=10000,output_tokens=70)})
            self.assertEqual(u.requests,105)
            self.assertEqual(u.reported,105*10070)

    def test_inflight_work_does_not_wait_for_an_estimate(self):
        u=Usage({'_audit_budget':{'limit_tokens':1}})
        first=u.admit({'max_tokens':900})
        done=threading.Event()
        def peer():
            u.admit({'max_tokens':900})
            u.record({'usage':dict(input_tokens=300,output_tokens=50)})
            done.set()
        t=threading.Thread(target=peer,daemon=True)
        t.start()
        self.assertTrue(done.wait(2))
        u.record({'usage':dict(input_tokens=400,output_tokens=20)},admission=first)
        t.join(2)
        self.assertEqual(u.reported,770)
        self.assertEqual(u.estimated,770)

    def test_user_limits_still_apply_to_unmetered_usage(self):
        u=Usage({'request_limit':1})
        u.admit({'max_tokens':900})
        u.record({})
        self.assertIsNone(u.public({'input_price':2,'output_price':10})['estimated_cost'])
        with self.assertRaisesRegex(TaskStop,'budget_exhausted'):
            u.admit({'max_tokens':90})
        u=Usage({'token_limit':10})
        with self.assertRaisesRegex(TaskStop,'budget_exhausted'):
            u.admit({'max_tokens':90})

    def test_missing_estimate_and_malformed_totals_are_unknown(self):
        self.assertIsNone(audit_estimate(None,None,10,100,[1,2]))
        for total in (None,1,1001):
            sample=dict(input_tokens=100,output_tokens=20,reported_tokens=total,unknown_usage=False)
            self.assertIsNone(audit_estimate({'sample_usage':sample},None,10,100,[1,2]))

    def test_price_changes_recalculate_remaining_work_without_repricing_a_limit(self):
        prev={'confirmed_settings':dict(audit_estimate=dict(sample_input=50,sample_output=20,sample_size=10))}
        self.assertAlmostEqual(audit_estimate(None,prev,1,10,(2,10))['cost'],.0003)
        self.assertAlmostEqual(audit_estimate(None,prev,1,10,(2,20))['cost'],.0005)
        self.assertIsNone(audit_estimate(None,prev,1,10,(2,None))['cost'])


class BudgetFlowTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root=Path(folder.name)
        self.app=App(root/'data',root/'refs',root/'home',codec=lambda b,**kw:b)
        self.addCleanup(self.app.store.db.close)
        self.addCleanup(self.app.close)
        self.app.prices.snapshot={'fetched_at':'2026-12-15','models':{'test/model':{'prompt':'0.000004','completion':'0.000020'}}}
        self.rid=self.app.store.import_reference({'reference_model':'test/model',
            'probes':[{'domain':'physics','name':f'item-{i:02d}','value':10} for i in range(20)]})
        self.app.store.calibrate(self.rid,[10]*20,environment('api',{'protocol':'anthropic-messages'}),'fixture')
        self.opts=dict(reference=self.rid,kind='audit',base_url='https://fixture.invalid',model='test/model',
                       protocol='anthropic-messages',api_key='synthetic',request_limit=100,token_limit=500000,task_origin='api')
        self.bodies=[]
        self.caps=[]
        self.replies=[]
        owner=self
        class Session:
            def post(self,url,**kwargs):
                owner.bodies.append(kwargs['json'])
                owner.caps.append(kwargs['json']['max_tokens'])
                return owner.replies.pop(0)
            def close(self):pass
        post=patch('service.requests.Session',Session)
        post.start()
        self.addCleanup(post.stop)

    def response(self, text=None, output=20, thinking=False, stop='end_turn'):
        class Reply:
            status_code=200
            content=b'fixture'
            def close(self):pass
            def json(self):
                return {'content':([{'type':'thinking'}] if thinking else [])+[{'type':'text','text':text if text is not None
                     else '\n'.join(f'({i+1}) 10' for i in range(10))}],
                     'stop_reason':stop,'usage':{'input_tokens':100,'output_tokens':output} if output is not None else {}}
        return Reply()

    def run_task(self,**overrides):
        d={**self.opts,**overrides}
        e=self.app.estimate(d)
        task=self.app.start({**d,'consent':True,'confirmation':e['confirmation']})
        deadline=time.monotonic()+12
        while self.app.worker_lock.locked() and time.monotonic()<deadline:time.sleep(.01)
        self.assertFalse(self.app.worker_lock.locked())
        return self.app.store.get('task',task['id'])

    def prepare(self):
        return self.run_task(kind='check',preflight=True)

    def test_paid_format_retry_can_exceed_forecast(self):
        self.replies=[self.response(),self.response('(1) 10\n(1) 11'),self.response(),self.response()]
        prep=self.prepare()
        task=self.run_task(preparation_id=prep['id'])
        self.assertEqual(self.caps,[900]*4)
        self.assertEqual(task['status'],'complete')
        self.assertEqual(task['usage']['requests'],4)
        self.assertEqual(task['usage']['estimated_cost'],.0032)
        self.assertEqual(task['confirmed_settings']['audit_estimate']['cost'],.0016)
        self.assertFalse(self.app.public_task(task)['resumable'])

    def test_missing_sample_is_unknown_and_does_not_block(self):
        self.replies=[self.response(output=None),self.response(),self.response()]
        prep=self.prepare()
        e=self.app.estimate({**self.opts,'preparation_id':prep['id']})
        self.assertTrue(e['budget_sufficient'])
        self.assertIsNone(e['projected_audit_tokens'])
        self.assertIsNone(e['pause_reason'])
        task=self.run_task(preparation_id=prep['id'])
        self.assertEqual(task['status'],'complete')
        self.assertIsNone(task['usage']['estimated_cost'])
        self.assertEqual(self.caps,[900]*3)

    def test_old_forecast_pause_resumes_only_unfinished_batch(self):
        self.opts.update(task_origin='local')
        task=self.run_task_with_partial_checkpoint()
        for status in ('forecast_limit','forecast_unknown','forecast_changed'):
            self.assertTrue(self.app.public_task(dict(task,status=status))['resumable'])
        self.replies=[self.response(output=100)]
        resumed=self.run_task(resume_from=task['id'])
        self.assertEqual(resumed['status'],'complete',resumed)
        self.assertEqual(resumed['done'],2)
        self.assertEqual(resumed['usage']['requests'],3)
        self.assertEqual(self.caps,[900,900])
        self.assertIn('item-10',self.bodies[-1]['messages'][-1]['content'])
        self.assertNotIn('item-00',self.bodies[-1]['messages'][-1]['content'])
        self.assertEqual(self.app.store.get('partial',resumed['id'])['values'][:10],[11]*10)
        self.assertFalse(self.app.public_task(self.app.store.get('task',task['id']))['resumable'])
        with self.assertRaisesRegex(ValueError,'resume_changed'):
            self.run_task(resume_from=task['id'])

    def run_task_with_partial_checkpoint(self):
        self.replies=[self.response()]
        pre=self.prepare()
        plan=dict(limit_tokens=100,used_tokens=100,limit_cost=1,used_cost=1,sample_input=100,sample_output=20)
        task=dict(pre,id='old-test',status='forecast_limit',kind='audit',preflight=False,
                  resume_binding=pre['preparation_binding'],done=1,total=2,
                  confirmed_settings=dict(pre['confirmed_settings'],kind='audit',audit_budget=plan),
                  usage=dict(pre['usage'],requests=2,audit_budget=plan))
        self.app.store.put('task',task)
        self.app.store.put('partial',dict(id=task['id'],values=[11]*10+[None]*10,completed=list(range(10))))
        return task

    def test_malformed_sample_does_not_multiply_retry_cost(self):
        self.replies=[self.response('(1) 10\n(1) 11'),self.response()]
        prep=self.prepare()
        e=self.app.estimate({**self.opts,'preparation_id':prep['id']})
        self.assertEqual(self.caps,[900,880])
        self.assertEqual(e['preparation_cost'],.0016)
        self.assertEqual(e['projected_audit_cost'],.0016)

    def test_ignored_off_switch_uses_only_remaining_allowance_for_low(self):
        self.replies=[self.response(output=500,thinking=True),self.response(output=300,thinking=True)]
        t=self.prepare()
        self.assertEqual(self.caps,[900,400])
        self.assertEqual(t['status'],'complete')
        self.assertEqual(t['usage']['output_tokens'],800)
        self.assertEqual(t['sample_usage']['output_tokens'],300)
        self.assertEqual(t['thinking_strategy'],'adaptive_low')
        self.assertEqual(t['thinking_evidence'],'detected')
        self.assertEqual(self.bodies[0]['thinking'],{'type':'disabled'})
        self.assertEqual(self.bodies[1]['output_config'],{'effort':'low'})

    def test_opus_55_skips_disabled_and_keeps_low_across_audit(self):
        self.opts.update(model='claude-opus-5-5', task_origin='local')
        self.replies=[self.response(output=n,thinking=True) for n in (223,200,246)]
        prep=self.prepare()
        self.assertEqual(prep['status'],'complete',prep)
        self.assertEqual(prep['usage']['requests'],1)
        self.assertEqual(self.app.public_task(prep)['requested_effort'],'low')
        task=self.run_task(preparation_id=prep['id'])
        self.assertEqual(task['status'],'complete',task)
        self.assertEqual(task['thinking_evidence'],'detected')
        self.assertEqual(task['usage']['requests'],3)
        self.assertEqual(self.caps,[900]*3)
        self.assertEqual(self.caps[0],900)
        for body in self.bodies:
            self.assertEqual(body['thinking'],{'type':'adaptive'})
            self.assertEqual(body['output_config'],{'effort':'low'})
            self.assertNotIn('temperature',body)
        log=self.app.dispatch('task_log_export',{'id':task['id']})
        self.assertEqual(log['task']['thinking_strategy'],'adaptive_low')
        self.assertEqual(log['task']['thinking_evidence'],'detected')

    def test_low_resume_does_not_reprobe_or_use_sample_as_cap(self):
        self.opts.update(model='anthropic/claude-opus-5.5')
        self.replies=[self.response(thinking=True), self.response('(',thinking=True,stop='max_tokens'),self.response(thinking=True)]
        prep=self.prepare()
        t=self.run_task(preparation_id=prep['id'])
        self.assertEqual(t['status'],'thinking_limit')
        pending=2-t['done']
        self.replies=[self.response(output=142,thinking=True) for _ in range(pending)]
        start=len(self.caps)
        resumed=self.run_task(resume_from=t['id'])
        self.assertEqual(resumed['status'],'complete')
        self.assertEqual(self.caps[start:],[900]*pending)
        self.assertTrue(all(b['output_config']=={'effort':'low'} for b in self.bodies))

    def test_unsupported_low_never_tries_bare(self):
        bad=self.response(output=None)
        bad.status_code=400
        self.replies=[self.response(thinking=True),bad,bad]
        task=self.prepare()
        self.assertEqual(task['status'],'thinking_unavailable')
        self.assertEqual(len(self.caps),3)
        self.assertNotIn('sample_usage',task)
        self.assertTrue(all(b['output_config']=={'effort':'low'} for b in self.bodies[1:]))

    def test_unmetered_reasoning_does_not_fund_a_retry(self):
        self.opts.update(model='claude-opus-5-5')
        self.replies=[self.response(thinking=True,output=None)]
        self.assertEqual(self.prepare()['status'],'forecast_unknown')
        self.assertEqual(self.caps,[900])

    def test_low_does_not_accept_truncation_or_a_partial_pricing_sample(self):
        self.opts.update(model='claude-opus-5-5')
        self.replies=[self.response(thinking=True,stop='max_tokens',output=900)]
        self.assertEqual(self.prepare()['status'],'thinking_limit')
        self.assertEqual(self.caps,[900])
        self.replies=[self.response('\n'.join(f'({i+1}) 10' for i in range(7)),thinking=True)]*2
        t=self.prepare()
        self.assertEqual(t['status'],'calibration_insufficient')
        self.assertNotIn('sample_usage',t)
        self.assertEqual(self.caps,[900,900,880])

    def test_truncation_pauses_but_changed_price_can_resume_without_higher_user_limit(self):
        self.replies=[self.response(),self.response('(',thinking=True,stop='max_tokens'),self.response()]
        prep=self.prepare()
        first=self.run_task(preparation_id=prep['id'])
        self.assertEqual(first['status'],'thinking_limit')
        self.assertTrue(self.app.public_task(first)['resumable'])
        d={**self.opts,'resume_from':first['id']}
        remaining=2-first['done']
        quote=self.app.estimate(d)
        self.assertAlmostEqual(quote['projected_audit_cost'],.0008*remaining)
        self.assertEqual(quote['projected_audit_tokens'],120*remaining)
        with self.assertRaisesRegex(ValueError,'resume_changed'):
            self.app.estimate({**d,'token_limit':1000000})
        self.app.prices.snapshot['models']['test/model']['completion']='0.000010'
        self.assertIsNone(self.app.estimate(d)['pause_reason'])
        self.replies=[self.response() for _ in range(remaining)]
        second=self.run_task(resume_from=first['id'],audit_budget={'limit_tokens':0})
        self.assertEqual(second['status'],'complete')
        self.assertTrue(all(n==900 for n in self.caps))

    def test_missing_usage_in_audit_does_not_halt_peer(self):
        self.replies=[self.response(),self.response(output=None),self.response()]
        prep=self.prepare()
        task=self.run_task(preparation_id=prep['id'])
        self.assertEqual(task['status'],'complete')
        self.assertEqual(self.caps,[900]*3)
        self.assertTrue(task['usage']['unknown_usage'])
        self.assertIsNone(task['usage']['estimated_cost'])

if __name__=='__main__':
    unittest.main()

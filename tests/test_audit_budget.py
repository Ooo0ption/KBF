"""The displayed audit allowance must survive concurrency, retries and resume."""
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'engines/kbf'))
from audit_budget import make_budget, remaining
from core import environment
from service import App, Usage, TaskStop


def plan(n=2, *, inputs=100, outputs=20, prices=(4,20)):
    return make_budget(dict(unknown_usage=False, input_tokens=inputs, output_tokens=outputs,
                            reported_tokens=inputs+outputs), n, prices)


def meter(usage, inp, out, admission=None):
    usage.record({'usage':{'input_tokens':inp,'output_tokens':out}},admission=admission)


class BudgetTests(unittest.TestCase):
    def test_cost_limits_output_before_the_token_cap(self):
        u = Usage({'_audit_budget':plan()})
        request = {'max_tokens':900}
        u.admit(request)
        self.assertEqual(request['max_tokens'],60)  # 2 x $0.0008 minus 100 input tokens
        self.assertGreater(remaining(u.forecast.plan)[0],0)
        self.assertEqual(remaining(u.forecast.plan)[1],0)
        meter(u,100,20)
        request = {'max_output_tokens':900}
        u.admit(request)
        self.assertEqual(request['max_output_tokens'],20)
        meter(u,100,20)
        self.assertEqual(remaining(u.forecast.plan),(0,0))
        with self.assertRaisesRegex(TaskStop,'forecast_limit'):
            u.admit({'max_tokens':900})
        self.assertEqual(u.requests,2)

    def test_longer_prompt_is_budgeted_before_sending(self):
        for key in ('messages', 'input'):
            u=Usage({'_audit_budget':dict(plan(),sample_prompt_bytes=30)})
            with self.assertRaisesRegex(TaskStop,'forecast_limit'):
                u.admit({key:[{'role':'user','content':'长'*60}], 'max_tokens':90})
            self.assertEqual(u.requests,0)
            self.assertEqual(remaining(u.forecast.plan),(240,.0016))

    def test_token_only_plan_works_without_implying_free_usage(self):
        u=Usage({'_audit_budget':plan(1,prices=(None,None))})
        request={'max_tokens':90}
        u.admit(request)
        self.assertEqual(request['max_tokens'],20)
        self.assertEqual(remaining(u.forecast.plan),(0,None))

    def test_unknown_usage_keeps_reservation_and_freezes_new_calls(self):
        u=Usage({'_audit_budget':plan(20)})
        u.admit({'max_tokens':90})
        held=remaining(u.forecast.plan)
        u.record({})
        self.assertEqual(remaining(u.forecast.plan),held)
        with self.assertRaisesRegex(TaskStop,'forecast_unknown'):u.admit({'max_tokens':90})

    def test_inflight_reservations_survive_interruption(self):
        u=Usage({'_audit_budget':plan(1)})
        u.admit({'max_tokens':90})
        saved=u.public({})['audit_budget']
        resumed=Usage({'_audit_budget':saved})
        with self.assertRaisesRegex(TaskStop,'forecast_limit'):resumed.admit({'max_tokens':90})
        self.assertEqual(resumed.requests,0)

    def test_parallel_peer_waits_for_settlement(self):
        u=Usage({'_audit_budget':plan()})
        first=u.admit({'max_tokens':900})
        started,done=threading.Event(),threading.Event()
        request={'max_tokens':900}
        def peer():
            started.set()
            u.admit(request)
            meter(u,100,20)
            done.set()
        t=threading.Thread(target=peer,daemon=True)
        t.start()
        self.assertTrue(started.wait(1))
        self.assertFalse(done.wait(.05))
        self.assertEqual(u.requests,1)
        meter(u,100,20,first)
        t.join(2)
        self.assertTrue(done.is_set())
        self.assertEqual(request['max_tokens'],20)
        self.assertEqual(remaining(u.forecast.plan),(0,0))

    def test_unexpected_provider_overrun_is_counted_and_stops_further_calls(self):
        u=Usage({'_audit_budget':plan(1)})
        u.admit({'max_tokens':90})
        meter(u,100,92)
        self.assertEqual(u.reported,192)
        with self.assertRaisesRegex(TaskStop,'forecast_limit'):u.check_forecast()
        with self.assertRaisesRegex(TaskStop,'forecast_limit'):u.admit({'max_tokens':90})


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
        deadline=time.monotonic()+4
        while self.app.worker_lock.locked() and time.monotonic()<deadline:time.sleep(.01)
        self.assertFalse(self.app.worker_lock.locked())
        return self.app.store.get('task',task['id'])

    def prepare(self):
        return self.run_task(kind='check',preflight=True)

    def test_paid_format_retry_consumes_quote_and_cannot_expand_it(self):
        self.replies=[self.response(),self.response('(1) 10\n(1) 11'),self.response()]
        prep=self.prepare()
        task=self.run_task(preparation_id=prep['id'])
        self.assertEqual(self.caps,[900,60,20])
        self.assertEqual(task['status'],'forecast_limit')
        self.assertEqual(task['usage']['requests'],3)
        self.assertEqual(task['usage']['estimated_cost'],.0024)
        self.assertEqual(remaining(task['usage']['audit_budget']),(0,0))
        self.assertFalse(self.app.public_task(task)['resumable'])

    def test_missing_sample_stops_before_audit(self):
        self.replies=[self.response(output=None)]
        prep=self.prepare()
        d={**self.opts,'preparation_id':prep['id']}
        e=self.app.estimate(d)
        self.assertFalse(e['budget_sufficient'])
        self.assertEqual(e['pause_reason'],'forecast_unknown')
        with self.assertRaisesRegex(ValueError,'forecast_unknown'):
            self.run_task(preparation_id=prep['id'])
        self.assertEqual(self.caps,[900])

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
        self.assertEqual(remaining(task['usage']['audit_budget'])[0],0)
        self.assertEqual(self.caps[0],900)
        for body in self.bodies:
            self.assertEqual(body['thinking'],{'type':'adaptive'})
            self.assertEqual(body['output_config'],{'effort':'low'})
            self.assertNotIn('temperature',body)
        log=self.app.dispatch('task_log_export',{'id':task['id']})
        self.assertEqual(log['task']['thinking_strategy'],'adaptive_low')
        self.assertEqual(log['task']['thinking_evidence'],'detected')

    def test_low_resume_does_not_reprobe_or_replace_a_truncated_answer(self):
        self.opts.update(model='anthropic/claude-opus-5.5')
        self.replies=[self.response(thinking=True), self.response('(',thinking=True,stop='max_tokens')]
        prep=self.prepare()
        t=self.run_task(preparation_id=prep['id'])
        self.assertEqual(t['status'],'thinking_limit')
        self.assertEqual(self.caps,[900,60])
        self.replies=[self.response(thinking=True)]
        resumed=self.run_task(resume_from=t['id'])
        self.assertEqual(resumed['status'],'forecast_limit')
        self.assertEqual(self.caps,[900,60,20])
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

    def test_thinking_truncation_stops_immediately_then_resume_keeps_original_cap(self):
        self.replies=[self.response(),self.response('(',thinking=True,stop='max_tokens')]
        prep=self.prepare()
        first=self.run_task(preparation_id=prep['id'])
        self.assertEqual(first['status'],'thinking_limit')
        self.assertTrue(self.app.public_task(first)['resumable'])
        self.assertEqual(self.caps,[900,60])
        d={**self.opts,'resume_from':first['id']}
        quote=self.app.estimate(d)
        self.assertEqual(quote['projected_audit_cost'],.0008)
        self.assertEqual(quote['projected_audit_tokens'],120)
        with self.assertRaisesRegex(ValueError,'resume_changed'):
            self.app.estimate({**d,'token_limit':1000000})
        self.app.prices.snapshot['models']['test/model']['completion']='0.000010'
        self.assertEqual(self.app.estimate(d)['pause_reason'],'forecast_changed')
        self.app.prices.snapshot['models']['test/model']['completion']='0.000020'
        self.replies=[self.response()]
        second=self.run_task(resume_from=first['id'],audit_budget={'limit_tokens':999999})
        self.assertEqual(second['status'],'forecast_limit')
        self.assertEqual(self.caps,[900,60,20])
        self.assertEqual(remaining(second['usage']['audit_budget']),(0,0))

    def test_missing_usage_in_audit_halts_waiting_batch(self):
        self.replies=[self.response(),self.response(output=None)]
        prep=self.prepare()
        task=self.run_task(preparation_id=prep['id'])
        self.assertEqual(task['status'],'forecast_unknown')
        self.assertEqual(self.caps,[900,60])
        self.assertTrue(task['usage']['unknown_usage'])


if __name__=='__main__':
    unittest.main()

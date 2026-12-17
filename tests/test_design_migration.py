"""Regression coverage for public metrics and bounded preflight/audit handoff."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from test_product import App, MockUpstream, reference, answers, environment, kbf


class DesignMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.app = App(root/'data', root/'bundled', root/'home', codec=lambda data,decrypt=False:data)
        self.app.prices.snapshot={'fetched_at':'2026-12-02T00:00:00+00:00','models':{'test/model':{'prompt':'0.000002','completion':'0.000008'}}}
        # These two fixed-usage responses represent equal-size batches.
        ref = reference()
        for i, probe in enumerate(ref['probes']):
            probe['name'] = f'object-{i:02d}'
        self.rid = self.app.store.import_reference(ref)
        self.app.store.calibrate(self.rid,[10.]*20,environment('api'),'fixture')
        self.mock = MockUpstream()
        self.strategy = patch.object(kbf,'discover_thinking_strategy',return_value='bare')
        self.strategy.start()
        self.data = dict(reference=self.rid,protocol='openai-chat',api_key='synthetic',model='test/model',
                         base_url=self.mock.url,request_limit=20,token_limit=100000,task_origin='api')

    def tearDown(self):
        self.strategy.stop();self.mock.close();self.app.close();self.app.store.db.close();self.temp.cleanup()

    def run_task(self, **kw):
        data=dict(self.data,**kw)
        data['confirmation']=self.app.estimate(data)['confirmation'];data['consent']=True
        task=self.app.start(data)
        end=time.monotonic()+12
        while time.monotonic()<end:
            saved=self.app.store.get('task',task['id'])
            if saved['status']!='running':return saved
            time.sleep(.01)
        self.fail('Task timed out')

    def test_preflight_usage_carries_into_audit_and_cannot_be_replayed(self):
        pre=self.run_task(kind='check',preflight=True)
        self.assertEqual(pre['status'],'complete');self.assertEqual(pre['thinking_strategy'],'chat_none')
        self.assertEqual(self.mock.bodies[0]['reasoning_effort'],'none')
        self.assertIn('(10) ',self.mock.bodies[0]['messages'][-1]['content'])
        with patch.object(self.app.local_connections,'scan',side_effect=AssertionError('unexpected scan')):
            [progress]=self.app.dispatch('task_progress',{'ids':[pre['id']]})
            self.assertEqual(progress['status'],'complete')
            self.assertNotIn('preparation_binding',progress)
        self.assertEqual(pre['usage']['requests'],1)
        data=dict(self.data,kind='audit',preparation_id=pre['id'],input_price=2,output_price=8)
        e=self.app.estimate(data)
        self.assertEqual(e['minimum_requests'],2);self.assertEqual(e['projected_audit_tokens'],80)
        self.assertAlmostEqual(e['projected_audit_cost'],.0004)
        self.assertAlmostEqual(e['preparation_cost'],.0002)
        self.assertEqual(self.mock.calls,1) # estimates never call upstream
        audited=self.run_task(kind='audit',preparation_id=pre['id'])
        self.assertEqual(audited['status'],'complete');self.assertEqual(audited['usage']['requests'],3)
        self.assertEqual(audited['usage']['stages']['preflight_sample']['requests'],1)
        self.assertEqual(self.mock.calls,3)
        with self.assertRaisesRegex(ValueError,'preparation_changed'):self.app.estimate(data)

    def test_reverification_and_remaining_budget_include_prior_usage(self):
        first=self.run_task(kind='check',preflight=True)
        second=self.run_task(kind='check',preflight=True,preparation_id=first['id'])
        self.assertEqual(second['usage']['requests'],2)
        data=dict(self.data,kind='audit',preparation_id=second['id'],request_limit=2)
        e=self.app.estimate(data);self.assertFalse(e['budget_sufficient']);self.assertEqual(e['remaining_requests'],0)
        with self.assertRaisesRegex(ValueError,'budget_exhausted'):
            self.app.start(dict(data,consent=True,confirmation=e['confirmation']))
        self.assertEqual(self.mock.calls,2)

    def test_changed_model_key_or_reference_cannot_use_preflight(self):
        pre=self.run_task(kind='check',preflight=True)
        for field,value in [('model','changed'),('api_key','changed'),('reference','changed')]:
            data=dict(self.data,kind='audit',preparation_id=pre['id']);data[field]=value
            with self.assertRaisesRegex(ValueError,'preparation_changed'):self.app.estimate(data)
        self.assertEqual(self.mock.calls,1)

    def test_numbering_failure_records_reason_and_failed_reply(self):
        self.mock.close();self.mock=MockUpstream(responder=lambda *_:'(1) 10\n(1) 20\nprivate-extra-text')
        self.data['base_url']=self.mock.url
        original=self.app.priced
        with patch.object(self.app,'priced',side_effect=lambda d:dict(original(d),concurrency=1)):
            task=self.run_task(kind='audit')
        self.assertEqual(task['status'],'numbering_conflict')
        self.assertEqual(task['failure_detail']['reason'],'duplicate_numbers')
        self.assertEqual(task['failure_detail']['attempt'],2)
        self.assertEqual(self.mock.calls,2)
        log=self.app.dispatch('task_log_export',{'id':task['id']})
        self.assertTrue(log['available'])
        self.assertEqual(len([e for e in log['events'] if e['event']=='answer_validation']),2)
        self.assertIn('private-extra-text',json.dumps(log));self.assertEqual(len([e for e in log['events'] if e['event']=='failed_answer']),2);self.assertNotIn('synthetic',json.dumps(log))

    def test_missing_usage_and_prices_are_unknown_not_free(self):
        self.mock.close();self.mock=MockUpstream(missing_usage=True);self.data['base_url']=self.mock.url
        pre=self.run_task(kind='check',preflight=True)
        e=self.app.estimate(dict(self.data,kind='audit',preparation_id=pre['id'],input_price=2,output_price=8))
        self.assertIsNone(e['preparation_cost']);self.assertIsNone(e['projected_audit_cost'])
        self.assertIsNone(e['projected_audit_tokens']);self.assertTrue(pre['usage']['unknown_usage'])

    def test_strategy_discovery_obeys_preflight_cap(self):
        self.mock.close();self.mock=MockUpstream(status=400);self.data['base_url']=self.mock.url
        with patch.object(self.app,'preflight_candidates',return_value=['reasoning_none']*6):
            pre=self.run_task(kind='check',preflight=True)
        self.assertEqual(pre['status'],'budget_exhausted');self.assertEqual(self.mock.calls,5)
        self.assertEqual(pre['usage']['requests'],5);self.assertNotIn('sample_usage',pre)

    def test_metrics_public_export_history_and_missing_coverage(self):
        r=self.app.dispatch('manual',dict(reference=self.rid,text=answers(),input_profile='paste-v2'))
        self.assertEqual(r['metrics']['matching_rate'],1)
        self.assertFalse(r['metrics']['above_threshold'])
        self.assertAlmostEqual(r['metrics']['cp99_p0'],kbf.clopper_pearson_p0(0,20),places=14)
        self.assertNotIn('match',r)
        self.assertEqual(self.app.dispatch('report_export',{'id':r['id']}),r)
        history=self.app.dispatch('bootstrap',{})['reports']
        self.assertNotIn('"match"',json.dumps(history));self.assertNotIn('SAME',json.dumps(history))
        bad=self.app.dispatch('manual',dict(reference=self.rid,text=answers(val=100),input_profile='paste-v2'))
        self.assertTrue(bad['metrics']['above_threshold']);self.assertEqual(bad['metrics']['matching_rate'],0)
        partial=self.app.dispatch('manual',dict(reference=self.rid,text=answers(2),input_profile='paste-v2'))
        self.assertIsNone(partial['metrics'])
        self.assertEqual(self.app.dispatch('reanalyze',{'id':r['id']})['metrics'],r['metrics'])
        self.assertEqual(self.mock.calls,0)

    def test_threshold_colour_uses_full_precision_not_rounded_p0(self):
        r=self.app.manual(dict(reference=self.rid,text=answers(),input_profile='paste-v2'))
        diag=self.app.store.get('diagnostic',r['id'])
        diag['statistics'].update(total=10000000,hamming=2056719,self_total=20,self_hamming=0,target_coverage=1,self_coverage=1)
        self.app.store.put('diagnostic',diag)
        metrics=self.app.store.public_report(r)['metrics']
        self.assertTrue(metrics['above_threshold']) # .2056719 > .205671765... but < rounded .205672

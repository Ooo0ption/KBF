"""Offline concurrency, response integrity and evidence checks. No credentials/network."""
import json, re, tempfile, time, threading, unittest, sys
from pathlib import Path
from unittest.mock import patch
import requests
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'engines/kbf'))
from service import App, Usage, TaskStop, LOCAL
from core import environment, kbf
from response_observation import observe_response

class Response:
    status_code=200;content=b'fixture'
    def __init__(self,names,finish='stop'):
        self.payload={'choices':[{'finish_reason':finish,'message':{'content':'\n'.join(f'({n+1}) {i+1}' for n,i in enumerate(names))}}], 'usage':{'prompt_tokens':20,'completion_tokens':20,'completion_tokens_details':{'reasoning_tokens':0}}}
    def json(self):return self.payload
    def close(self):pass

class ParallelAuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.app=App(self.root/'data',self.root/'bundle',self.root/'home',codec=lambda b,**kw:b)
        self.ref={'reference_model':'fixture','probes':[{'domain':'physics','name':f'item-{i}','value':i+1} for i in range(30)]}
        self.rid=self.app.store.import_reference(self.ref)
        self.app.store.calibrate(self.rid,list(range(1,31)),environment('api'),'fixture')
        self.data=dict(kind='audit',reference=self.rid,protocol='openai-chat',model='fixture',api_key='synthetic-key',base_url='https://fixture.invalid/v1',request_limit=20,token_limit=100000,consent=True,task_origin='api')
        self.calls=[];self.active=0;self.peak=0;self.guard=threading.Lock();self.behavior=lambda ids:Response(ids)
        owner=self
        class Session:
            def post(self,url,**kw):
                ids=[int(i) for i in re.findall(r'item-(\d+)',kw['json']['messages'][-1]['content'])]
                with owner.guard:owner.calls.append(ids);owner.active+=1;owner.peak=max(owner.peak,owner.active)
                try:return owner.behavior(ids)
                finally:
                    with owner.guard:owner.active-=1
            def close(self):pass
        self.patches=[patch('service.requests.Session',Session),patch.object(self.app,'strategy',return_value='chat_none'),patch.object(kbf.time,'sleep')]
        for p in self.patches:p.start()
    def tearDown(self):
        for p in reversed(self.patches):p.stop()
        self.app.close();self.app.store.db.close();self.tmp.cleanup()
    def finish(self,**overrides):
        data={**self.data,**overrides};e=self.app.estimate(data);task=self.app.start({**data,'confirmation':e['confirmation']})
        until=time.monotonic()+5
        while self.app.worker_lock.locked() and time.monotonic()<until:time.sleep(.005)
        self.assertFalse(self.app.worker_lock.locked(),'workers must terminate')
        return self.app.store.get('task',task['id'])
    def events(self,t):return [json.loads(s) for s in (self.root/'data/logs'/f"task-{t['id']}.jsonl").read_text().splitlines()]
    def test_two_inflight_reversed_completion_maps_original_indices(self):
        barrier=threading.Barrier(2);third=threading.Event();order=[]
        def respond(ids):
            if ids[0]<20:barrier.wait(1)
            if ids[0]==0:self.assertTrue(third.wait(2),'free slot did not start the third batch')
            order.append(ids[0])
            if ids[0]==20:third.set()
            return Response(ids)
        self.behavior=respond;t=self.finish()
        self.assertEqual(t['status'],'complete',t);self.assertEqual(self.peak,2);self.assertEqual(order,[10,20,0])
        part=self.app.store.get('partial',t['id']);self.assertEqual(part['values'],list(range(1,31)))
        self.assertEqual(t['usage']['requests'],3);self.assertEqual(t['usage']['reported_tokens'],120);self.assertEqual(t['usage']['reserved_tokens'],120)
        self.assertEqual(t['thinking_evidence'],'reported_zero')
        events=self.events(t);self.assertEqual(sorted(e['request'] for e in events if e['event']=='http_start'),[1,2,3])
        self.assertEqual(len([e for e in events if e['event']=='response_meta']),3)
        self.assertNotIn('synthetic-key',json.dumps(events))
    def test_failed_first_batch_preserves_completed_peer_then_resume_skips_it(self):
        barrier=threading.Barrier(2);failed=threading.Event();attempts=0
        def respond(ids):
            nonlocal attempts
            if ids[0]==0:
                attempts+=1
                if attempts==1:barrier.wait(1)
                if attempts==3:failed.set()
                raise requests.Timeout('fixture')
            barrier.wait(1);self.assertTrue(failed.wait(1));time.sleep(.02);return Response(ids)
        self.behavior=respond;first=self.finish()
        self.assertEqual(first['status'],'connection_failed',first);self.assertEqual(first['done'],1)
        self.assertEqual(self.app.store.get('partial',first['id'])['completed'],list(range(10,20)))
        self.assertTrue(self.app.public_task(first)['resumable']);self.assertFalse(any(ids[0]==20 for ids in self.calls))
        self.calls=[];self.behavior=lambda ids:Response(ids);second=self.finish(resume_from=first['id'])
        self.assertEqual(second['status'],'complete',second);self.assertEqual(sorted(ids[0] for ids in self.calls),[0,20]);self.assertEqual(second['usage']['requests'],6)
    def test_atomic_request_limit_with_inflight_peer(self):
        def respond(ids):time.sleep(.04);return Response(ids)
        self.behavior=respond;t=self.finish(request_limit=1)
        self.assertEqual(t['status'],'budget_exhausted',t);self.assertEqual(len(self.calls),1);self.assertEqual(t['done'],1)
    def test_cancel_preserves_inflight_answers_and_does_not_queue_next_pair(self):
        barrier=threading.Barrier(2)
        def respond(ids):
            barrier.wait(1);LOCAL.usage.cancel.set();time.sleep(.02);return Response(ids)
        self.behavior=respond;t=self.finish()
        self.assertEqual(t['status'],'cancelled',t);self.assertEqual(t['done'],2);self.assertEqual(len(self.calls),2)
    def test_truncated_numbered_answer_never_produces_a_score(self):
        self.behavior=lambda ids:Response(ids,'length');t=self.finish()
        self.assertEqual(t['status'],'response_truncated',t);self.assertIsNone(t['report']);self.assertEqual(t['done'],0)
        self.assertTrue(self.app.public_task(t)['resumable']);self.assertTrue(any(e.get('truncated') for e in self.events(t)))
    def test_ignored_thinking_control_tries_next_strategy_without_losing_usage(self):
        def reply(ids):
            r=Response(ids)
            if len(self.calls)==1:r.payload['choices'][0]['message']['reasoning_content']='hidden reasoning'
            return r
        self.behavior=reply;t=self.finish(kind='check',preflight=True)
        self.assertEqual(t['status'],'complete',t)
        self.assertEqual(t['thinking_strategy'],'chat_minimal')
        self.assertEqual(t['sample_usage']['requests'],1)
        self.assertEqual(t['usage']['requests'],2)
        self.assertNotIn('hidden reasoning',json.dumps(self.events(t)))
    def test_auth_route_and_server_errors_are_not_parameter_fallbacks(self):
        for status,outcome,count in [(401,'authentication_failed',1),(404,'endpoint_not_found',1),
                                     (405,'endpoint_method_not_allowed',1),(429,'rate_limited',3),(503,'upstream_error',3)]:
            def respond(ids):
                r=Response(ids);r.status_code=status;return r
            self.behavior=respond;t=self.finish(kind='check',preflight=True)
            self.assertEqual(t['status'],outcome,t)
            self.assertEqual(t['connection_result']['state'],'failed')
            self.assertEqual(t['connection_result']['reason'],outcome)
            self.assertEqual(t['usage']['requests'],count)
            self.assertEqual(sum(e['event']=='strategy_attempt' for e in self.events(t)),1)
    def test_preflight_is_serial_and_uses_one_standard_group(self):
        t=self.finish(kind='check',preflight=True)
        self.assertEqual(t['status'],'complete',t);self.assertEqual(self.peak,1);self.assertEqual(len(self.calls),1);self.assertEqual(len(self.calls[0]),10)
    def test_old_100_batch_task_is_not_silently_resumed(self):
        self.behavior=lambda ids:Response(ids,'length');t=self.finish()
        t['confirmed_settings']['batch_size']=100
        self.assertFalse(self.app.public_task(t)['resumable'])

class ResponseEvidenceTests(unittest.TestCase):
    def test_missing_reasoning_is_unknown_and_explicit_zero_is_distinct(self):
        self.assertEqual(observe_response({'usage':{'output_tokens':800}},800)['thinking_state'],'unknown')
        self.assertFalse(observe_response({'usage':{'output_tokens':800}},800)['truncated'])
        self.assertEqual(observe_response({'usage':{'output_tokens_details':{'reasoning_tokens':0}}})['thinking_state'],'reported_zero')
    def test_thinking_blocks_override_reported_zero_without_retaining_contents(self):
        data={'content':[{'type':'thinking','thinking':'SECRET_REASONING'},{'type':'text','text':'SECRET_ANSWER'}],'usage':{'output_tokens_details':{'reasoning_tokens':0}}}
        meta=observe_response(data);self.assertEqual(meta['thinking_state'],'detected');self.assertNotIn('SECRET',json.dumps(meta))
    def test_all_protocols_explicit_truncation_and_malformed_metadata(self):
        for data in [{'stop_reason':'max_tokens'},{'choices':[{'finish_reason':'length'}]},{'status':'incomplete','incomplete_details':{'reason':'max_output_tokens'}}]:
            self.assertTrue(observe_response(data)['truncated'])
        self.assertEqual(observe_response({'usage':[],'choices':{},'status':[],'stop_reason':{},'incomplete_details':'bad'})['thinking_state'],'unknown')
    def test_discovery_does_not_accept_native_control_when_thinking_is_observed(self):
        calls=[]
        def post(url,**kw):
            calls.append(kw['json']);r=Response(list(range(10)));r.payload={'content':[{'type':'thinking','thinking':'private'},{'type':'text','text':'\n'.join(f'({i+1}) {i+1}' for i in range(10))}]};return r
        with patch.object(kbf.requests,'post',side_effect=post):
            result=kbf.discover_thinking_strategy('anthropic-messages','fixture','https://fixture.invalid','synthetic',strategies=('thinking_disabled','thinking_between_tools','bare'),inspect_response=observe_response)
        self.assertEqual(result,'bare');self.assertEqual([x.get('thinking') for x in calls],[{'type':'disabled'},{'type':'between_tools'},None])

if __name__=='__main__':unittest.main()

import copy
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import subprocess
import sqlite3
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'engines/kbf'))
from core import Store, digest, environment, kbf, parse_answers, prompt
from service import App, Usage, TaskStop
from connections import Recovery, Relay, dpapi, endpoint_url
import requests


def reference(n=20):
    return {'reference_model': 'test/model', 'timestamp': '2026-11-07T00:00:00Z',
            'probes': [{'domain': 'physics', 'name': f'object-{i}', 'value': 10.0} for i in range(n)],
            'target_results': {'model': {'total': n, 'hamming': 0}}}


def answers(n=20, val=10):
    return '\n'.join(f'({i+1}) {val}' for i in range(n))


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.folder = Path(self.temp.name)
        self.store = Store(self.folder / 'data', self.folder / 'bundled')
        self.ref = reference()
        self.rid = self.store.import_reference(self.ref)
        self.env = environment('manual', {'client': 'Codex', 'reasoning': 'high', 'context': 'fresh', 'tools': 'noTools'})
        self.cal = self.store.calibrate(self.rid, [10.] * 20, self.env, 'test')

    def tearDown(self):
        self.store.db.close()
        self.temp.cleanup()

    def test_valid_match_and_no_match(self):
        for values, expected in [([10.] * 20, 'Match'), ([100.] * 20, 'No match')]:
            row = self.store.evaluate(self.rid, values, self.env, self.cal['id'])
            self.assertEqual(row['match'], expected)
            for forbidden in ('p0', 'p_value', 'hamming', 'SAME', 'DIFF', 'confidence', 'statistics'):
                self.assertNotIn(forbidden, json.dumps(row))

    def test_empty_and_missing_calibration_no_conclusion(self):
        self.assertEqual(self.store.evaluate(self.rid, [None] * 20, self.env)['status'], 'insufficient_answers')
        self.assertEqual(self.store.evaluate(self.rid, [10.] * 20, dict(self.env,client='another-client'))['status'], 'needs_calibration')

    def test_different_environment_is_blocked(self):
        row = self.store.evaluate(self.rid, [10.] * 20, dict(self.env, reasoning='low'), self.cal['id'])
        self.assertEqual(row['status'], 'environment_mismatch')
        self.assertIsNone(row['match'])

    def test_unknown_manual_environment_cannot_calibrate(self):
        with self.assertRaisesRegex(ValueError, 'environment_unknown'):
            self.store.calibrate(self.rid, [10.] * 20, environment('manual'), 'test')

    def test_new_reference_does_not_mutate_history(self):
        report = self.store.evaluate(self.rid, [10.] * 20, self.env, self.cal['id'])
        ref2 = copy.deepcopy(self.ref)
        ref2['probes'][0]['value'] = 100
        other = self.store.import_reference(ref2)
        self.assertNotEqual(other, self.rid)
        self.assertEqual(self.store.get('report', report['id'])['reference'], self.rid)
        self.assertEqual(self.store.reference(self.rid), self.ref)

    def test_manual_layout_changes_require_separate_calibration(self):
        batch = environment('manual', dict(self.env, layout='user-batched-numbered-v1'))
        row = self.store.evaluate(self.rid, [10.] * 20, batch, self.cal['id'])
        self.assertEqual(row['status'], 'environment_mismatch')
        self.assertIsNone(row['match'])
        cal = self.store.calibrate(self.rid, [10.] * 20, batch, 'test')
        self.assertEqual(self.store.evaluate(self.rid, [10.] * 20, batch, cal['id'])['match'], 'Match')

    def test_unknown_or_invalid_layout_cannot_create_calibration(self):
        env = environment('manual', dict(self.env, layout='unknown'))
        with self.assertRaisesRegex(ValueError, 'environment_unknown'):
            self.store.calibrate(self.rid, [10.] * 20, env, 'test')
        with self.assertRaisesRegex(ValueError, 'invalid_layout'):
            environment('manual', {'layout':'unrecorded-custom-layout'})

    def test_duplicate_and_unnumbered_are_blocked(self):
        _, result = parse_answers(answers() + '\n(1) 99', self.ref['probes'])
        self.assertEqual(result['duplicates'], [1])
        self.assertTrue(result['blocked'])
        _, result = parse_answers('10\n20', self.ref['probes'])
        self.assertTrue(result['blocked'])

    def test_reordered_missing_and_range(self):
        values, result = parse_answers('(20) 10\n(1) 10', self.ref['probes'])
        self.assertEqual(values[0], 10)
        self.assertEqual(values[-1], 10)
        self.assertEqual(result['valid'], 2)
        self.assertFalse(result['blocked'])

    def test_original_tolerances_and_zero(self):
        self.assertTrue(kbf.check_match(0, 0, 'physics'))
        self.assertFalse(kbf.check_match(10, 100, 'physics'))
        self.assertTrue(kbf.check_match(10, 10.1, 'physics'))
        self.assertEqual(kbf.probe_consensus({'cloze_consensus': 0, 'value': 7}), 0)

    def test_failed_generated_calibration_publishes_nothing(self):
        new_ref=reference(30)
        before=len(self.store.refs)
        with self.assertRaisesRegex(ValueError,'calibration_insufficient'):
            self.store.publish_generated(new_ref,[None]*30,self.env,'test')
        self.assertEqual(len(self.store.refs),before)
        self.assertEqual(self.store.list('generated_reference'),[])
        self.assertEqual(len(self.store.list('calibration')),1)

    def test_generated_transaction_rolls_back_if_calibration_write_fails(self):
        self.store.db.execute("CREATE TRIGGER fail_calibration BEFORE INSERT ON items WHEN NEW.kind='calibration' BEGIN SELECT RAISE(ABORT,'synthetic write failure'); END")
        self.store.db.commit()
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.publish_generated(reference(30),[10.]*30,self.env,'test')
        self.assertEqual(self.store.list('generated_reference'),[])
        self.assertEqual(len(self.store.refs),1)

    def test_generated_reference_and_calibration_survive_restart_together(self):
        ref_id,cal=self.store.publish_generated(reference(30),[10.]*30,self.env,'test')
        reopened=Store(self.folder/'data',self.folder/'bundled')
        try:
            self.assertEqual(len(reopened.reference(ref_id)['probes']),30)
            self.assertEqual(reopened.get('calibration',cal['id'])['reference'],ref_id)
            self.assertEqual(next(r for r in reopened.catalog() if r['id']==ref_id)['source'],'user')
        finally:reopened.db.close()


class MockUpstream:
    def __init__(self, protocol='openai-chat', status=200, delay=0, missing_usage=False, responder=None):
        self.calls = 0
        self.bodies = []
        self.headers = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_): pass

            def do_POST(self):
                outer.calls += 1
                outer.headers.append(dict(self.headers))
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                outer.bodies.append(body)
                time.sleep(delay)
                if protocol == 'openai-responses':
                    user = body['input'][0]['content']
                else:
                    user = body['messages'][-1]['content']
                import re
                count = len(re.findall(r'^\(\d+\) ', user, re.M))
                text = answers(count) if count else 'OK'
                if responder:
                    text = responder(user, body)
                usage = {'input_tokens': 20, 'output_tokens': 20, 'total_tokens': 40}
                if protocol == 'openai-chat':
                    payload = {'choices': [{'message': {'content': text}}], 'usage': {'prompt_tokens':20,'completion_tokens':20,'total_tokens':40}}
                elif protocol == 'openai-responses':
                    payload = {'output_text': text, 'usage': usage}
                else:
                    payload = {'content':[{'type':'text','text':text}], 'usage':usage}
                if missing_usage:
                    payload.pop('usage', None)
                self.send_response(status)
                self.send_header('Content-Type','application/json')
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode())

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self.server.server_port}'
        threading.Thread(target=self.server.serve_forever,daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class TaskTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.app = App(self.root/'data', self.root/'bundled', self.root/'home', codec=lambda data, decrypt=False:data)
        self.rid = self.app.store.import_reference(reference())
        self.app.store.calibrate(self.rid,[10.]*20,environment('api'),'test-fixture')
        self.strategy_patch=patch.object(self.app,'strategy',return_value='chat_none')
        self.strategy_patch.start()

    def tearDown(self):
        self.strategy_patch.stop()
        self.app.close()
        self.app.store.db.close()
        self.temp.cleanup()

    def run_task(self, mock, **extra):
        data = dict(reference=self.rid,protocol='openai-chat',api_key='test-secret',model='test/model',
                    base_url=mock.url,request_limit=20,token_limit=100000,consent=True)
        data.update(extra)
        if data.get('trusted'):data.setdefault('source_note','synthetic trusted source fixture')
        data['confirmation']=self.app.estimate(data)['confirmation']
        task = self.app.start(data)
        deadline = time.monotonic()+10
        while time.monotonic()<deadline:
            row = self.app.store.get('task', task['id'])
            if row['status']!='running': return row
            time.sleep(.02)
        self.fail('Task timed out')

    def test_manual_claimed_model_is_recorded_without_changing_calibration(self):
        data=dict(reference=self.rid,text=answers(),environment={'client':'QA','reasoning':'high',
            'context':'fresh','tools':'noTools'},trusted=True,source_note='synthetic trusted source fixture')
        cal=self.app.dispatch('manual_calibrate',data)
        report=self.app.dispatch('manual',dict(data,calibration=cal['id'],declared_model='claimed-candidate'))
        self.assertEqual(report['connection']['declared_model'],'claimed-candidate')
        self.assertEqual(report['metrics']['matching_rate'],1.0)
        self.assertNotIn('match',report)
        self.assertNotIn('declared_model',report['environment'])
        exported=self.app.dispatch('report_export',{'id':report['id']})
        self.assertEqual(exported,report)
        reanalyzed=self.app.dispatch('reanalyze',{'id':report['id']})
        self.assertEqual(reanalyzed['connection'],report['connection'])
        self.assertEqual(reanalyzed['reference'],report['reference'])
        self.assertEqual(reanalyzed['metrics'],report['metrics'])

    def test_missing_claimed_model_is_unknown_in_report(self):
        report=self.app.dispatch('manual',dict(reference=self.rid,text=answers()))
        self.assertEqual(report['connection']['declared_model'],'unknown')
        self.assertIsNone(report['metrics'])

    def test_three_protocols_calibrate_and_audit(self):
        for protocol in ('openai-chat','openai-responses','anthropic-messages'):
            mock = MockUpstream(protocol)
            try:
                cal = self.run_task(mock,protocol=protocol,kind='calibrate',trusted=True)
                self.assertEqual(cal['status'], 'complete')
                audit = self.run_task(mock,protocol=protocol,calibration=cal['calibration'])
                self.assertEqual(audit['status'],'complete')
                report = self.app.store.get('report',audit['report'])
                self.assertEqual(report['match'],'Match')
                self.assertEqual(audit['usage']['requests'],2)
                self.assertNotIn('test-secret',json.dumps(self.app.dispatch('bootstrap',{})))
                self.assertNotIn('_values',audit)
            finally: mock.close()

    def test_auth_error_has_no_matching_report(self):
        mock = MockUpstream(status=401)
        try:
            task = self.run_task(mock)
            self.assertEqual(task['status'],'authentication_failed')
            self.assertIsNone(task['report'])
            self.assertEqual(task['connection_result']['state'],'failed')
            self.assertEqual(task['connection_result']['reason'],'authentication_failed')
        finally: mock.close()

    def test_retry_counts_toward_request_limit(self):
        mock = MockUpstream(status=503)
        try:
            task = self.run_task(mock,request_limit=1)
            self.assertEqual(task['status'],'budget_exhausted')
            self.assertEqual(mock.calls,1)
        finally: mock.close()

    def test_missing_usage_does_not_become_free(self):
        mock=MockUpstream(missing_usage=True)
        try:
            task=self.run_task(mock,input_price=1,output_price=1)
            self.assertTrue(task['usage']['unknown_usage'])
            self.assertIsNone(task['usage']['estimated_cost'])
        finally: mock.close()

    def test_no_consent_means_no_network(self):
        mock=MockUpstream()
        try:
            with self.assertRaisesRegex(ValueError,'consent_required'):
                self.app.start(dict(reference=self.rid,base_url=mock.url,protocol='openai-chat',api_key='x',model='test/model'))
            self.assertEqual(mock.calls,0)
        finally: mock.close()

    def test_cancel_stops_future_calls(self):
        mock=MockUpstream(delay=.15)
        try:
            data=dict(reference=self.rid,base_url=mock.url,protocol='openai-chat',api_key='x',model='test/model',consent=True)
            data['confirmation']=self.app.estimate(data)['confirmation']
            task=self.app.start(data)
            time.sleep(.05)
            self.app.dispatch('cancel',{'id':task['id']})
            while self.app.store.get('task',task['id'])['status']=='running':time.sleep(.02)
            row=self.app.store.get('task',task['id'])
            self.assertEqual(row['status'],'cancelled')
            self.assertEqual(mock.calls,2)
            self.assertIsNone(self.app.store.get('report',row['report'])['match'])
        finally: mock.close()

    def test_estimate_never_calls_api(self):
        estimate=self.app.estimate({'reference':self.rid,'token_limit':10000,'input_price':1,'output_price':2})
        self.assertEqual(estimate['minimum_requests'],2)
        self.assertIsNone(estimate['estimated_ceiling_usd'])  # unknown model: never use caller-supplied rates
        self.assertEqual(estimate['price_source'],'openrouter')

    def test_explicit_connection_check_is_one_metered_call(self):
        mock=MockUpstream()
        try:
            task=self.run_task(mock,kind='check')
            self.assertEqual(task['status'],'complete')
            self.assertEqual(task['usage']['requests'],1)
            self.assertIsNone(task['report'])
            self.assertEqual(task['connection_result']['state'],'usable')
            self.assertEqual(mock.calls,1)
        finally:mock.close()

    def test_connection_failure_is_separate_from_matching(self):
        mock=MockUpstream()
        try:
            with patch('service.requests.Session.post',side_effect=requests.ConnectionError('synthetic failure')):
                task=self.run_task(mock)
            self.assertEqual(task['status'],'connection_failed')
            self.assertEqual(task['connection_result']['state'],'failed')
            self.assertIsNone(task['report'])
        finally:mock.close()

    def test_connected_no_match_and_reanalysis_keep_connection_result(self):
        import re
        mock=MockUpstream(responder=lambda user,body:answers(len(re.findall(r'^\(\d+\) ',user,re.M)),100) if re.search(r'^\(\d+\) ',user,re.M) else 'OK')
        try:
            task=self.run_task(mock)
            report=self.app.store.get('report',task['report'])
            self.assertEqual(report['match'],'No match')
            self.assertEqual(report['connection_result']['state'],'usable')
            repeated=self.app.dispatch('reanalyze',{'id':report['id']})
            self.assertEqual(repeated['connection_result'],report['connection_result'])
        finally:mock.close()

    def test_real_generation_algorithm_to_publish_and_local_evaluation(self):
        """Only the HTTP model is simulated; generation, consensus and self-test run unchanged."""
        import generate_probes as generator
        import re
        domains=list(generator.DOMAINS.items())
        generation_calls=[]
        values={}
        def respond(user,body):
            if 'ONLY output the list, nothing else.' in user:
                domain,cfg=domains[len(generation_calls)]
                generation_calls.append(domain)
                base=2000 if cfg['value_range'][0]>=1900 else 20
                rows=[]
                for i in range(8):
                    name=f'synthetic_{domain}_{i}';values[name]=base+i
                    rows.append(f'{name} | {base+i}')
                return '\n'.join(rows)
            matches=re.findall(r'^\((\d+)\).*?(synthetic_[a-z_]+_\d+)',user,re.M)
            return ('\n'.join(f'({index}) {values[name]}' for index,name in matches) or
                    '\n'.join(f'({index}) 10' for index in re.findall(r'^\((\d+)\)',user,re.M)) or 'OK')
        mock=MockUpstream(responder=respond)
        try:
            original=copy.deepcopy(self.app.store.reference(self.rid))
            data=dict(reference=self.rid,kind='generate',task_origin='maintenance',protocol='openai-chat',model='test/model',
                api_key='synthetic',base_url=mock.url,request_limit=200,token_limit=1000000,consent=True,
                purpose='baseline',source_note='Synthetic loopback source; not an authenticated real model',generation_rounds=1,generation_quota=5)
            data['confirmation']=self.app.estimate(data)['confirmation']
            started=self.app.start(data)
            deadline=time.monotonic()+45
            while time.monotonic()<deadline:
                task=self.app.store.get('task',started['id'])
                if task['status']!='running':break
                time.sleep(.02)
            self.assertEqual(task['status'],'complete')
            self.assertEqual(generation_calls,list(generator.DOMAINS))
            generated=self.app.store.reference(task['new_reference'])
            self.assertEqual(len(generated['probes']),120)
            self.assertTrue(all(len(p['consensus_raw'])==3 for p in generated['probes']))
            self.assertEqual(self.app.store.reference(self.rid),original)
            self.assertEqual(task['connection_result']['state'],'usable')
            self.assertGreater(mock.calls,60)
            text='\n'.join(f'({i+1}) {kbf.probe_consensus(p)}' for i,p in enumerate(generated['probes']))
            result=self.app.dispatch('manual',dict(reference=task['new_reference'],text=text,input_profile='paste-v2'))
            self.assertEqual(result['metrics']['matching_rate'],1.0)
            self.assertEqual(self.app.store.get('calibration',task['calibration'])['reference'],task['new_reference'])
        finally:mock.close()

    def test_generated_reference_published_only_after_self_test(self):
        import generate_probes as generator
        mock=MockUpstream()
        def fake_domain(resolved, model, domain, cfg, **kwargs):
            return ([{'domain':'physics','name':f'{domain}-{i}','value':10.0} for i in range(10)], {})
        try:
            before=len(self.app.store.refs)
            with patch.object(generator,'generate_domain',fake_domain):
                task=self.run_task(mock,kind='generate',trusted=True,request_limit=100)
            self.assertEqual(task['status'],'complete')
            self.assertEqual(len(self.app.store.refs),before+1)
            cal=self.app.store.get('calibration',task['calibration'])
            self.assertEqual(cal['reference'],task['new_reference'])
        finally:mock.close()

    def test_generation_budget_stop_does_not_publish_reference(self):
        import generate_probes as generator
        mock=MockUpstream()
        try:
            before=len(self.app.store.refs)
            with patch.object(generator,'generate_domain',lambda *a,**k: (reference(10)['probes'],{})):
                task=self.run_task(mock,kind='generate',trusted=True,request_limit=1)
            self.assertEqual(task['status'],'budget_exhausted')
            self.assertEqual(len(self.app.store.refs),before)
        finally:mock.close()

    def test_generation_self_test_failure_does_not_enter_catalog(self):
        import generate_probes as generator
        mock=MockUpstream()
        try:
            before=len(self.app.store.refs)
            with patch.object(generator,'generate_domain',lambda *a,**k:(reference(10)['probes'],{})), \
                 patch.object(self.app,'collect',lambda ref,*a:[None]*len(ref['probes'])):
                task=self.run_task(mock,kind='generate',trusted=True)
            self.assertEqual(task['status'],'calibration_insufficient')
            self.assertEqual(len(self.app.store.refs),before)
            self.assertEqual(self.app.store.list('generated_reference'),[])
        finally:mock.close()

    def test_generation_legacy_exit_is_a_failure_not_a_running_task(self):
        import generate_probes as generator
        mock=MockUpstream()
        try:
            with patch.object(generator,'generate_domain',side_effect=SystemExit(2)):
                task=self.run_task(mock,kind='generate',trusted=True)
            self.assertEqual(task['status'],'protocol_incompatible')
            self.assertEqual(mock.calls,0)
            self.assertIsNone(task['report'])
            self.assertEqual(self.app.store.list('generated_reference'),[])
        finally:mock.close()

    def test_failed_shutdown_keeps_relay_alive(self):
        mock=MockUpstream('openai-responses')
        relay=Relay({'base_url':mock.url,'protocol':'openai-responses','api_key':'synthetic'})
        self.app.relay=relay
        try:
            self.app.recovery.takeover('codex',relay)
            path=self.app.recovery.paths()['codex']
            path.write_text(path.read_text().replace('model_provider = "modelmonitor"','model_provider = "external"'))
            self.assertFalse(self.app.close()['restored'])
            self.assertTrue(self.app.proxy_status()['running'])
            response=requests.post(relay.base+'/v1/responses',headers={'Authorization':'Bearer '+relay.token},
                json={'input':[{'content':'(1) test'}]},timeout=2)
            self.assertEqual(response.status_code,200)
        finally:
            self.app.recovery.restore(True)
            self.app.close()
            mock.close()


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.recovery=Recovery(self.root,self.root,codec=lambda data,decrypt=False:data)
        self.mock=MockUpstream('openai-responses')
        self.relay=Relay({'base_url':self.mock.url,'protocol':'openai-responses','api_key':'upstream-secret'})

    def tearDown(self):
        self.relay.close();self.mock.close();self.temp.cleanup()

    def test_restore_only_owned_fields_preserves_unrelated_changes(self):
        p=self.root/'.codex/config.toml';p.parent.mkdir()
        p.write_text('# keep comment\nmodel_provider="existing"\nmodel="test/model"\n',encoding='utf-8')
        self.recovery.takeover('codex',self.relay)
        with p.open('a',encoding='utf-8') as f:f.write('\n[features]\nnew_feature=true\n')
        self.assertTrue(self.recovery.restore()['restored'])
        text=p.read_text('utf-8')
        self.assertIn('existing',text);self.assertIn('new_feature',text);self.assertIn('# keep comment',text)

    def test_external_conflict_blocks_silent_overwrite(self):
        p=self.root/'.codex/config.toml';p.parent.mkdir();p.write_text('model_provider="existing"\n')
        self.recovery.takeover('codex',self.relay)
        p.write_text(p.read_text().replace('model_provider = "modelmonitor"','model_provider = "external"'))
        # tomlkit preserves the original spacing around '='.
        p.write_text(p.read_text().replace('model_provider="modelmonitor"','model_provider="external"'))
        self.assertFalse(self.recovery.restore()['restored'])
        self.assertTrue(self.recovery.file.exists())
        self.assertTrue(self.recovery.restore(True)['restored'])
        self.assertIn('external',p.read_text())

    def test_relay_requires_local_token_and_keeps_upstream_key_private(self):
        url=self.relay.base+'/v1/responses'
        data={'input':[{'role':'user','content':'(1) test'}]}
        self.assertEqual(requests.post(url,json=data).status_code,401)
        response=requests.post(url,json=data,headers={'Authorization':'Bearer '+self.relay.token})
        self.assertEqual(response.status_code,200)
        self.assertEqual(self.mock.headers[-1]['Authorization'],'Bearer upstream-secret')
        self.assertEqual(self.mock.bodies[-1],data)

    @unittest.skipUnless(os.name=='nt','Windows DPAPI')
    def test_windows_recovery_encryption_roundtrip(self):
        encrypted=dpapi(b'sensitive-reference')
        self.assertNotIn(b'sensitive-reference',encrypted)
        self.assertEqual(dpapi(encrypted,True),b'sensitive-reference')

    def test_pasted_base_owns_the_version_and_complete_urls_are_idempotent(self):
        host = 'https://ark.cn-beijing.volces.com'
        for protocol, suffix in [('openai-responses','/responses'), ('openai-chat','/chat/completions'),
                                 ('anthropic-messages','/messages')]:
            for path in ('/api/plan/v3', '/v1', '/api/v1', '/v1beta', '/custom/prefix', ''):
                with self.subTest(protocol=protocol, path=path):
                    expected = host + path + suffix
                    self.assertEqual(endpoint_url(host + path, protocol), expected)
                    self.assertEqual(endpoint_url(host + path + '/', protocol), expected)
                    self.assertEqual(endpoint_url(expected + '/', protocol), expected)
                    self.assertEqual(endpoint_url(expected, protocol), expected)

    def test_endpoint_validation(self):
        self.assertEqual(endpoint_url('https://example.com/v1','openai-chat'),'https://example.com/v1/chat/completions')
        with self.assertRaisesRegex(ValueError,'https_required'):endpoint_url('http://example.com','openai-chat')
        with self.assertRaisesRegex(ValueError,'protocol_path_mismatch'):endpoint_url('https://example.com/v1/messages','openai-chat')
        for wrong in ('example.com/v3','https://example.com:invalid','https://example.com/v3?test=1',
                      'https://example.com/v3#section','https://[bad-host','https://example.com/v1?'):
            with self.subTest(url=wrong), self.assertRaisesRegex(ValueError,'invalid_endpoint'):
                endpoint_url(wrong,'openai-responses')

    def test_claude_restore_preserves_other_settings(self):
        relay=Relay({'base_url':self.mock.url,'protocol':'anthropic-messages','api_key':'synthetic'})
        try:
            path=self.root/'.claude/settings.json';path.parent.mkdir()
            before={'env':{'ANTHROPIC_AUTH_TOKEN':'original-synthetic','OTHER':'keep'},'permissions':{'allow':['Read']}}
            path.write_text(json.dumps(before))
            self.recovery.takeover('claude',relay)
            self.assertNotEqual(json.loads(path.read_text())['env']['ANTHROPIC_AUTH_TOKEN'],'original-synthetic')
            self.assertTrue(self.recovery.restore()['restored'])
            self.assertEqual(json.loads(path.read_text()),before)
        finally:relay.close()

    def test_discovery_does_not_expose_key_in_public_inspection(self):
        path=self.root/'.codex/config.toml';path.parent.mkdir()
        path.write_text('model_provider="custom"\nmodel="test"\n[model_providers.custom]\nbase_url="https://example.invalid/v1"\nexperimental_bearer_token="synthetic-private-key"\n')
        self.assertNotIn('synthetic-private-key',json.dumps(self.recovery.inspect()))
        private=self.recovery.discover('codex')
        self.assertEqual(private['api_key'],'synthetic-private-key')
        path.write_text(path.read_text().replace('https://example.invalid/v1','http://127.0.0.1:15721/v1'))
        with self.assertRaisesRegex(ValueError,'connection_required'):self.recovery.discover('codex')


class LifecycleRegressionTests(unittest.TestCase):
    @unittest.skipUnless(os.name=='nt','Windows encrypted recovery record')
    def test_stdio_engine_accepts_commands_after_failed_shutdown(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);home=root/'home';config=home/'.codex/config.toml'
            config.parent.mkdir(parents=True);config.write_text('model_provider="external"\n')
            journal={'client':'codex','changes':[{'path':['model_provider'],
                'before':{'exists':True,'value':'original'},'after':{'exists':True,'value':'modelmonitor'}}]}
            (root/'recovery.enc').write_bytes(dpapi(json.dumps(journal).encode()))
            process=subprocess.Popen([sys.executable,str(ROOT/'engines/kbf/service.py'),'--data',str(root),'--references',str(root/'refs')],
                stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf-8',
                env=dict(os.environ,MODELMONITOR_TEST_HOME=str(home)))
            try:
                self.assertTrue(json.loads(process.stdout.readline())['ready'])
                def call(action):
                    process.stdin.write(json.dumps({'id':1,'action':action,'data':{}})+'\n');process.stdin.flush()
                    line=process.stdout.readline();self.assertTrue(line,'Engine exited before replying')
                    return json.loads(line)['result']
                self.assertFalse(call('shutdown')['restored'])
                self.assertIsNone(process.poll())
                self.assertTrue(call('bootstrap')['clients']['recovery_pending'])
                self.assertTrue(call('restore_preserve')['restored'])
                self.assertTrue(call('shutdown')['restored'])
                process.wait(timeout=5)
                self.assertEqual(process.returncode,0)
            finally:
                if process.poll() is None:process.kill();process.wait(timeout=5)
                for stream in (process.stdin,process.stdout,process.stderr):stream.close()

    def test_sse_first_event_arrives_before_upstream_finishes(self):
        for chunked in (False,True):
            with self.subTest(chunked=chunked):
                release=threading.Event();first_seen=threading.Event();result={}
                first=b'data: first\n\n';last=b'data: last\n\n'
                class Handler(BaseHTTPRequestHandler):
                    protocol_version='HTTP/1.1'
                    def log_message(self,*a):pass
                    def do_POST(self):
                        self.rfile.read(int(self.headers['Content-Length']))
                        self.send_response(200);self.send_header('Content-Type','text/event-stream')
                        self.send_header('Transfer-Encoding','chunked') if chunked else self.send_header('Content-Length',str(len(first)+len(last)))
                        self.end_headers()
                        def send(data):
                            self.wfile.write((f'{len(data):x}\r\n'.encode()+data+b'\r\n') if chunked else data);self.wfile.flush()
                        send(first);release.wait(3);send(last)
                        if chunked:self.wfile.write(b'0\r\n\r\n');self.wfile.flush()
                upstream=ThreadingHTTPServer(('127.0.0.1',0),Handler)
                threading.Thread(target=upstream.serve_forever,daemon=True).start()
                relay=Relay({'base_url':f'http://127.0.0.1:{upstream.server_port}','protocol':'openai-responses','api_key':'synthetic'})
                def receive():
                    try:
                        with requests.post(relay.base+'/v1/responses',json={'stream':True},
                            headers={'Authorization':'Bearer '+relay.token},stream=True,timeout=4) as response:
                            parts=response.iter_content(1);prefix=next(parts);first_seen.set()
                            result['body']=prefix+b''.join(parts)
                    except Exception as exc:result['error']=str(exc)
                thread=threading.Thread(target=receive,daemon=True);thread.start()
                try:
                    arrived=first_seen.wait(1)
                    release.set();thread.join(4)
                    self.assertTrue(arrived,'Relay buffered SSE until the upstream response ended')
                    self.assertEqual(result.get('body'),first+last,result)
                finally:
                    release.set();thread.join(4);relay.close();upstream.shutdown();upstream.server_close()


if __name__=='__main__': unittest.main()

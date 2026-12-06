"""Requirement-level regressions, independent of live API credentials."""
import json
import sys
import tempfile
import time
import unittest
import requests
from pathlib import Path
from unittest.mock import patch

ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT/'engines/kbf'))
from core import Store,environment,kbf,score
from service import App,Usage
from connections import Relay,Recovery
from test_product import MockUpstream,reference,answers


class RequirementTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.app=App(self.root/'data',ROOT/'resources/references',self.root/'home',codec=lambda b,decrypt=False:b)
        self.rid=next(iter(self.app.store.bundled_ids))

    def tearDown(self):
        self.app.close();self.app.store.db.close();self.temp.cleanup()

    def test_all_published_baselines_match_original_scorer_without_user_calibration(self):
        self.assertEqual(self.app.store.list('calibration'),[])
        for rid in self.app.store.bundled_ids:
            with self.subTest(reference=rid):
                ref=self.app.store.reference(rid)
                values=[kbf.probe_consensus(p) for p in ref['probes']]
                expected={'SAME':'Match','DIFF':'No match'}.get(score(values,ref)['verdict'])
                result=self.app.store.evaluate(rid,values,environment('api'))
                self.assertEqual(result['match'],expected)
                self.assertEqual(result['calibration_source'],'published-kbf-api-self-test')
                self.assertIn('conditions-incomplete',result['limitation'])

    def test_published_api_calibration_does_not_authorize_chat(self):
        ref=self.app.store.reference(self.rid)
        values=[kbf.probe_consensus(p) for p in ref['probes']]
        result=self.app.store.evaluate(self.rid,values,environment('manual'))
        self.assertEqual(result['status'],'needs_calibration')
        self.assertIsNone(result['match'])

    def test_paste_v2_all_44_references_match_and_reject_without_network_or_enrollment(self):
        """Acceptance: actual paste endpoint, no environment form or user calibration."""
        with patch('service.requests.post') as post:
            for rid in self.app.store.bundled_ids:
                with self.subTest(reference=rid):
                    ref=self.app.store.reference(rid)
                    values=[kbf.probe_consensus(p) for p in ref['probes']]
                    text='\n'.join(f'({i+1}) {v}' for i,v in enumerate(values))
                    before=self.app.store.reference(rid)
                    good=self.app.manual({'reference':rid,'text':text,'input_profile':'paste-v2'})
                    self.assertEqual(good['match'],'Match')
                    self.assertEqual(good['calibration_source'],'reference-self-test')
                    self.assertIn('not individually validated',good['limitation'])
                    cal=self.app.store.get('calibration',good['calibration'])
                    self.assertEqual({k:cal[k] for k in ('total','hamming')},self.app.store.published_baseline(rid))
                    bad=[]
                    for p in ref['probes']:
                        lo,hi=kbf.DOMAIN_RANGES[p['domain']]
                        bad.append(lo if not kbf.check_match(kbf.probe_consensus(p),lo,p['domain']) else hi)
                    self.assertEqual(score(bad,ref)['verdict'],'DIFF')
                    text='\n'.join(f'({i+1}) {v}' for i,v in enumerate(bad))
                    different=self.app.manual({'reference':rid,'text':text,'input_profile':'paste-v2'})
                    self.assertEqual(different['match'],'No match')
                    self.assertEqual(good['calibration'],different['calibration'])
                    self.assertEqual(self.app.store.reference(rid),before)
            post.assert_not_called()

    def test_paste_v2_ignores_supplied_environment_and_target_calibration(self):
        ref=self.app.store.reference(self.rid)
        text='\n'.join(f'({i+1}) {kbf.probe_consensus(p)}' for i,p in enumerate(ref['probes']))
        report=self.app.manual({'reference':self.rid,'text':text,'input_profile':'paste-v2',
            'calibration':'nonexistent-target-calibration','environment':{'client':'invented'},'declared_model':'invented'})
        self.assertEqual(report['match'],'Match');self.assertIsNone(report['connection'])
        self.assertNotIn('invented',str(report))
        reread=self.app.dispatch('reanalyze',{'id':report['id']})
        self.assertEqual(reread['metrics']['matching_rate'],1.0);self.assertNotIn('match',reread);self.assertEqual(reread['calibration'],report['calibration'])

    def test_paste_v2_requires_valid_reference_self_test_and_coverage(self):
        for statistics in (None,{'total':0,'hamming':0},{'total':20,'hamming':20},{'total':9,'hamming':0}):
            ref=reference();ref['target_results']={} if statistics is None else {'model':statistics}
            rid=self.app.store.import_reference(ref)
            report=self.app.manual({'reference':rid,'text':answers(),'input_profile':'paste-v2'})
            self.assertEqual(report['status'],'needs_calibration');self.assertIsNone(report['match'])
        rid=self.app.store.import_reference(reference())
        partial=self.app.manual({'reference':rid,'text':answers(9),'input_profile':'paste-v2'})
        self.assertEqual(partial['status'],'insufficient_answers');self.assertIsNone(partial['match'])
        with self.assertRaisesRegex(ValueError,'environment_unknown'):
            self.app.store.calibrate(rid,[10.]*20,environment('manual',{'input_profile':'paste-v2'}),'target')

    def test_paste_v2_uses_generated_self_test_without_promoting_source(self):
        ref=reference();ref.pop('target_results')
        rid,cal=self.app.store.publish_generated(ref,[10.]*20,environment('api'),'user-confirmed-api-reference',
                                                {'purpose':'baseline','source_note':'synthetic current connection'})
        report=self.app.manual({'reference':rid,'text':answers(),'input_profile':'paste-v2'})
        self.assertEqual(report['match'],'Match');self.assertEqual(report['baseline_purpose'],'baseline')
        asset=self.app.store.export_asset(rid)
        self.assertEqual(len(asset['calibrations']),1)
        self.assertEqual(asset['calibrations'][0]['id'],cal['id'])
        self.app.store.import_asset(asset)

    def test_paste_v2_handles_markdown_prose_and_identifies_ambiguous_lines(self):
        rid=self.app.store.import_reference(reference())
        text='以下是回答：\n```text\n'+ '\n'.join(f'- **({i+1})** `10`' for i in range(20))+'\n```\n回答完毕。'
        report=self.app.manual({'reference':rid,'text':text,'input_profile':'paste-v2'})
        self.assertEqual(report['match'],'Match');self.assertEqual(report['integrity']['ignored'],2)
        check=self.app.manual({'reference':rid,'text':text+'\n42','check_only':True})
        self.assertTrue(check['blocked']);self.assertEqual(check['ambiguous_lines'],[25])
        for extra in ('\n(1) 10','\n(21) 10','\n| 1 | 10 |'):
            with self.assertRaisesRegex(ValueError,'numbering_conflict'):
                self.app.manual({'reference':rid,'text':text+extra,'input_profile':'paste-v2'})

    def test_task_confirmation_rejects_changes_without_network(self):
        data=dict(reference=self.rid,kind='audit',base_url='https://example.invalid',api_key='synthetic',
            model='test',protocol='openai-chat',consent=True,request_limit=3,token_limit=10000)
        data['confirmation']=self.app.estimate(data)['confirmation']
        for key,value in [('model','different'),('api_key','different'),('request_limit',4),('purpose','baseline')]:
            with self.subTest(key=key),patch('service.requests.post') as post:
                with self.assertRaisesRegex(ValueError,'confirmation_changed'):
                    self.app.start(dict(data,**{key:value}))
                post.assert_not_called()

    def test_paste_entry_does_not_match_user_environment_or_api_baseline(self):
        ref=self.app.store.reference(self.rid)
        text='\n'.join(f'({i+1}) {kbf.probe_consensus(p)}' for i,p in enumerate(ref['probes']))
        env={'client':'Codex','reasoning':'high','context':'fresh','tools':'noTools'}
        cal=self.app.manual({'reference':self.rid,'text':text,'environment':env,'trusted':True,'source_note':'legacy fixture'},calibrate=True)
        report=self.app.manual({'reference':self.rid,'text':text,'input_profile':'paste-v1',
                               'environment':env,'calibration':cal['id'],'declared_model':'ignored'})
        self.assertEqual(report['status'],'needs_calibration');self.assertIsNone(report['match'])
        self.assertEqual(report['environment'],{'mode':'manual','template':'chat-numbered-v2','input_profile':'paste-v1'})
        self.assertIsNone(report['connection']);self.assertNotIn('high',str(report['environment']))
        api=self.app.store.resolve_calibration(self.rid,environment('api'))
        second=self.app.manual({'reference':self.rid,'text':text,'input_profile':'paste-v1','calibration':api['id']})
        self.assertIsNone(second['match']);self.assertEqual(second['status'],'needs_calibration')

    def test_paste_draft_edit_preserves_legacy_metadata_and_old_report(self):
        session=self.app.dispatch('manual_session_create',{'reference':self.rid,'environment':{'client':'legacy'}})
        self.app.dispatch('draft_save',{'reference':self.rid,'session':session['id'],'text':'old','calibration':'legacy-cal'})
        self.app.dispatch('draft_save',{'reference':self.rid,'session':session['id'],'text':'new'})
        saved=self.app.dispatch('draft_load',{'reference':self.rid,'session':session['id']})
        self.assertEqual(saved['environment'],{'client':'legacy'})
        self.assertEqual(saved['calibration'],'legacy-cal');self.assertEqual(saved['text'],'new')
        report=self.app.manual({'reference':self.rid,'session':session['id'],'text':'(1) 10','input_profile':'paste-v1'})
        self.assertEqual(report['manual_task'],session['id'])
        self.assertNotIn('client',report['environment'])

    def test_paste_profile_cannot_create_unverified_calibration(self):
        rid=self.app.store.import_reference(reference())
        with self.assertRaisesRegex(ValueError,'environment_unknown'):
            self.app.store.calibrate(rid,[10.]*20,environment('manual',{'input_profile':'paste-v1'}),'fixture')
        self.assertEqual(self.app.store.list('calibration'),[])

    def test_manual_tasks_separate_text_and_environment_and_bind_report(self):
        a=self.app.dispatch('manual_session_create',{'reference':self.rid})
        b=self.app.dispatch('manual_session_create',{'reference':self.rid})
        self.app.dispatch('draft_save',{'reference':self.rid,'session':a['id'],'text':'(1) 10','environment':{'client':'A'}})
        self.app.dispatch('draft_save',{'reference':self.rid,'session':b['id'],'text':'(2) 20','environment':{'client':'B'}})
        self.assertEqual(self.app.dispatch('draft_load',{'reference':self.rid,'session':a['id']})['text'],'(1) 10')
        self.assertEqual(self.app.dispatch('draft_load',{'reference':self.rid,'session':b['id']})['environment']['client'],'B')
        report=self.app.manual({'reference':self.rid,'session':a['id'],'text':'(1) 10'})
        self.assertEqual(report['manual_task'],a['id'])
        other=next(r for r in self.app.store.bundled_ids if r!=self.rid)
        with self.assertRaisesRegex(ValueError,'session_reference_mismatch'):
            self.app.dispatch('draft_load',{'reference':other,'session':a['id']})

    def test_legacy_draft_migration_preserves_original(self):
        self.app.dispatch('draft_save',{'reference':self.rid,'text':'legacy text'})
        session=self.app.dispatch('manual_session_create',{'reference':self.rid,'migrate_legacy':True})
        self.assertEqual(session['text'],'legacy text')
        self.assertEqual(self.app.dispatch('draft_load',{'reference':self.rid})['text'],'legacy text')

    def test_manual_prompt_contains_chat_and_no_tool_requirements(self):
        text=self.app.dispatch('questions',{'reference':self.rid})['text']
        self.assertIn('Do not write files',text)
        self.assertIn('original global question numbers',text)

    def test_chat_relay_and_metadata_do_not_retain_prompts_or_keys(self):
        import requests
        mock=MockUpstream()
        relay=Relay({'base_url':mock.url,'api_key':'upstream-secret','protocol':'openai-chat'})
        try:
            response=requests.post(relay.base+'/v1/chat/completions',headers={'Authorization':'Bearer '+relay.token,'X-ModelMonitor-Probe':'1'},
                json={'model':'declared-test','stream':False,'messages':[{'role':'user','content':'private-code-sentinel'}]},timeout=5)
            self.assertEqual(response.status_code,200)
            event=relay.observations()[0]
            self.assertEqual(event['kind'],'probe')
            self.assertEqual(event['model'],'declared-test')
            self.assertEqual(event['status'],200)
            self.assertNotIn('private-code-sentinel',json.dumps(event))
            self.assertNotIn('upstream-secret',json.dumps(event))
        finally:relay.close();mock.close()

    def test_claude_rejects_chat_protocol_before_editing(self):
        relay=Relay({'base_url':'https://example.invalid','api_key':'synthetic','protocol':'openai-chat'})
        try:
            with self.assertRaisesRegex(ValueError,'unsupported_protocol'):
                self.app.recovery.takeover('claude',relay)
            self.assertFalse(self.app.recovery.paths()['claude'].exists())
        finally:relay.close()

    def test_unreachable_original_local_relay_is_separate_from_restoration(self):
        result=Recovery.availability('http://127.0.0.1:1')
        self.assertEqual(result['state'],'unreachable')
        self.assertFalse(result['model_request_sent'])
        self.assertEqual(Recovery.availability('https://example.invalid')['state'],'not_checked')

    def test_source_provenance_is_retained_in_generated_transaction(self):
        rid,cal=self.app.store.publish_generated(reference(),[10.]*20,environment('api'),'user-baseline',
            {'purpose':'baseline','source_note':'synthetic test'})
        self.assertEqual(self.app.store.metadata(rid)['purpose'],'baseline')
        self.assertEqual(cal['provenance']['source_note'],'synthetic test')

    def test_reference_asset_migrates_calibration_and_provenance_without_history(self):
        from core import METHOD
        meta={'purpose':'baseline','source_note':'synthetic migration','method':METHOD,
              'generation':{'rounds':2,'quota':7,'layout_passes':1,'batch_size':10},
              'contrast':{'model':'comparison','protocol':'openai-chat','endpoint_host':'example.invalid'}}
        rid,_=self.app.store.publish_generated(reference(),[10.]*20,environment('api'),'fixture',meta)
        before=self.app.store.evaluate(rid,[10.]*20,environment('api'))
        asset=self.app.dispatch('reference_export',{'reference':rid,'bundle':True})
        self.assertEqual(asset['reference_id'],rid)
        self.assertNotIn('diagnostic',asset);self.assertNotIn('statistics',asset)
        self.assertNotIn('values',asset);self.assertNotIn('api_key',json.dumps(asset))
        other=Store(self.root/'other',self.root/'empty')
        try:
            self.assertEqual(other.import_reference(asset),rid)
            self.assertEqual(other.metadata(rid)['generation'],meta['generation'])
            self.assertEqual(other.metadata(rid)['contrast'],meta['contrast'])
            self.assertEqual(other.evaluate(rid,[10.]*20,environment('api'))['match'],before['match'])
            ids=[c['id'] for c in other.list('calibration')]
            other.import_reference(asset)
            self.assertEqual([c['id'] for c in other.list('calibration')],ids)
        finally:other.db.close()
        reopened=Store(self.root/'other',self.root/'empty')
        try:
            self.assertEqual(reopened.reference(rid),reference())
            self.assertEqual(reopened.metadata(rid)['source_note'],'synthetic migration')
            self.assertEqual(len(reopened.list('calibration')),1)
        finally:reopened.db.close()

    def test_reimported_bundled_reference_remains_bundled_after_restart(self):
        ref=self.app.store.reference(self.rid)
        asset=self.app.store.export_asset(self.rid)
        self.app.store.import_reference(asset)
        self.app.store.import_reference(ref)
        reopened=Store(self.root/'data',ROOT/'resources/references')
        try:
            row=next(r for r in reopened.catalog() if r['id']==self.rid)
            self.assertEqual(row['source'],'bundled')
            self.assertEqual(reopened.reference(self.rid),ref)
        finally:reopened.db.close()

    def test_invalid_asset_never_publishes_partial_reference(self):
        import copy
        rid=self.app.store.import_reference(reference())
        self.app.store.calibrate(rid,[10.]*20,environment('api'),'fixture')
        good=self.app.store.export_asset(rid)
        for field in ('hash','count','environment','secret','nested_secret'):
            asset=copy.deepcopy(good)
            if field=='hash':asset['reference_id']='wrong'
            elif field=='count':asset['calibrations'][0]['hamming']=999
            elif field=='environment':asset['calibrations'][0]['environment']['temperature']=2
            elif field=='secret':asset['metadata']['api_key']='must-never-import'
            else:asset['metadata']['contrast']={'api_key':'must-never-import'}
            other=Store(self.root/field,self.root/'empty')
            try:
                with self.assertRaisesRegex(ValueError,'invalid_reference'):other.import_reference(asset)
                self.assertEqual(other.catalog(),[])
                self.assertEqual(other.list('calibration'),[])
                self.assertEqual(other.list('reference_metadata'),[])
            finally:other.db.close()

    def test_asset_import_preserves_existing_metadata_and_old_method_is_inactive(self):
        from core import METHOD
        rid=self.app.store.import_reference(reference())
        self.app.store.calibrate(rid,[10.]*20,environment('api'),'fixture')
        self.app.store.put('reference_metadata',{'id':rid,'purpose':'baseline','source_note':'local source'})
        asset=self.app.store.export_asset(rid)
        asset['metadata']['source_note']='foreign source'
        asset['calibrations'][0]['method']='old-method'
        self.app.store.import_reference(asset)
        self.assertEqual(self.app.store.metadata(rid)['source_note'],'local source')
        old=next(c for c in self.app.store.list('calibration') if c['method']=='old-method')
        report=self.app.store.evaluate(rid,[10.]*20,environment('api'),old['id'])
        self.assertEqual(report['status'],'environment_mismatch');self.assertIsNone(report['match'])
        self.assertEqual(self.app.dispatch('reference_export',{'reference':rid}),reference())

    def test_generation_confirmation_records_all_settings_without_credentials(self):
        data=dict(reference=self.rid,kind='generate',base_url='https://example.invalid',api_key='secret-sentinel',
                  model='primary',protocol='openai-chat',generation_rounds=2,generation_quota=7,layout_passes=1,
                  source_note='trusted synthetic source',purpose='baseline',input_price=1,output_price=2,
                  contrast_id='other',contrast={'base_url':'https://contrast.invalid','api_key':'other-secret-sentinel',
                    'protocol':'openai-responses','model':'comparison'})
        result=self.app.estimate(data);snapshot=result['summary']
        self.assertEqual(snapshot['generation'],{'rounds':2,'quota':7,'layout_passes':1,'batch_size':10})
        self.assertEqual(snapshot['source_note'],data['source_note'])
        self.assertEqual(snapshot['contrast']['model'],'comparison')
        self.assertEqual(snapshot['stages'],['strategy_probe','generation','contrast','layout_filter','calibration'])
        self.assertNotIn('secret-sentinel',json.dumps(result))
        self.assertIsNone(result['minimum_requests']);self.assertIsNone(result['estimated_ceiling_usd'])

    def test_known_usage_settles_reservation_unknown_usage_retains_it(self):
        usage=Usage({'token_limit':10000})
        usage.admit({'max_tokens':1000})
        self.assertGreaterEqual(usage.estimated,1000)
        usage.record({'usage':{'prompt_tokens':10,'completion_tokens':5}})
        self.assertEqual(usage.estimated,15)
        usage.admit({'max_tokens':1000})
        reserved=usage.estimated
        usage.record({})
        self.assertEqual(usage.estimated,reserved)
        self.assertTrue(usage.unknown)
        self.assertIsNone(usage.public({'input_price':1,'output_price':1})['estimated_cost'])

    def test_anthropic_cache_usage_is_included(self):
        usage=Usage({'token_limit':10000});usage.admit({'max_tokens':1000})
        usage.record({'usage':{'input_tokens':10,'output_tokens':5,'cache_read_input_tokens':20,'cache_creation_input_tokens':30}})
        self.assertEqual(usage.public()['reported_tokens'],65)
        self.assertEqual(usage.estimated,65)

    def test_connection_baseline_does_not_silently_replace_published_reference(self):
        ref=self.app.store.reference(self.rid)
        values=[kbf.probe_consensus(p) for p in ref['probes']]
        self.app.store.calibrate(self.rid,values,environment('api'),'current-connection',{'purpose':'baseline'})
        report=self.app.store.evaluate(self.rid,values,environment('api'))
        self.assertEqual(report['calibration_source'],'published-kbf-api-self-test')
        self.assertEqual(report['baseline_purpose'],'published-reference')

    def test_inapplicable_calibration_is_rejected_before_paid_requests(self):
        ref=self.app.store.reference(self.rid)
        values=[kbf.probe_consensus(p) for p in ref['probes']]
        cal=self.app.store.calibrate(self.rid,values,environment('api',{'protocol':'openai-responses'}),'fixture')
        data=dict(reference=self.rid,kind='audit',base_url='https://example.invalid',api_key='synthetic',
            model='test',protocol='openai-chat',calibration=cal['id'],consent=True)
        estimate=self.app.estimate(data);self.assertFalse(estimate['baseline_available'])
        with patch('service.requests.post') as post:
            with self.assertRaisesRegex(ValueError,'needs_calibration'):
                self.app.start(dict(data,confirmation=estimate['confirmation']))
            post.assert_not_called()

    def test_strategy_probe_is_in_budget_and_stage_totals(self):
        mock=MockUpstream()
        rid=self.app.store.import_reference(reference())
        self.app.store.calibrate(rid,[10.]*20,environment('api'),'fixture')
        data=dict(reference=rid,kind='audit',base_url=mock.url,api_key='synthetic',model='test',protocol='openai-chat',
            consent=True,request_limit=10,token_limit=100000)
        from connections import endpoint_url
        kbf.THINKING_STRATEGY_CACHE.pop((endpoint_url(mock.url,'openai-chat'),'openai-chat','test'),None)
        def discovery(protocol,model,base,key,temp,**kwargs):
            kbf.requests.post(base,headers={},json={'messages':[{'role':'user','content':'(1) probe'}],'max_tokens':100})
            return 'bare'
        try:
            data['confirmation']=self.app.estimate(data)['confirmation']
            with patch.object(kbf,'discover_thinking_strategy',discovery):
                task=self.app.start(data)
                deadline=time.monotonic()+10
                while time.monotonic()<deadline:
                    task=self.app.store.get('task',task['id'])
                    if task['status']!='running':break
                    time.sleep(.02)
            self.assertEqual(task['status'],'complete')
            self.assertEqual(task['usage']['requests'],3)
            self.assertEqual(task['usage']['stages']['strategy_probe']['requests'],1)
            self.assertEqual(task['usage']['stages']['audit']['requests'],2)
        finally:mock.close()

    def test_optional_layout_filter_runs_before_publishing_connection_baseline(self):
        import generate_probes as generator
        mock=MockUpstream()
        def domain(*args,**kwargs):return reference(10)['probes'],{}
        def filter_layout(resolved,file,model,**kwargs):
            ref=json.loads(file.read_text('utf-8'))
            ref['layout_filter']={'passes':kwargs['passes'],'batch_size':10}
            file.write_text(json.dumps(ref),'utf-8');return 0
        data=dict(reference=self.rid,kind='generate',base_url=mock.url,api_key='synthetic',model='test',protocol='openai-chat',
            consent=True,purpose='baseline',source_note='current connection, not authenticated',request_limit=100,token_limit=1000000,layout_passes=1,generation_rounds=2,generation_quota=7)
        try:
            data['confirmation']=self.app.estimate(data)['confirmation']
            with patch.object(generator,'generate_domain',domain),patch.object(generator,'layout_filter',filter_layout),patch.object(kbf,'discover_thinking_strategy',return_value='bare'):
                task=self.app.start(data)
                deadline=time.monotonic()+10
                while time.monotonic()<deadline:
                    task=self.app.store.get('task',task['id'])
                    if task['status']!='running':break
                    time.sleep(.02)
            self.assertEqual(task['status'],'complete')
            ref=self.app.store.reference(task['new_reference'])
            self.assertEqual(ref['layout_filter']['passes'],1)
            self.assertEqual(task['confirmed_settings']['generation']['rounds'],2)
            self.assertEqual(task['confirmed_settings']['generation']['quota'],7)
            self.assertEqual(self.app.store.metadata(task['new_reference'])['generation']['layout_passes'],1)
            self.assertEqual(self.app.store.metadata(task['new_reference'])['purpose'],'baseline')
        finally:mock.close()

    def test_contrast_uses_independent_endpoint_and_credentials_and_is_metered(self):
        import generate_probes as generator
        from connections import endpoint_url
        primary=MockUpstream();contrast=MockUpstream()
        def generate(resolved,model,domain,cfg,**kwargs):
            other=kwargs['contrast_resolved']
            for endpoint,target in [(resolved,model),(other,kwargs['contrast_model'])]:
                kbf.requests.post(endpoint.api_base,headers={'Authorization':'Bearer '+endpoint.api_key},json={
                    'model':target,'messages':[{'role':'user','content':'(1) synthetic'}],'max_tokens':100})
            return reference(10)['probes'],{}
        data=dict(reference=self.rid,kind='generate',base_url=primary.url,api_key='primary-synthetic-key',model='primary',protocol='openai-chat',
            consent=True,purpose='baseline',request_limit=100,token_limit=1000000,contrast_id='synthetic-contrast',
            contrast={'base_url':contrast.url,'api_key':'contrast-synthetic-key','model':'contrast','protocol':'openai-chat'})
        try:
            data['confirmation']=self.app.estimate(data)['confirmation']
            with patch.object(generator,'generate_domain',generate),patch.object(kbf,'discover_thinking_strategy',return_value='bare'):
                task=self.app.start(data);deadline=time.monotonic()+10
                while time.monotonic()<deadline:
                    task=self.app.store.get('task',task['id'])
                    if task['status']!='running':break
                    time.sleep(.02)
            self.assertEqual(task['status'],'complete')
            self.assertGreater(contrast.calls,0)
            self.assertTrue(all(h.get('Authorization')=='Bearer contrast-synthetic-key' for h in contrast.headers))
            self.assertEqual(task['usage']['stages']['contrast']['requests'],contrast.calls)
            self.assertEqual(task['usage']['requests'],primary.calls+contrast.calls)
            self.assertIsNone(task['usage']['estimated_cost'])
        finally:primary.close();contrast.close()

if __name__=='__main__':unittest.main()


class ClientWorkflowTests(unittest.TestCase):
    """Client-only acceptance with temporary configurations and loopback calls."""
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.app=App(self.root/'data',ROOT/'resources/references',self.root/'home',codec=lambda b,decrypt=False:b)
        self.mock=None

    def tearDown(self):
        self.app.recovery.restore(True)
        self.app.close();self.app.store.db.close()
        if self.mock:self.mock.close()
        self.temp.cleanup()

    def configure(self,client='codex',base='https://example.invalid/v1',model='original-model',key='synthetic-original'):
        path=self.app.recovery.paths()[client];path.parent.mkdir(parents=True,exist_ok=True)
        if client=='codex':
            path.write_text('model_provider="original"\nmodel='+json.dumps(model)+'\n[model_providers.original]\nbase_url='+json.dumps(base)+'\nwire_api="responses"\nexperimental_bearer_token='+json.dumps(key)+'\n',encoding='utf-8')
        else:
            path.write_text(json.dumps({'env':{'ANTHROPIC_BASE_URL':base,'ANTHROPIC_API_KEY':key,'ANTHROPIC_MODEL':model},'permissions':{'allow':['Read']}}),encoding='utf-8')
        return path

    def test_client_reference_binding_and_confirmation_are_enforced_before_calls(self):
        self.configure(model='claude-sonnet-4-6')
        config={'base_url':'https://example.invalid/v1','api_key':'synthetic','model':'claude-sonnet-4-6','protocol':'openai-responses'}
        self.app.dispatch('proxy_start',config)
        self.app.dispatch('takeover',{'client':'codex','consent':True})
        refs=self.app.store.catalog()
        sonnet=next(r['id'] for r in refs if r['model']=='anthropic/claude-sonnet-4.6')
        fable=next(r['id'] for r in refs if r['model']=='anthropic/claude-fable-5.1')
        data=dict(config,kind='audit',via_proxy=True,task_origin='clients',reference=sonnet)
        with patch('service.requests.post') as post:
            good=self.app.estimate(data)
            self.assertEqual(good['summary']['reference_model'],'anthropic/claude-sonnet-4.6')
            self.assertEqual(good['summary']['model'],'claude-sonnet-4-6')
            wrong=dict(data,reference=fable,consent=True,confirmation=good['confirmation'])
            with self.assertRaisesRegex(ValueError,'reference_model_confirmation_required'):
                self.app.start(wrong)
            explicit=self.app.estimate(dict(wrong,reference_confirmed=True))
            self.assertNotEqual(explicit['confirmation'],good['confirmation'])
            self.assertTrue(explicit['summary']['reference_confirmed'])
            with self.assertRaisesRegex(ValueError,'reference_required'):
                self.app.estimate(dict(data,reference=''))
            post.assert_not_called()

    def test_task_origins_cannot_execute_another_pages_operations(self):
        ref=next(iter(self.app.store.bundled_ids))
        base={'reference':ref,'base_url':'https://example.invalid','model':'qa-model','protocol':'openai-chat'}
        for extra in [dict(task_origin='api',kind='generate'),dict(task_origin='api',kind='audit',via_proxy=True),
                      dict(task_origin='clients',kind='audit'),dict(task_origin='maintenance',kind='audit')]:
            with self.subTest(extra=extra),self.assertRaisesRegex(ValueError,'task_origin_mismatch'):
                self.app.estimate(dict(base,**extra))

    def test_reuse_prefills_models_without_exposing_credentials(self):
        for client in ('codex','claude'):
            with self.subTest(client=client):
                path=self.configure(client);before=path.read_bytes()
                row=next(c for c in self.app.recovery.inspect()['clients'] if c['client']==client)
                self.assertEqual(row['model'],'original-model');self.assertEqual(row['missing'],[])
                self.assertNotIn('synthetic-original',json.dumps(row))
                prepared=self.app.recovery.prepare(client,{},row['configuration_id'])
                self.assertEqual(prepared['api_key'],'synthetic-original')
                self.assertEqual(path.read_bytes(),before)

    def test_local_relay_supplement_preserves_original_and_rejects_placeholder(self):
        path=self.configure(base='http://127.0.0.1:15721/v1',key='placeholder')
        before=path.read_bytes();row=self.app.recovery.inspect()['clients'][0]
        self.assertTrue(row['local_original']);self.assertIn('api_key',row['missing'])
        with self.assertRaisesRegex(ValueError,'connection_required'):
            self.app.recovery.prepare('codex',{'base_url':'https://real.invalid/v1'},row['configuration_id'])
        prepared=self.app.recovery.prepare('codex',{'base_url':'https://real.invalid/v1','api_key':'synthetic-real'},row['configuration_id'])
        self.assertEqual(prepared['model'],'original-model');self.assertEqual(prepared['api_key'],'synthetic-real')
        self.assertEqual(path.read_bytes(),before)

    def test_changed_upstream_never_reuses_old_credential(self):
        self.configure()
        with self.assertRaisesRegex(ValueError,'connection_required'):
            self.app.recovery.prepare('codex',{'base_url':'https://other.invalid/v1'})

    def test_preview_configuration_change_blocks_before_writing(self):
        path=self.configure();snapshot=self.app.recovery.configuration_id('codex')
        path.write_text(path.read_text()+'\n# external change\n',encoding='utf-8')
        before=path.read_bytes()
        with self.assertRaisesRegex(ValueError,'client_configuration_changed'):
            self.app.recovery.prepare('codex',{},snapshot)
        self.app.dispatch('proxy_start',{'base_url':'https://example.invalid/v1','api_key':'synthetic','model':'original-model','protocol':'openai-responses'})
        with self.assertRaisesRegex(ValueError,'client_configuration_changed'):
            self.app.dispatch('takeover',{'client':'codex','consent':True,'configuration_id':snapshot})
        self.assertEqual(path.read_bytes(),before);self.assertFalse(self.app.recovery.journal())

    def test_status_distinguishes_listener_takeover_probe_and_client_request(self):
        self.configure();self.mock=MockUpstream('openai-responses')
        config={'base_url':self.mock.url,'api_key':'synthetic','model':'original-model','protocol':'openai-responses'}
        self.app.dispatch('proxy_start',config)
        rid=next(iter(self.app.store.bundled_ids));audit=dict(config,reference=rid,via_proxy=True,kind='audit',reference_confirmed=True)
        self.assertFalse(self.app.proxy_status()['client_confirmed'])
        with self.assertRaisesRegex(ValueError,'client_not_taken_over'):self.app.estimate(audit)
        self.app.dispatch('takeover',{'client':'codex','consent':True,'configuration_id':self.app.recovery.configuration_id('codex')})
        self.assertTrue(self.app.recovery.inspect()['configuration_intact'])
        self.assertTrue(self.app.estimate(audit)['baseline_available'])
        relay=self.app.relay
        def send(model,probe=False):
            headers={'Authorization':'Bearer '+relay.token}
            if probe:headers['X-ModelMonitor-Probe']='1'
            response=requests.post(relay.base+'/v1/responses',headers=headers,json={'model':model,'input':[{'content':'OK'}]},timeout=5)
            self.assertEqual(response.status_code,200)
        send('original-model',True)
        self.assertFalse(self.app.proxy_status()['client_confirmed'])
        send('original-model')
        state=self.app.proxy_status();self.assertTrue(state['client_confirmed']);self.assertTrue(state['client_request_success'])
        send('another-model')
        self.assertTrue(self.app.proxy_status()['client_model_changed'])
        with self.assertRaisesRegex(ValueError,'client_model_changed'):self.app.estimate(audit)
        self.assertTrue(self.app.recovery.restore()['restored'])
        self.assertFalse(self.app.proxy_status()['client_confirmed'])

    def test_active_external_changes_block_client_audit_but_preserve_restore(self):
        path=self.configure()
        config={'base_url':'https://example.invalid/v1','api_key':'synthetic','model':'original-model','protocol':'openai-responses'}
        self.app.dispatch('proxy_start',config);self.app.dispatch('takeover',{'client':'codex','consent':True})
        path.write_text(path.read_text()+'\n[features]\nkeep=true\n',encoding='utf-8')
        self.assertTrue(self.app.recovery.inspect()['configuration_intact'])
        path.write_text(path.read_text().replace('model_provider="modelmonitor"','model_provider="external"').replace('model_provider = "modelmonitor"','model_provider = "external"'),encoding='utf-8')
        self.assertFalse(self.app.recovery.inspect()['configuration_intact'])
        with self.assertRaisesRegex(ValueError,'client_configuration_changed'):
            self.app.estimate(dict(config,reference=next(iter(self.app.store.bundled_ids)),via_proxy=True,kind='audit'))
        self.assertFalse(self.app.recovery.restore()['restored'])
        self.assertTrue(self.app.recovery.restore(True)['restored']);self.assertIn('keep=true',path.read_text())

    def test_client_relay_preserves_configured_full_endpoint_path(self):
        import urllib.request
        self.mock=MockUpstream('openai-responses')
        endpoint=self.mock.url+'/custom/v1/responses'
        self.app.dispatch('proxy_start',{'base_url':endpoint,'api_key':'synthetic','model':'qa-model','protocol':'openai-responses'})
        relay=self.app.relay
        req=urllib.request.Request(relay.base+'/v1/responses',data=json.dumps({'model':'qa-model','input':[{'content':'OK'}]}).encode(),headers={'Authorization':'Bearer '+relay.token,'Content-Type':'application/json'})
        with patch('connections.requests.post',wraps=requests.post) as forwarded:
            with urllib.request.urlopen(req,timeout=5) as response:self.assertEqual(response.status,200)
            self.assertEqual(forwarded.call_args.args[0],endpoint)

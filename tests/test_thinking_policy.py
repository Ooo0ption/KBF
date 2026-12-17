"""Wire shapes, model aliases and enforced output limits. No external services."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'engines/kbf'))
from audit_budget import make_budget, output_key
from service import Usage
from thinking_policy import EFFORTS, candidates, apply_control


def config(protocol, model, host='fixture.invalid'):
    return dict(protocol=protocol, model=model, base_url='https://'+host+'/v1')


def build(cfg, strategy):
    key='max_output_tokens' if cfg['protocol']=='openai-responses' else 'max_tokens'
    body={key:900,'temperature':0}
    apply_control(strategy,cfg,body)
    return body


class PolicyTests(unittest.TestCase):
    def test_claude_models_and_aliases(self):
        for name in ('claude-opus-5-5','anthropic/claude-opus-5.5-20261202','claude-fable-5.1','claude-mythos-5'):
            cfg=config('anthropic-messages',name)
            for strategy in candidates(cfg):
                body=build(cfg,strategy)
                self.assertEqual(body['output_config'],{'effort':'low'})
                self.assertNotIn('temperature',body)
                self.assertNotIn(body.get('thinking',{}).get('type'),('disabled','between_tools'))
        cfg=config('anthropic-messages','claude-sonnet-5-5')
        self.assertEqual(build(cfg,candidates(cfg)[0]),{'max_tokens':900,'thinking':{'type':'between_tools'},'output_config':{'effort':'low'}})
        for name in ('claude-opus-5','claude-sonnet-4-6','claude-haiku-5.5','unknown'):
            self.assertEqual(candidates(config('anthropic-messages',name))[0],'thinking_disabled')

    def test_explicit_controls_only(self):
        for protocol in ('openai-chat','openai-responses','anthropic-messages'):
            for host in ('api.openai.com','api.deepseek.com','openrouter.ai','ark.cn-beijing.volces.com','fixture.invalid'):
                for name in ('test','gpt-5','kimi-k2','qwen3','claude-opus-5.5'):
                    cfg=config(protocol,name,host)
                    options=candidates(cfg)
                    self.assertLessEqual(len(options),5)
                    for strategy in options:
                        self.assertIn(EFFORTS[strategy],('none','minimal','low'))
                        body=build(cfg,strategy)
                        self.assertTrue({'thinking','enable_thinking','output_config','reasoning_effort','reasoning'} & body.keys())

    def test_chat_and_responses_use_the_correct_limit_and_effort_keys(self):
        for protocol,host,field,key in (
            ('openai-chat','api.openai.com','reasoning_effort','max_completion_tokens'),
            ('openai-chat','openrouter.ai','reasoning','max_tokens'),
            ('openai-responses','api.openai.com','reasoning','max_output_tokens'),
        ):
            cfg=config(protocol,'gpt-5',host)
            self.assertEqual([EFFORTS[s] for s in candidates(cfg)],['none','minimal','low'])
            for strategy in candidates(cfg):
                body=build(cfg,strategy)
                effort=EFFORTS[strategy]
                self.assertEqual(body[field],effort if field=='reasoning_effort' else {'effort':effort})
                if effort!='none': self.assertNotIn('temperature',body)
                self.assertEqual(output_key(body),key)
                self.assertEqual([k for k in body if k.startswith('max_')],[key])
                preflight=Usage({})
                preflight.sample_output_left=227
                preflight.admit(body)
                self.assertEqual(body[key],227)
                plan=make_budget(dict(unknown_usage=False,input_tokens=100,output_tokens=20,reported_tokens=120),1,(4,20))
                audit=Usage({'_audit_budget':plan})
                audit.admit(body)
                self.assertEqual(body[key],20)

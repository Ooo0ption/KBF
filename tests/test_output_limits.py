"""API output limits, retries and metering. No model traffic or credentials."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'engines/kbf'))
from core import kbf
from diagnostics import TaskLog
from service import App, LOCAL, TaskStop, Usage, batches


def reply(data):
    return SimpleNamespace(status_code=200, json=lambda: data)


def message(text='(1) 10', stop='end_turn', tokens=7, thinking=False):
    return reply({'content':([{'type':'thinking'}] if thinking else []) + [{'type':'text', 'text':text}],
                  'stop_reason':stop, 'usage':{'input_tokens':10, 'output_tokens':tokens}})


class OutputLimitsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.app = App(root/'data', root/'bundle', root/'home', codec=lambda b, **kw:b)
        self.addCleanup(self.app.store.db.close)
        self.addCleanup(self.app.close)
        ref = json.loads((ROOT/'resources/references/claude-opus-5.5_20261202.json').read_text())
        self.groups = batches(ref['probes'])
        self.assertEqual([i+1 for i, _ in self.groups[17]], [67])
        self.config = dict(model='fixture', protocol='anthropic-messages', base_url='https://fixture.invalid',
                           api_key='synthetic', _verified_strategy='thinking_disabled')
        self.usage = Usage({})
        self.usage.diagnostics = TaskLog(root, 'limits')
        self.task = {'kind':'audit'}
        self.requests = []
        self.responses = []

        def send(url, **kwargs):
            self.requests.append(kwargs['json'])
            return self.responses.pop(0)
        post = patch('service.requests.post', side_effect=send)
        post.start()
        self.addCleanup(post.stop)
        saved = dict(vars(LOCAL))
        def restore():
            vars(LOCAL).clear()
            vars(LOCAL).update(saved)
        self.addCleanup(restore)
        vars(LOCAL).clear()
        LOCAL.usage, LOCAL.stage, LOCAL.diagnostics = self.usage, 'audit', self.usage.diagnostics

    def fetch(self, number=18):
        return self.app._fetch_group(self.groups[number-1], number-1, self.config, self.task, self.usage)

    def caps(self):
        return [p.get('max_tokens', p.get('max_output_tokens')) for p in self.requests]

    def events(self, name):
        return [e for e in map(json.loads, self.usage.diagnostics.path.read_text().splitlines())
                if e['event']==name]

    def test_claude_thinking_truncation_stops_without_another_call(self):
        self.responses = [message('(', 'max_tokens', 92, thinking=True)]
        with self.assertRaisesRegex(TaskStop, 'thinking_limit'):
            self.fetch()
        self.assertEqual(self.caps(), [90])
        self.assertEqual(self.usage.requests, 1)
        self.assertEqual(self.usage.reported, 102)
        self.assertEqual(self.usage.estimated, 102)
        self.assertAlmostEqual(self.usage.public({'input_price':4,'output_price':20})['estimated_cost'],
                               (10*4 + 92*20)/1e6)
        self.assertEqual([e['output_limit'] for e in self.events('response_meta')], self.caps())
        self.assertFalse(self.events('batch_retry'))
        self.assertEqual([e['probe_indices'] for e in self.events('failed_answer')], ['67'])

    def test_exact_limit_with_normal_stop_is_accepted(self):
        self.responses = [message(tokens=90)]
        self.assertEqual(self.fetch(), [10])
        self.assertEqual(self.caps(), [90])
        self.assertFalse(self.events('batch_retry'))

    def test_no_expansion_for_layout_or_context_errors(self):
        self.responses = [message('(1) 10\n(1) 11'), message(), message('', 'model_context_window_exceeded')]
        self.fetch()
        with self.assertRaisesRegex(ValueError,'response_truncated'):
            self.fetch()
        self.assertEqual(self.caps(), [90]*3)

    def test_truncation_is_terminal(self):
        self.responses = [message('', 'max_tokens', 90)]
        with self.assertRaisesRegex(ValueError, 'response_truncated'):
            self.fetch()
        self.assertEqual(self.caps(), [90])
        self.assertEqual(self.usage.reported, 100)
        self.assertNotIn('_partial_values', self.task)
        self.assertEqual([e['output_limit'] for e in self.events('failed_answer')], [90])

    def test_retry_must_pass_request_budget(self):
        self.usage.limit_requests = 1
        self.responses = [message('(1) 10\n(1) 11')]
        with self.assertRaisesRegex(TaskStop, 'budget_exhausted'):
            self.fetch()
        self.assertEqual(self.caps(), [90])

    def test_chat_and_responses_multiplied_by_actual_batch_size(self):
        self.config['protocol'] = 'openai-chat'
        self.assertEqual(len(self.groups[4]),4)
        text = '\n'.join(f'({i}) 10' for i in range(1,5))
        self.responses = [reply({'choices':[{'finish_reason':'length','message':{'content':text}}]})]
        with self.assertRaisesRegex(ValueError,'response_truncated'):
            self.fetch(5)
        self.config['protocol'] = 'openai-responses'
        self.responses = [reply({'status':'incomplete','incomplete_details':{'reason':'max_output_tokens'}})]
        with self.assertRaisesRegex(ValueError,'response_truncated'):
            self.fetch()
        self.assertEqual(self.caps(), [360,90])
        self.assertNotIn('max_tokens', self.requests[-1])

    def test_discovery_cannot_send_an_expanded_request(self):
        self.responses = [message('','max_tokens',900)]
        ref={'probes':[p for _,p in self.groups[0]]}
        with patch.object(self.app.store, 'reference', return_value=ref):
            with self.assertRaisesRegex(ValueError, 'response_truncated'):
                self.app.strategy(dict(self.config,reference='fixture'))
        self.assertEqual(self.caps(), [900])
        self.assertIsNone(self.usage.sample_output_left)


if __name__=='__main__':
    unittest.main()

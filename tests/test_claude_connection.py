"""Claude third-party connection regressions. All credentials/endpoints are synthetic."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT/'engines/kbf'))
from connections import Recovery
import test_client_relay_protocol as protocol_tests

class ClaudeAuthForwardingTests(unittest.TestCase):
    setUp = protocol_tests.ClientProtocolTests.setUp
    tearDown = protocol_tests.ClientProtocolTests.tearDown
    send = protocol_tests.ClientProtocolTests.send
    def test_bearer_auth_and_client_identity_survive_takeover(self):
        with tempfile.TemporaryDirectory() as tmp:
            home=Path(tmp); recovery=Recovery(home,home,codec=lambda b,decrypt=False:b)
            path=recovery.paths()['claude'];path.parent.mkdir()
            original={'env':{'ANTHROPIC_BASE_URL':f'http://127.0.0.1:{self.upstream.server_port}/api/plan',
                'ANTHROPIC_AUTH_TOKEN':'synthetic-bearer','ANTHROPIC_MODEL':'ark-code-latest',
                'ANTHROPIC_DEFAULT_OPUS_MODEL':'kimi-test','ANTHROPIC_DEFAULT_HAIKU_MODEL':'kimi-test'},
                'permissions':{'allow':['Read']}}
            path.write_text(json.dumps(original))
            connection=recovery.prepare('claude', {'api_key':'synthetic-bearer'})
            self.assertEqual(connection['auth_scheme'],'bearer')
            self.assertNotIn('synthetic-bearer',json.dumps(recovery.inspect()))
            from connections import Relay
            relay=Relay(connection);self.relays.append(relay)
            recovery.takeover('claude',relay)
            try:
                body=b'{"model":"kimi-test","messages":[],"max_tokens":16}'
                response=self.send(relay,'/v1/messages?beta=true',body,{'User-Agent':'claude-cli/test','x-app':'cli','x-api-key':relay.token})
                self.assertEqual(response.status_code,200)
                target,headers,forwarded=self.seen[-1]
                headers={k.lower():v for k,v in headers.items()}
                self.assertEqual(target,'/api/plan/v1/messages?beta=true')
                self.assertEqual(headers['authorization'],'Bearer synthetic-bearer')
                self.assertNotIn('x-api-key',headers)
                self.assertEqual(headers['user-agent'],'claude-cli/test')
                self.assertEqual(headers['x-app'],'cli')
                self.assertEqual(forwarded,body)
                env=json.loads(path.read_text())['env']
                self.assertEqual(env['ANTHROPIC_DEFAULT_OPUS_MODEL'],'kimi-test')
                self.assertEqual(env['ANTHROPIC_DEFAULT_HAIKU_MODEL'],'kimi-test')
            finally:
                self.assertTrue(recovery.restore()['restored'])
            self.assertEqual(json.loads(path.read_text()),original)

class ClaudeConnectionTests(unittest.TestCase):
    def test_auth_mode_and_model_alias_resolution(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);r=Recovery(root,root,codec=lambda b,decrypt=False:b)
            path=r.paths()['claude'];path.parent.mkdir()
            for variable,expected in [('ANTHROPIC_API_KEY','x-api-key'),('ANTHROPIC_AUTH_TOKEN','bearer')]:
                with self.subTest(variable=variable):
                    path.write_text(json.dumps({'model':'sonnet','env':{'ANTHROPIC_BASE_URL':'https://example.invalid/coding',variable:'synthetic', 'ANTHROPIC_DEFAULT_SONNET_MODEL':'kimi-test'}}))
                    connection=r.prepare('claude')
                    self.assertEqual(connection['model'],'kimi-test')
                    self.assertEqual(connection['auth_scheme'],expected)
                    selected=r.prepare('claude',{'protocol':'anthropic-messages','base_url':'https://other.invalid','api_key':'other','model':'other'})
                    self.assertEqual(selected['auth_scheme'],'x-api-key')
                    selected=r.prepare('claude',dict(selected,auth_scheme='bearer'))
                    self.assertEqual(selected['auth_scheme'],'bearer')

if __name__=='__main__':unittest.main(verbosity=2)

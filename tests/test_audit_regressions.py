"""Regression tests for desktop config switches and overlapping request timers."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'engines/kbf'))
from connections import Recovery
from diagnostics import TaskLog
from local_connections import LocalConnections

KIMI = """default_model="selected"
[models.selected]
provider="api"
model="kimi-fixture"
[providers.api]
type="openai"
base_url="https://example.invalid/v3"
api_key="synthetic-key"
"""
CLAUDE={'env':{'ANTHROPIC_API_KEY':'synthetic-key','ANTHROPIC_MODEL':'opus','ANTHROPIC_DEFAULT_OPUS_MODEL':'fixture-model'}}


class DesktopRegressionTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home=Path(temp.name)
        self.recovery=Recovery(self.home,self.home,codec=lambda *args:self.fail('credential store accessed'))
        self.local=LocalConnections(self.recovery)
        self.claude=self.recovery.paths()['claude']
        self.codex=self.recovery.paths()['codex']
        self.claude.parent.mkdir()
        self.codex.parent.mkdir()

    def current(self,client):
        [row]=[r for r in self.local.scan() if r['client']==client]
        return row

    def resolve(self,row):
        return self.local.resolve({'local_id':row['id'],'configuration_id':row['configuration_id']})

    def test_codex_config_symlink_reads_auth_next_to_configured_home(self):
        target=self.home/'target.toml'
        target.write_text('model="synthetic-model"')
        self.codex.symlink_to(target)
        self.codex.with_name('auth.json').write_text('{"OPENAI_API_KEY":"synthetic-key"}')
        row=self.current('codex')
        self.assertTrue(row['ready'])
        self.assertEqual(self.resolve(row)['api_key'],'synthetic-key')

    def test_retargeted_symlink_invalidates_confirmation(self):
        first,second=self.home/'a',self.home/'b'
        first.write_text(json.dumps(CLAUDE))
        second.write_text(json.dumps({'env':{**CLAUDE['env'],'ANTHROPIC_MODEL':'another'}}))
        self.claude.symlink_to(first)
        self.local=LocalConnections(self.recovery)
        original=self.current('claude')
        self.claude.unlink()
        self.claude.symlink_to(second)
        with self.assertRaisesRegex(ValueError,'client_configuration_changed'):
            self.resolve(original)
        refreshed=self.current('claude')
        self.assertEqual(refreshed['id'],original['id'])
        self.assertEqual(refreshed['model'],'another')

    def test_kimi_default_moved_between_scan_and_execution(self):
        legacy=self.home/'.kimi/config.toml'
        legacy.parent.mkdir()
        legacy.write_text(KIMI)
        before=self.current('kimi')
        modern=self.home/'.kimi-code/config.toml'
        modern.parent.mkdir()
        modern.write_text(KIMI.replace('kimi-fixture','changed'))
        with self.assertRaisesRegex(ValueError,'local_connection_missing'):
            self.resolve(before)
        self.assertEqual(self.current('kimi')['model'],'changed')

    def test_malformed_kimi_is_not_also_discovered_as_codex(self):
        folder=self.home/'project/.kimi'
        folder.mkdir(parents=True)
        (folder/'config.toml').write_text('invalid [')
        [row]=self.local.add_directory(folder)
        self.assertEqual((row['client'],row['reason']),('kimi','invalid_configuration'))

    def test_no_credential_or_url_in_public_error_rows(self):
        for base in ['https://user:private@example.invalid','https://example.invalid?key=private','https://example.invalid:oops']:
            self.claude.write_text(json.dumps({'env':{**CLAUDE['env'],'ANTHROPIC_BASE_URL':base}}))
            row=self.current('claude')
            self.assertFalse(row['ready'])
            self.assertNotIn('private',json.dumps([row,self.recovery.inspect()]))

    def test_invalid_or_placeholder_keys_are_not_literals(self):
        folder=self.home/'.kimi-code'
        folder.mkdir()
        for literal in ['"    "','"${MISSING}"','{ref="credential-helper"}','false']:
            (folder/'config.toml').write_text(KIMI.replace('"synthetic-key"',literal))
            self.assertFalse(self.current('kimi')['ready'])
        self.claude.write_text(json.dumps({'env':{**CLAUDE['env'],'ANTHROPIC_API_KEY':'   '}}))
        self.assertFalse(self.current('claude')['ready'])

    def test_api_provider_ignores_unrelated_invalid_account(self):
        self.codex.write_text('model_provider="custom"\nmodel="m"\n[model_providers.custom]\nbase_url="https://example.invalid/v1"\nexperimental_bearer_token="synthetic-key"')
        self.codex.with_name('auth.json').write_text('invalid')
        row=self.current('codex')
        self.assertTrue(row['ready'])
        self.assertEqual(self.resolve(row)['base_url'],'https://example.invalid/v1')

    def test_unknown_routes_cannot_fall_back_to_official_endpoint(self):
        self.codex.with_name('auth.json').write_text('{"OPENAI_API_KEY":"synthetic-key"}')
        self.codex.write_text('model="test"\nopenai_base_url="https://example.invalid/v1"')
        row=self.current('codex')
        self.assertFalse(row['ready'])
        self.assertEqual(row['base_url'],'https://example.invalid/v1')
        self.claude.write_text(json.dumps({'env':{**CLAUDE['env'],'CLAUDE_CODE_USE_VERTEX':'1'}}))
        self.assertEqual(self.current('claude')['reason'],'local_route_unconfirmed')

    def test_account_only_and_missing_model_do_not_require_api_key(self):
        self.codex.with_name('auth.json').write_text('{"auth_mode":"chatgpt","tokens":{"access_token":"synthetic-token"}}')
        row=self.current('codex')
        self.assertFalse(row['ready'])
        self.assertEqual(row['reason'],'local_model_missing')
        self.assertNotIn('synthetic-token',json.dumps(row))

    def test_bad_config_does_not_break_another_client(self):
        self.claude.write_text(json.dumps(CLAUDE))
        self.codex.write_text('model="a"\nmodel="b"')
        self.assertFalse(self.current('codex')['ready'])
        self.assertTrue(self.current('claude')['ready'])
        self.assertEqual(self.resolve(self.current('claude'))['model'],'fixture-model')
        self.assertEqual(len(self.recovery.inspect()['clients']),2)

    def test_overlap_is_counted_once_even_when_shorter_request_finishes_first(self):
        with patch('diagnostics.time.perf_counter',side_effect=[0,.4,.7,1,1.2,1.5]):
            log=TaskLog(self.home,'fixture')
            log.emit('http_end',elapsed_ms=300)
            log.emit('retry_wait',elapsed_ms=300)
            log.emit('http_end',elapsed_ms=1000)
            log.emit('retry_wait',elapsed_ms=300)
            result=log.summary()
        self.assertEqual(result['network_ms'],1300)
        self.assertEqual(result['network_active_ms'],1000)
        self.assertEqual(result['retry_only_ms'],200)
        self.assertEqual(result['other_ms'],300)

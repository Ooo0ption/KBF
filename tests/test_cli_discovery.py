"""Finder launch and subscription-status regressions; synthetic files only."""
import json, os, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT/'engines/kbf'))
import codex_account as ca
from connections import Recovery
from local_connections import LocalConnections

class CliDiscoveryTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.home=Path(self.tmp.name)
  self.homepatch=patch.object(Path,'home',return_value=self.home);self.homepatch.start()
  self.envpatch=patch.dict(os.environ,{'HOME':str(self.home),'PATH':'/usr/bin:/bin'},clear=True);self.envpatch.start()
  self.whichpatch=patch.object(ca.shutil,'which',return_value=None);self.whichpatch.start()
  self.real_access=os.access
  self.accesspatch=patch.object(ca.os,'access',side_effect=lambda p,m:str(p).startswith(str(self.home)) and self.real_access(p,m));self.accesspatch.start()
  ca._version.cache_clear()
 def tearDown(self):
  self.accesspatch.stop();self.whichpatch.stop();self.envpatch.stop();self.homepatch.stop();ca._version.cache_clear();self.tmp.cleanup()
 def executable(self,relative,version='0.174.0'):
  p=self.home/relative;p.parent.mkdir(parents=True,exist_ok=True)
  p.write_text('#!/bin/sh\nprintf "codex-cli '+version+'\\n"\n');p.chmod(0o755);return p
 def test_common_installers_are_discovered_from_finder(self):
  for relative in ['.nvm/versions/node/v22.16.0/bin/codex','.local/share/fnm/node-versions/v22.1.0/installation/bin/codex','.volta/bin/codex','.local/share/mise/installs/node/22.1/bin/codex','.asdf/installs/nodejs/22.1/bin/codex','Library/pnpm/codex']:
   with self.subTest(relative=relative):
    p=self.executable(relative);self.assertEqual(ca.installed_cli(),(str(p),'codex-cli 0.174.0'));p.unlink()
 def test_custom_npm_prefix_spaces_and_no_credential_disclosure(self):
  p=self.executable('custom prefix/bin/codex');config=self.home/'.npmrc'
  config.write_text('prefix="${HOME}/custom prefix"\n//registry.example/:_authToken=synthetic-secret\n');before=config.read_bytes()
  self.assertEqual(ca.installed_cli()[0],str(p));self.assertNotIn('synthetic-secret',str(ca._install_dirs()));self.assertEqual(before,config.read_bytes())
 def test_npm_launcher_gets_matching_node_without_mutating_environment(self):
  p=self.executable('.nvm/versions/node/v22.16.0/bin/codex');p.write_text('#!/usr/bin/env node\n')
  node=p.with_name('node');node.write_text('#!/bin/sh\nprintf "codex-cli 0.174.0\\n"\n');node.chmod(0o755)
  before=dict(os.environ);self.assertEqual(ca.installed_cli(),(str(p),'codex-cli 0.174.0'));self.assertEqual(before,dict(os.environ))
 def test_missing_is_distinct_from_outdated(self):
  self.assertEqual(ca.installed_cli(),(None,None))
  self.executable('.local/bin/codex','0.171.0');self.assertEqual(ca.installed_cli(),(None,'codex-cli 0.171.0'))
 def test_old_candidate_does_not_hide_supported_version(self):
  self.executable('.local/bin/codex','0.171.0');p=self.executable('.nvm/versions/node/v22.1/bin/codex')
  self.assertEqual(ca.installed_cli()[0],str(p))
 def test_failed_launcher_can_recover_on_refresh(self):
  p=self.executable('.local/bin/codex');p.write_text('#!/bin/sh\nexit 1\n')
  self.assertEqual(ca.installed_cli(),(None,None));self.executable('.local/bin/codex');self.assertEqual(ca.installed_cli()[0],str(p))

class SubscriptionStatusTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.home=Path(self.tmp.name)
  self.recovery=Recovery(self.home,self.home,codec=lambda *args:(_ for _ in ()).throw(AssertionError('keychain must not be accessed')))
  self.path=self.recovery.paths()['claude'];self.path.parent.mkdir();self.discovery=LocalConnections(self.recovery)
 def tearDown(self):self.tmp.cleanup()
 def test_official_account_is_not_reported_as_missing_api_credentials(self):
  self.path.write_text('{"model":"opus"}');before=self.path.read_bytes()
  row=self.discovery.scan()[0];self.assertEqual(row['reason'],'claude_account_unsupported');self.assertTrue(row['manual_available']);self.assertFalse(row['ready'])
  with self.assertRaisesRegex(ValueError,'claude_account_unsupported'):self.discovery.resolve({'local_id':row['id']})
  self.assertEqual(before,self.path.read_bytes())
 def test_account_metadata_without_settings_is_visible_without_reading_contents(self):
  metadata=self.home/'.claude.json';metadata.write_text('not parsed; synthetic-private-account')
  row=self.discovery.scan()[0];self.assertEqual(row['path'],str(metadata));self.assertEqual(row['reason'],'claude_account_unsupported')
  self.assertNotIn('synthetic-private-account',json.dumps(row))
 def test_third_party_api_and_helper_behaviors_are_preserved(self):
  for settings,reason,ready in [({'env':{'ANTHROPIC_BASE_URL':'https://example.invalid','ANTHROPIC_AUTH_TOKEN':'synthetic-key','ANTHROPIC_MODEL':'kimi'}},'local_ready',True),({'env':{'ANTHROPIC_BASE_URL':'https://example.invalid','ANTHROPIC_MODEL':'kimi'}},'local_credentials_missing',False),({'apiKeyHelper':'never execute this'},'local_helper_pending',False)]:
   self.path.write_text(json.dumps(settings));row=self.discovery.scan()[0];self.assertEqual(row['reason'],reason);self.assertEqual(row['ready'],ready);self.assertNotIn('synthetic-key',json.dumps(row))
 def test_codex_outdated_reason_is_preserved(self):
  path=self.recovery.paths()['codex'];path.parent.mkdir();path.write_text('model="test"\n')
  path.with_name('auth.json').write_text(json.dumps({'auth_mode':'chatgpt','tokens':{'access_token':'synthetic'}}))
  with patch('local_connections.installed_cli',return_value=(None,'codex-cli 0.171.0')):
   row=self.discovery.scan()[0];self.assertEqual(row['reason'],'codex_cli_outdated')

if __name__=='__main__':unittest.main()

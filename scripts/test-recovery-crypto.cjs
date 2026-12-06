// The actual Python codec must fail closed if the parent cannot encrypt.
const { spawn } = require('node:child_process');
const { attachRecoveryCrypto } = require('../apps/desktop/electron/recovery-crypto.cjs');
const path = require('node:path');
const assert = require('node:assert/strict');
const root = path.resolve(__dirname, '..');
const source = `
import sys, tempfile
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, 'engines/kbf')
from credentials import ParentCredentials
from connections import Recovery
codec = ParentCredentials(3)
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    config = root / '.codex/config.toml'
    config.parent.mkdir()
    original = 'model="test"\\nmodel_provider="original"\\n[model_providers.original]\\nbase_url="https://example.invalid/v1"\\nexperimental_bearer_token="original-secret"\\n'
    config.write_text(original)
    recovery = Recovery(root, root, codec=codec)
    relay = SimpleNamespace(config={'protocol':'openai-responses','model':'test'},base='http://127.0.0.1:12345',token='temporary-token')
    try:
        recovery.takeover('codex', relay)
        raise AssertionError('Unavailable encryption must reject takeover')
    except ValueError as error:
        assert str(error) == 'credential_storage_unavailable'
    assert config.read_text() == original
    assert not (root / 'recovery.enc').exists()
`;
(async () => {
  const child = spawn(path.join(root, '.venv/bin/python'), ['-c', source], {cwd: root, stdio:['ignore','pipe','pipe','pipe']});
  attachRecoveryCrypto(child.stdio[3], {isEncryptionAvailable: () => false});
  let output = '';
  child.stderr.on('data', data => { output += data; });
  const code = await new Promise((resolve,reject) => {child.on('error',reject);child.on('exit',resolve);});
  assert.equal(code, 0, output);
  console.log('RECOVERY_CRYPTO_PASS: unavailable system encryption leaves client config untouched and writes no recovery record');
})().catch(error => {console.error(error);process.exitCode=1;});

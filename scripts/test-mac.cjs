// Sequential acceptance against either source or MODELMONITOR_EXECUTABLE.
const { spawnSync } = require('node:child_process');
const path = require('node:path');
if (process.platform !== 'darwin') throw new Error('Run this suite on macOS.');
for (const script of ['test-recovery-crypto.cjs', 'test-client-workflow.cjs', 'test-product-flows.cjs', 'test-task-workspaces.cjs', 'test-ui.cjs', 'test-field-help.cjs']) {
  const result = spawnSync(process.execPath, [path.join(__dirname, script)], { stdio: 'inherit', env: process.env });
  if (result.error) throw result.error;
  if (result.status !== 0) process.exit(result.status ?? 1);
}

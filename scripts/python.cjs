const { spawnSync } = require('node:child_process');
const path = require('node:path');
const root = path.resolve(__dirname, '..');
const python = path.join(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
const args = process.argv[2] === 'test' ? ['-m','unittest','discover','-s','tests','-v'] :
  process.argv[2] === 'packaged-test' ? ['scripts/test-packaged-engine.py'] :
  process.argv[2] === 'archive' ? ['scripts/archive-release.py'] : ['scripts/package-engine.py'];
if (process.argv[2] === 'clients') args.splice(0,args.length,'scripts/test-client-compat.py');
if (process.argv[2] === 'benchmark') args.splice(0,args.length,'scripts/benchmark-local.py');
const result = spawnSync(python, args, { cwd: root, stdio:'inherit', windowsHide:true,
  env: { ...process.env, PYTHONIOENCODING:'utf-8' } });
if (result.error) console.error('Python environment unavailable. Run npm run setup.');
process.exit(result.status ?? 1);

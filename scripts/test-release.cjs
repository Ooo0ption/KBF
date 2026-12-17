// Current packaged release acceptance. All account/configuration fixtures are synthetic.
const {spawnSync}=require('node:child_process');
const path=require('node:path');
const fs=require('node:fs');
const root=path.resolve(__dirname,'..');
if(process.platform!=='darwin'||process.arch!=='arm64')throw new Error('This release suite requires macOS arm64.');
const executable=path.join(root,'build/package/mac-arm64/ModelMonitor.app/Contents/MacOS/ModelMonitor');
if(!fs.existsSync(executable))throw new Error('Build package:mac first.');
const env={...process.env,MODELMONITOR_EXECUTABLE:executable,MODELMONITOR_QA_DIR:path.join(root,'build/qa/release')};
const python=path.join(root,'.venv/bin/python');
const cases=[
 [process.execPath,'scripts/test-result-metrics.cjs'],
 [python,'scripts/test-packaged-engine.py'],
 [python,'scripts/test-preflight-price-engine.py'],
 [python,'scripts/test-failed-answer-engine.py'],
 [python,'scripts/test-settings-packaged.py'],
 [python,'scripts/test-native-codex-engine.py'],
 [process.execPath,'scripts/test-click-smoke.cjs'],
 [process.execPath,'scripts/test-compact-local.cjs'],
 [process.execPath,'scripts/test-connection-switch.cjs'],
];
const checks=[];
const acceptance=path.join(root,'build/qa/release/acceptance.json');
fs.rmSync(acceptance,{force:true});
const sha=p=>require('node:crypto').createHash('sha256').update(fs.readFileSync(p)).digest('hex');
const resources=path.resolve(executable,'../../Resources');
const runtime_sha256={asar:sha(path.join(resources,'app.asar')),engine:sha(path.join(resources,'engine/modelmonitor-engine'))};
for(const [command,script] of cases){
 console.log(`Checking ${script}`);
 const start=Date.now();
 const out=spawnSync(command,[script],{cwd:root,env,encoding:'utf8',timeout:240000,maxBuffer:10*1024*1024});
 process.stdout.write(out.stdout||'');process.stderr.write(out.stderr||'');
 checks.push({check:script,passed:out.status===0,elapsed_ms:Date.now()-start});
 if(out.error||out.status!==0){console.error(out.error||`Failed: ${script}`);process.exit(out.status||1);}
}
fs.mkdirSync(path.join(root,'build/qa/release'),{recursive:true});
fs.writeFileSync(path.join(root,'build/qa/release/acceptance.json'),JSON.stringify({version:require('../package.json').version,platform:'darwin-arm64',real_model_requests:0,runtime_sha256,checks},null,2)+'\n');
console.log('RELEASE_ACCEPTANCE_PASS');

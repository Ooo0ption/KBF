// Local-only comparison. Replay the same sample via curl and through the actual desktop UI.
const { _electron } = require('playwright');
const { execFile } = require('node:child_process');
const { promisify } = require('node:util');
const { performance } = require('node:perf_hooks');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), os = require('node:os'), http = require('node:http');
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
const root = path.resolve(__dirname, '..');
const executablePath = process.env.MODELMONITOR_EXECUTABLE || path.join(root, 'build/package/mac-arm64/ModelMonitor.app/Contents/MacOS/ModelMonitor');
const delayMs = 250;
async function run() {
  const dir=fs.mkdtempSync(path.join(os.tmpdir(), 'mm-latency-'));
  fs.mkdirSync(path.join(dir,'references'));
  const model='fixture/local-latency';
  const fixture={reference_model:model,timestamp:'2026-12-01',probes:Array.from({length:80},(_,i)=>({domain:'physics',name:'LatencyProbe-'+i,value:10})),target_results:{'local-latency':{total:80,hamming:0}}};
  fs.writeFileSync(path.join(dir,'references/fixture.json'),JSON.stringify(fixture));
  await promisify(execFile)(path.join(root,'.venv/bin/python'),['-c',`import sys
sys.path.insert(0,sys.argv[1])
from core import Store,environment
s=Store(sys.argv[2],sys.argv[3])
rid=next(k for k,v in s.refs.items() if v['reference_model']=='fixture/local-latency')
s.calibrate(rid,[10]*80,environment('api',{'protocol':'anthropic-messages'}),'fixture')
s.db.close()`,path.join(root,'engines/kbf'),dir,path.join(root,'resources/references')]);
  let app, mode='check', active=0, peak=0;
  const rows=[];
  const server=http.createServer(async(req,res)=>{
    let raw='';for await(const chunk of req)raw+=chunk;
    const b=JSON.parse(raw), text=b.messages.at(-1).content, ids=Array.from(text.matchAll(/^\((\d+)\)/gm),m=>m[1]);
    const i=Number(text.match(/LatencyProbe-(\d+)/)?.[1] || 0);
    const row={mode,raw,port:req.socket.remotePort,url:req.url,start:performance.now()};rows.push(row);
    active++;peak=Math.max(active,peak);
    await delay(mode==='audit'?(i%20===0?350:60):delayMs);
    const reply={content:[{type:'text',text:ids.map(n=>'('+n+') 10').join('\n')}],stop_reason:'end_turn',usage:{input_tokens:100,output_tokens:20}};
    row.end=performance.now();active--;
    res.writeHead(200,{'Content-Type':'application/json'});res.end(JSON.stringify(reply));
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  try {
    const url='http://127.0.0.1:'+server.address().port;
    const env={...process.env,MODELMONITOR_TEST_DATA:dir};delete env.ELECTRON_RUN_AS_NODE;
    app=await _electron.launch({executablePath,args:[],env,timeout:60000});
    await app.evaluate(({dialog})=>{dialog.showMessageBox=async()=>({response:1});});
    const page=await app.firstWindow();
    page.setDefaultTimeout(15000);
    await page.waitForSelector('#local-add',{timeout:60000});
    await page.locator('[data-tab="api"]').click();
    await page.locator('#reference-model').selectOption(model);
    await page.locator('#base-url').fill(url+'/v1');
    await page.locator('#api-key').fill('synthetic');
    await page.locator('#target-model').fill(model);
    await page.locator('#protocol').selectOption('anthropic-messages');
    await page.evaluate(()=>{window.confirm=()=>true;});
    const getTasks=()=>page.evaluate(async()=> (await window.monitor.call('bootstrap')).tasks);
    const results=[];
    for (let run=0;run<3;run++){
      const n=rows.length;
      const a=performance.now();
      await page.locator('#prepare-api').click();
      await page.waitForFunction(()=>document.querySelector('#app').getAttribute('aria-busy')==='false' && document.querySelector('#start-task:enabled')).catch(async e=>{console.error((await getTasks()).map(t=>[t.status,t.kind,t.done]),await page.locator('main').innerText());throw e;});
      const shown=performance.now()-a;
      const task=(await getTasks()).find(t=>t.kind==='check');
      assert.equal(task.status,'complete');
      const last=rows.at(-1);assert.ok(last.raw.includes('LatencyProbe-'));
      const stats={requests:rows.length-n,appMs:Math.round(shown),engineMs:Math.round(task.timing.elapsed_ms),httpMs:Math.round(task.timing.network_ms),untilFirstRequestMs:Math.round(rows[n].start-a),afterResponseMs:Math.round(shown+a-last.end)};
      mode='curl';
      const {stdout}=await promisify(execFile)('/usr/bin/curl',['--noproxy','*','--max-time','5','-sS','-o','/dev/null','-w','%{time_total}','-H','Content-Type: application/json','-H','anthropic-version: 2023-06-01','-H','x-api-key: synthetic','--data-binary',last.raw,url+last.url]);
      assert.equal(rows.at(-1).raw,last.raw);stats.curlMs=Math.round(Number(stdout)*1000);
      results.push(stats);
      mode='check';
    }
    mode='audit';peak=0;
    await page.locator('#start-task').click();
    let audit;
    for(let end=Date.now()+15000;Date.now()<end;){
      audit=(await getTasks()).find(t=>t.kind==='audit');
      if(audit&&audit.status!=='running') break;
      await delay(70);
    }
    assert.equal(audit.status,'complete');assert.equal(audit.done,8);assert.equal(peak,2);
    const checks=rows.filter(r=>r.mode==='check'), audited=rows.filter(r=>r.mode==='audit');
    const connections = new Set([...checks,...audited].map(r=>r.port)).size;
    const reusedPreflight=checks.at(-1).port===audited[0].port;
    assert.ok(reusedPreflight || checks.at(-1).port===audited[1].port);
    assert.equal(connections,2);
    console.log(JSON.stringify({delayMs,preflight:results,audit:{tcpConnections:connections,preflightConnectionReused:true,requests:rows.filter(r=>r.mode==='audit').length,peak,engineMs:Math.round(audit.timing.elapsed_ms),networkSumMs:Math.round(audit.timing.network_ms),networkActiveMs:audit.timing.network_active_ms}},null,2));
  } finally {
    if (app) await app.close();
    server.closeAllConnections();await new Promise(resolve=>server.close(resolve));
    fs.rmSync(dir,{recursive:true,force:true});
  }
}
run().catch(error=>{console.error(error);process.exitCode=1;});

// Product acceptance flows: real Electron/Python, loopback mock, isolated configs.
const { _electron }=require('playwright');
const fs=require('node:fs');
const path=require('node:path');
const http=require('node:http');
const cp=require('node:child_process');
const crypto=require('node:crypto');
const assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..');
const out=process.env.MODELMONITOR_QA_DIR || path.join(root,'build/qa/product-flows');
fs.mkdirSync(out,{recursive:true});
const profile=path.join(out,'profile-'+crypto.randomUUID());
const home=path.join(profile,'test-home');
const codexPath=path.join(home,'.codex/config.toml');
const claudePath=path.join(home,'.claude/settings.json');
fs.mkdirSync(path.dirname(codexPath),{recursive:true});fs.mkdirSync(path.dirname(claudePath),{recursive:true});
const originalCodex='model_provider = "original"\nmodel = "original-model"\n# unrelated original comment\n[model_providers.original]\nname = "Original relay"\nbase_url = "http://127.0.0.1:1/v1"\nwire_api = "responses"\nexperimental_bearer_token = "synthetic-original"\n';
const originalClaude={env:{ANTHROPIC_BASE_URL:'http://127.0.0.1:1',ANTHROPIC_API_KEY:'synthetic-original',ANTHROPIC_MODEL:'original-model'},unrelated:'keep'};
fs.writeFileSync(codexPath,originalCodex);fs.writeFileSync(claudePath,JSON.stringify(originalClaude));
let app,server,mode='ok',calls=0,gatePasses=0;
const heldReplies=[];
const values=new Map(),passed=[],errors=[];
const pass=s=>{passed.push(s);console.log('PASS:',s);};
const env={...process.env,MODELMONITOR_TEST_DATA:profile};delete env.ELECTRON_RUN_AS_NODE;
async function launch(){
  app=await _electron.launch({...(process.env.MODELMONITOR_EXECUTABLE?{executablePath:process.env.MODELMONITOR_EXECUTABLE,args:[]}:{args:[root]}),env,timeout:60000});
  const page=await app.firstWindow();page.on('pageerror',e=>errors.push(e.message));
  await page.waitForSelector('[data-tab="manual"]',{timeout:60000}); await page.locator('[data-tab="manual"]').click();
  await page.waitForSelector('#answers',{timeout:60000});
  // Consent is exercised without opening Windows dialogs in an unattended QA run.
  // Normal application windows still use the real confirmation dialog.
  await page.evaluate(()=>{
    window.qaConfirmChoice=true;window.qaConfirmations=[];
    window.confirm=message=>{window.qaConfirmations.push({message,accepted:window.qaConfirmChoice});return window.qaConfirmChoice;};
  });
  await app.evaluate(({dialog})=>{
    globalThis.qaNativeDialogs=[];
    dialog.showMessageBox=async()=>{globalThis.qaNativeDialogs.push('message');return {response:0,checkboxChecked:false};};
    dialog.showMessageBoxSync=()=>{globalThis.qaNativeDialogs.push('messageSync');return 0;};
    dialog.showErrorBox=()=>{globalThis.qaNativeDialogs.push('error');};
  });
  return page;
}
async function closeNormally(){
  const closed=new Promise((resolve,reject)=>{const timer=setTimeout(()=>reject(new Error('Normal close timeout')),15000);app.process().once('exit',c=>{clearTimeout(timer);resolve(c);});});
  await app.evaluate(({BrowserWindow})=>BrowserWindow.getAllWindows()[0].close()).catch(e=>{if(!String(e).includes('closed'))throw e;});
  assert.equal(await closed,0);app=null;
}
(async()=>{
  let page=await launch();
  const idle=()=>page.waitForFunction(()=>document.querySelector('#app').getAttribute('aria-busy')==='false',null,{polling:50});
  // Native capture explicitly keeps packaged QA windows hidden. These are
  // viewport captures; source-mode screenshots can also cover the full page.
  const snapshot=async options=>{
    if(!process.env.MODELMONITOR_EXECUTABLE)return page.screenshot(options);
    const png=await app.evaluate(async({BrowserWindow})=>{
      const image=await BrowserWindow.getAllWindows()[0].webContents.capturePage(undefined,{stayHidden:true,stayAwake:true});
      if(image.isEmpty())throw new Error('Empty hidden-window capture');
      return image.toPNG().toString('base64');
    });
    fs.writeFileSync(options.path,Buffer.from(png,'base64'));
  };
  const state=()=>page.evaluate(()=>window.monitor.call('bootstrap'));
  async function until(predicate){const end=Date.now()+30000;let s;while(Date.now()<end){s=await state();if(predicate(s))return s;await new Promise(r=>setTimeout(r,100));}throw new Error('Task state timeout: '+JSON.stringify(s.tasks));}
  const initial=await state();assert.equal(initial.calibrations.length,0);
  assert.equal(await app.evaluate(({BrowserWindow})=>BrowserWindow.getAllWindows()[0].isVisible()),false,'QA window stays hidden');
  const launchInfo=await app.evaluate(({app,BrowserWindow})=>{
    const w=BrowserWindow.getAllWindows()[0];const methods={show:w.show,focus:w.focus,restore:w.restore,isMinimized:w.isMinimized};
    globalThis.qaActivation={show:0,focus:0,restore:0};globalThis.qaRestoreActivation=()=>Object.assign(w,methods);
    for(const name of ['show','focus','restore'])w[name]=()=>globalThis.qaActivation[name]++;
    w.isMinimized=()=>true;
    return {executable:process.execPath,packaged:app.isPackaged,pid:process.pid,userData:app.getPath('userData')};
  });
  assert.equal(launchInfo.userData,profile);
  const second=cp.spawn(process.env.MODELMONITOR_SECOND_EXECUTABLE || launchInfo.executable,
    process.env.MODELMONITOR_SECOND_EXECUTABLE ? (process.env.MODELMONITOR_SECOND_IS_SOURCE ? [root]:[]) : launchInfo.packaged?[]:[root],{env,windowsHide:true,stdio:'ignore'});
  const secondExit=await new Promise((resolve,reject)=>{
    const timer=setTimeout(()=>{second.kill();reject(new Error('Second launch did not exit'));},15000);
    second.once('error',reject);second.once('exit',code=>{clearTimeout(timer);resolve(code);});
  });
  assert.equal(secondExit,0);
  const activation=await app.evaluate(({BrowserWindow})=>{
    const result={...globalThis.qaActivation,windows:BrowserWindow.getAllWindows().length,pid:process.pid};
    globalThis.qaRestoreActivation();return result;
  });
  assert.deepEqual(activation,{show:1,focus:1,restore:1,windows:1,pid:launchInfo.pid});
  pass('Second launch exits and restores/focuses the existing window without creating another engine');
  const rid=initial.references.find(r=>r.model==='openai/gpt-5.4').id;
  const ref=JSON.parse(fs.readFileSync(path.join(root,'resources/references/gpt-5.4.json')));
  const q=await page.evaluate(id=>window.monitor.call('questions',{reference:id}),rid);
  for(const line of q.text.split('\n')){const m=line.match(/^\((\d+)\)\s+(.*)$/);if(m){const p=ref.probes[+m[1]-1];values.set(m[2],p.cloze_consensus??p.value);}}
  server=http.createServer((req,res)=>{let raw='';req.on('data',x=>raw+=x);req.on('end',()=>{
    calls++;const body=JSON.parse(raw);const current=mode;
    if(current==='auth'||current==='bad'){res.writeHead(current==='auth'?401:400,{'Content-Type':'application/json'});res.end('{"error":"synthetic"}');return;}
    const user=body.messages?.at(-1)?.content || body.input?.[0]?.content || '';
    const text=typeof user==='string'?user:'';
    const answer=text.split('\n').flatMap(line=>{const m=line.match(/^\((\d+)\)\s+(.*)$/);return m?[`(${m[1]}) ${values.get(m[2])??10}`]:[];}).join('\n')||'OK';
    const response=req.url.includes('/responses')?{output_text:answer,usage:{input_tokens:20,output_tokens:10}}:req.url.includes('/messages')?{content:[{type:'text',text:answer}],usage:{input_tokens:20,output_tokens:10}}:{choices:[{message:{content:answer}}],usage:{prompt_tokens:20,completion_tokens:10}};
    const send=()=>{res.writeHead(200,{'Content-Type':'application/json'});res.end(JSON.stringify(response));};
    if(current==='held' && gatePasses--<=0)heldReplies.push(send);else if(current==='slow')setTimeout(send,600);else send();
  });});
  await new Promise(r=>server.listen(0,'127.0.0.1',r));const base=`http://127.0.0.1:${server.address().port}/v1`;
  await page.locator('[data-tab="api"]').click();await idle();
  async function connection(protocol){
    await page.locator('#saved-connection').selectOption('');await idle();
    await page.locator('#base-url').fill(base);await page.locator('#api-key').fill('synthetic-local-key');
    await page.locator('#target-model').fill('qa-model');await page.locator('#protocol').selectOption(protocol);
    await page.locator('#request-limit').fill('100');await page.locator('#token-limit').fill('100000');
  }
  async function run(kind,status){
    const old=(await state()).tasks.map(t=>t.id);
    await page.locator('#task-kind').selectOption(kind);await page.locator('#estimate').click();await idle();
    await page.locator('#cost-consent').check();await page.locator('#start-task').click();await idle();
    return until(s=>s.tasks[0]&&!old.includes(s.tasks[0].id)&&s.tasks[0].status===status);
  }
  for(const protocol of ['openai-chat','openai-responses','anthropic-messages']){
    await connection(protocol);
    const s=await run('audit','complete'),task=s.tasks[0],report=s.reports.find(r=>r.id===task.report);
    assert.equal(report.match,'Match');assert.equal(report.valid,ref.probes.length);
    assert.equal(report.calibration_source,'published-kbf-api-self-test');
    assert.ok(!JSON.stringify(report).match(/p_value|hamming|SAME|DIFF/));
    pass(protocol+': new user detects with published baseline, without creating calibration');
  }
  await page.locator('#estimate').click();await idle();await page.locator('#cost-consent').check();
  const before=calls;await page.evaluate(()=>document.querySelector('#request-limit').value='99');
  await page.locator('#start-task').click();await idle();
  assert.ok((await page.locator('.toast.error').textContent()).includes('任务条件已变化'));assert.equal(calls,before);
  pass('Changed task snapshot is rejected without a request');
  mode='auth';let s=await run('audit','authentication_failed');assert.equal(s.tasks[0].report,null);assert.equal(s.tasks[0].connection_result.state,'failed');
  mode='bad';s=await run('audit','protocol_incompatible');assert.equal(s.tasks[0].report,null);
  pass('Authentication and protocol errors remain distinct and produce no conclusion');
  mode='held';gatePasses=1;await page.locator('#estimate').click();await idle();await page.locator('#cost-consent').check();
  await page.locator('#start-task').click();await idle();
  const activeTask=page.locator('#tasks .task').first();
  await activeTask.locator('.usage-stages').waitFor();
  await activeTask.locator('.usage-stages summary').click();
  await activeTask.locator('.task-settings summary').click();
  await page.evaluate(()=>{
    window.qaTaskRefreshes=0;
    window.qaUsageSummary=document.querySelector('#tasks .task .usage-stages summary');
    window.qaCancelButton=document.querySelector('#tasks .task [data-cancel]');
    window.qaTaskObserver=new MutationObserver(()=>window.qaTaskRefreshes++);
    window.qaTaskObserver.observe(document.querySelector('#tasks'),{childList:true});
  });
  await page.waitForFunction(()=>window.qaTaskRefreshes>=3,null,{polling:100});
  assert.equal(await page.evaluate(()=>window.qaUsageSummary===document.querySelector('#tasks .task .usage-stages summary')),true,'polling preserves the actual summary element');
  assert.equal(await page.evaluate(()=>window.qaCancelButton===document.querySelector('#tasks .task [data-cancel]')),true,'polling preserves the stop button');
  assert.equal(await activeTask.locator('.usage-stages').evaluate(el=>el.open),true,'usage stays open during polling');
  assert.equal(await activeTask.locator('.task-settings').evaluate(el=>el.open),true,'settings stay open during polling');
  assert.equal(await page.locator('#tasks .task').nth(1).locator('.task-settings').evaluate(el=>el.open),false,'other task state is independent');
  await snapshot({path:path.join(out,'running-task-details-open.png'),fullPage:true});
  await activeTask.locator('.usage-stages summary').click();
  await page.evaluate(()=>window.qaTaskRefreshes=0);
  await page.waitForFunction(()=>window.qaTaskRefreshes>=2,null,{polling:100});
  assert.equal(await activeTask.locator('.usage-stages').evaluate(el=>el.open),false,'manual close stays closed');
  assert.equal(await activeTask.locator('.task-settings').evaluate(el=>el.open),true,'closing usage does not close settings');
  await page.locator('#language-toggle').click();await idle();
  assert.equal(await activeTask.locator('.task-settings').evaluate(el=>el.open),true,'language change preserves open state');
  await page.locator('#language-toggle').click();await idle();
  await page.locator('[data-tab="history"]').click();await idle();
  await page.locator('[data-tab="api"]').click();await idle();
  assert.equal(await activeTask.locator('.usage-stages').evaluate(el=>el.open),false);
  assert.equal(await activeTask.locator('.task-settings').evaluate(el=>el.open),true,'navigation preserves open state');
  await page.evaluate(()=>window.qaTaskObserver.disconnect());
  pass('Running task disclosure panels retain independent open/closed state across polling, language and navigation');
  await page.locator('[data-cancel]').first().click();await idle();heldReplies.splice(0).forEach(send=>send());
  s=await until(s=>s.tasks[0].status==='cancelled');assert.ok(!s.tasks[0].report || s.reports.find(r=>r.id===s.tasks[0].report).match===null);mode='ok';
  pass('Cancel preserves an incomplete task without No match');
  await page.locator('[data-tab="history"]').click();await idle();
  await page.locator('[data-report-view]').last().click();await idle();
  await page.locator('#report-details .usage-stages summary').click();
  await page.locator('#copy-report-summary').click();await idle();
  const summary=await app.evaluate(({clipboard})=>clipboard.readText());assert.ok(summary.includes('与参考匹配'));assert.ok(!summary.includes('synthetic-local-key'));
  await page.locator('#language-toggle').click();await idle();
  assert.ok((await page.locator('#report-details').textContent()).includes('Test report details'));
  assert.equal(await page.locator('#report-details .usage-stages').evaluate(el=>el.open),true,'report usage stays expanded across language change');
  await page.setViewportSize({width:1050,height:800});assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  await snapshot({path:path.join(out,'published-baseline-report.png')});
  pass('Bilingual public report and copied summary preserve disclosure boundaries');
  for(const [protocol,client,file] of [['openai-responses','codex',codexPath],['anthropic-messages','claude',claudePath]]){
    await page.locator('[data-tab="api"]').click();await idle();await connection(protocol);
    await page.locator('#save-connection').click();await idle();
    const saved=await page.evaluate(()=>window.monitor.connections());const c=saved.at(-1);
    await page.locator('[data-tab="clients"]').click();await idle();await page.locator('#takeover-client').selectOption(client);await idle();await page.locator('#proxy-connection').selectOption(c.id);await idle();
    assert.equal(await page.locator('#proxy-start').count(),0);
    const beforeTakeover=fs.readFileSync(file,'utf8');
    await page.evaluate(()=>window.qaConfirmChoice=false);
    await page.locator('#takeover').click();await idle();
    assert.equal(fs.readFileSync(file,'utf8'),beforeTakeover,'cancelled takeover does not modify configuration');
    assert.equal((await state()).clients.recovery_pending,false);
    await page.evaluate(()=>window.qaConfirmChoice=true);
    await page.locator('#takeover').click();await idle();
    const choices=await page.evaluate(()=>window.qaConfirmations.slice(-2));
    assert.deepEqual(choices.map(c=>c.accepted),[false,true]);
    s=await state();assert.equal(s.clients.pending_client,client);assert.ok(s.clients.original_connection.base_url.includes('127.0.0.1:1'));
    const recoveryBytes=fs.readFileSync(path.join(profile,'recovery.enc'));
    assert.ok(!recoveryBytes.includes(Buffer.from('original_connection')),'Recovery journal must not contain plaintext JSON');
    assert.ok(!fs.readFileSync(path.join(profile,'connections.enc')).includes(Buffer.from('synthetic-local-key')),'Saved API key must be encrypted');
    if(process.platform==='darwin'){
      assert.equal(fs.statSync(path.join(profile,'recovery.enc')).mode & 0o777,0o600);
      const journal=await app.evaluate(({safeStorage},encoded)=>JSON.parse(safeStorage.decryptString(Buffer.from(encoded,'base64'))),recoveryBytes.toString('base64'));
      assert.equal(journal.client,client);
    }
    const text=fs.readFileSync(file,'utf8');const token=client==='codex'?text.split('[model_providers.modelmonitor]')[1].match(/experimental_bearer_token\s*=\s*"([^"]+)"/)[1]:JSON.parse(text).env.ANTHROPIC_API_KEY;
    const response=await fetch(s.proxy.address+(client==='codex'?'/v1/responses':'/v1/messages'),{method:'POST',headers:{Authorization:'Bearer '+token,'Content-Type':'application/json'},body:JSON.stringify({model:'qa-model',messages:[{role:'user',content:'OK'}],input:[{role:'user',content:'OK'}]})});assert.equal(response.status,200);await response.text();
    await page.locator('#proxy-audit').click();await idle();
    assert.equal(await page.locator('#relay-route').count(),1);assert.equal(await page.locator('#via-proxy').count(),0);
    assert.equal(await page.locator('#task-kind').inputValue(),'audit');
    assert.equal(await page.locator('[data-tab="clients"]').getAttribute('aria-current'),'page');
    assert.equal(await page.locator('#saved-connection').count(),0);
    await page.locator('[data-tab="maintenance"]').click();await idle();
    await page.locator('#maintenance-route').selectOption('relay');await idle();
    assert.equal(await page.locator('#relay-route').count(),1);
    await page.locator('#task-kind').selectOption('calibrate');await idle();
    assert.equal(await page.locator('#task-kind').inputValue(),'calibrate');
    await page.locator('#task-kind').selectOption('generate');await idle();
    assert.equal(await page.locator('#generation-quota').count(),1);
    await page.locator('[data-tab="api"]').click();await idle();
    assert.equal(await page.locator('#relay-route,#generation-quota,#trusted-api').count(),0);
    assert.equal(await page.locator('#task-kind').inputValue(),'audit');
    await page.locator('[data-tab="clients"]').click();await idle();
    await page.locator('#proxy-check').click();await idle();s=await run('check','complete');
    assert.equal(s.tasks[0].confirmed_settings.via_proxy,true);
    assert.equal(s.tasks[0].connection_result.state,'usable');
    await page.waitForFunction(()=>/连接正常|Working/.test(document.querySelector('#tasks .connection-outcome')?.textContent || ''));
    const helpCalls=calls;await page.locator('[data-field-help="connection-result"]').first().click();
    assert.ok((await page.locator('#field-help-body').textContent()).match(/分别显示|separately/));
    await page.evaluate(()=>window.qaConnectionHelp=document.querySelector('[data-field-help="connection-result"]'));
    await page.waitForTimeout(1800);
    assert.equal(await page.evaluate(()=>window.qaConnectionHelp===document.querySelector('[data-field-help="connection-result"]')),true);
    assert.equal(await page.locator('#field-help-panel').evaluate(el=>el.matches(':popover-open')),true);
    await page.keyboard.press('Escape');assert.equal(calls,helpCalls);
    assert.ok(s.proxy.observations.some(o=>o.kind==='ordinary'));assert.ok(s.proxy.observations.some(o=>o.kind==='probe'));
    await page.locator('[data-tab="clients"]').click();await idle();
    await snapshot({path:path.join(out,client+'-observations.png')});
    if(client==='codex'){
      const owner=await app.evaluate(()=>process.pid);
      const pids=process.platform==='win32'
        ? cp.execFileSync('powershell.exe',['-NoProfile','-Command',`Get-CimInstance Win32_Process -Filter "ParentProcessId=${owner}" | Where-Object { $_.Name -in @('python.exe','modelmonitor-engine.exe') } | Select-Object -ExpandProperty ProcessId`],{encoding:'utf8',windowsHide:true}).trim().split(/\s+/).filter(Boolean)
        : cp.execFileSync('ps',['-axo','pid=,ppid=,comm='],{encoding:'utf8'}).split('\n').map(line=>line.trim().split(/\s+/)).filter(([pid,ppid,...command])=>Number(ppid)===owner && /python|modelmonitor-engine/i.test(command.join(' '))).map(([pid])=>pid);
      assert.equal(pids.length,1,`backend count for main PID ${owner}`);process.kill(Number(pids[0]));
      await new Promise(r=>setTimeout(r,150));
      const callsBeforeRestart=calls;
      s=await state();assert.equal(s.clients.recovery_pending,true);assert.equal(s.proxy.running,false);assert.equal(calls,callsBeforeRestart);
      pass('Unexpected engine exit restarts without paid calls and retains recovery journal');
    }
    await page.locator('#restore').click();await idle();
    if(client==='codex')assert.equal(fs.readFileSync(file,'utf8').trimEnd(),originalCodex.trimEnd());else assert.deepEqual(JSON.parse(fs.readFileSync(file)),originalClaude);
    assert.ok((await page.locator('main').textContent()).includes('Local port unreachable'));
    if(client==='codex'){
      await page.locator('#proxy-connection').selectOption(c.id);await idle();assert.equal(await page.locator('#proxy-start').count(),0);
      await page.locator('#takeover').click();await idle();
      fs.writeFileSync(file,fs.readFileSync(file,'utf8').replace('model_provider = "modelmonitor"','model_provider = "external"'));
      await page.locator('#restore').click();await idle();assert.ok((await state()).clients.recovery_pending);
      await page.locator('#preserve-restore').click();await idle();
      assert.ok(fs.readFileSync(file,'utf8').includes('model_provider = "external"'));assert.equal((await state()).clients.recovery_pending,false);
      pass('External configuration conflict is preserved and recovery remains operable');
    }
    await page.locator('#proxy-stop').click();await idle();pass(client+': takeover, ordinary/probe observation, explicit check, restore and availability state');
  }
  assert.deepEqual(await app.evaluate(()=>globalThis.qaNativeDialogs),[],'QA must never open a native system dialog');
  assert.deepEqual(errors,[]);const reportCount=(await state()).reports.length;
  await closeNormally();page=await launch();await page.waitForFunction(()=>document.querySelector('h1').textContent==='Conversation test');
  s=await state();assert.equal(s.reports.length,reportCount);assert.equal(s.clients.recovery_pending,false);
  await closeNormally();pass('Native close and restart preserve language/history and leave no takeover');
  await new Promise(r=>server.close(r));server=null;
  fs.writeFileSync(path.join(out,'result.json'),JSON.stringify({version:JSON.parse(fs.readFileSync(path.join(root,'package.json'))).version,passed,requests:calls,rendererErrors:errors,unattendedConsent:'preset cancel/accept tested with no native system dialogs'},null,2));
  console.log('PRODUCT_FLOWS_PASS:',passed.length,'checks;',calls,'loopback requests');
})().catch(async e=>{
  console.error(e);heldReplies.splice(0).forEach(send=>send());
  if(app){
    try{const p=await app.firstWindow();console.error('QA state',await p.evaluate(()=>({busy:document.querySelector('#app')?.getAttribute('aria-busy'),refreshes:window.qaTaskRefreshes,task:document.querySelector('#tasks .task .task-top')?.textContent})));await p.evaluate(async()=>{const s=await window.monitor.call('bootstrap');for(const t of s.tasks)if(t.status==='running')await window.monitor.call('cancel',{id:t.id});await window.monitor.call('restore_preserve');await window.monitor.call('proxy_stop');});}catch{}
    await app.evaluate(({app})=>app.exit(1)).catch(()=>{});
  }
  if(server){server.closeAllConnections();server.close();}
  process.exit(1);
});

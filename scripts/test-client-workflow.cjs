// Client-only GUI acceptance. Temporary configs, hidden windows, loopback upstream.
// Browser plugin not available; the existing Playwright Electron runner is used.
const {_electron}=require('playwright');
const fs=require('node:fs');
const path=require('node:path');
const http=require('node:http');
const crypto=require('node:crypto');
const assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..');
const out=process.env.MODELMONITOR_QA_DIR || path.join(root,'build/qa/client-workflow');
const profile=path.join(out,'profile-'+crypto.randomUUID());
const home=path.join(profile,'test-home');
const paths={codex:path.join(home,'.codex/config.toml'),claude:path.join(home,'.claude/settings.json')};
fs.mkdirSync(out,{recursive:true});
for(const p of Object.values(paths))fs.mkdirSync(path.dirname(p),{recursive:true});
let app,server,calls=0;
const received=[];
const passed=[],errors=[];
function original(client,base='https://original.invalid/v1'){
  return client==='codex'?`model_provider="original"\nmodel="qa-model"\n# original connection\n[model_providers.original]\nbase_url="${base}"\nwire_api="responses"\nexperimental_bearer_token="synthetic-original"\n`:
    JSON.stringify({env:{ANTHROPIC_BASE_URL:base,ANTHROPIC_API_KEY:'synthetic-original',ANTHROPIC_MODEL:'qa-model'},permissions:{allow:['Read']}});
}
for(const client of ['codex','claude'])fs.writeFileSync(paths[client],original(client));
(async()=>{
  server=http.createServer((req,res)=>{let raw='';req.on('data',x=>raw+=x);req.on('end',()=>{
    calls++;const body=JSON.parse(raw);received.push({model:body.model,auth:req.headers.authorization,key:req.headers['x-api-key']});
    const data=req.url.includes('responses')?{output_text:'OK',usage:{input_tokens:2,output_tokens:1}}:{content:[{type:'text',text:'OK'}],usage:{input_tokens:2,output_tokens:1}};
    res.writeHead(200,{'Content-Type':'application/json'});res.end(JSON.stringify(data));
  });});
  await new Promise(r=>server.listen(0,'127.0.0.1',r));
  const base=`http://127.0.0.1:${server.address().port}/v1`;
  const env={...process.env,MODELMONITOR_TEST_DATA:profile};delete env.ELECTRON_RUN_AS_NODE;
  app=await _electron.launch({...(process.env.MODELMONITOR_EXECUTABLE?{executablePath:process.env.MODELMONITOR_EXECUTABLE,args:[]}:{args:[root]}),env,timeout:60000});
  const page=await app.firstWindow();page.on('pageerror',e=>errors.push(e.message));
  await page.waitForSelector('[data-tab="manual"]',{timeout:60000}); await page.locator('[data-tab="manual"]').click();
  await page.waitForSelector('#answers',{timeout:60000});
  await page.evaluate(()=>{window.qaConfirmChoice=true;window.qaConfirmations=[];window.confirm=message=>{window.qaConfirmations.push(message);return window.qaConfirmChoice;};});
  await app.evaluate(({dialog})=>{globalThis.qaNativeDialogs=[];dialog.showMessageBox=async()=>{globalThis.qaNativeDialogs.push('message');return {response:0};};dialog.showMessageBoxSync=()=>{globalThis.qaNativeDialogs.push('sync');return 0;};dialog.showErrorBox=()=>globalThis.qaNativeDialogs.push('error');});
  const idle=()=>page.waitForFunction(()=>document.querySelector('#app').getAttribute('aria-busy')==='false',null,{polling:50});
  const state=()=>page.evaluate(()=>window.monitor.call('bootstrap'));
  const pass=s=>{passed.push(s);console.log('PASS:',s);};
  const snapshot=async name=>{
    if(!process.env.MODELMONITOR_EXECUTABLE)return page.screenshot({path:path.join(out,name),fullPage:true});
    await page.waitForTimeout(180);
    const png=await app.evaluate(async({BrowserWindow})=>(await BrowserWindow.getAllWindows()[0].webContents.capturePage(undefined,{stayHidden:true,stayAwake:true})).toPNG().toString('base64'));
    fs.writeFileSync(path.join(out,name),Buffer.from(png,'base64'));
  };
  await page.locator('[data-tab="clients"]').click();await idle();
  assert.equal(await page.locator('#client-base-url').inputValue(),'https://original.invalid/v1');
  assert.equal(await page.locator('#client-model').inputValue(),'qa-model');
  assert.equal(await page.locator('#client-key').inputValue(),'');
  assert.equal((await state()).proxy.running,false);assert.equal(calls,0);
  await snapshot('client-read-existing.png');
  await page.evaluate(()=>window.qaConfirmChoice=false);
  const beforeCancel=fs.readFileSync(paths.codex,'utf8');
  await page.locator('#takeover').click();await idle();
  assert.equal(fs.readFileSync(paths.codex,'utf8'),beforeCancel);assert.equal((await state()).proxy.running,false);
  await page.evaluate(()=>window.qaConfirmChoice=true);
  await page.locator('#takeover').click();await idle();
  let s=await state();assert.equal(s.clients.pending_client,'codex');assert.equal(s.proxy.client_confirmed,false);
  assert.equal(s.clients.configuration_intact,true);assert.equal(calls,0);
  assert.ok((await page.locator('#proxy-audit').textContent()).includes('尚未收到客户端请求'));
  pass('Existing connection reused without API page, new key entry or implicit model call; cancelled start changes nothing');
  await page.locator('#restore').click();await idle();await page.locator('#proxy-stop').click();await idle();
  assert.equal(fs.readFileSync(paths.codex,'utf8').trimEnd(),beforeCancel.trimEnd());
  await page.locator('#proxy-connection').selectOption('');await idle();
  const external=fs.readFileSync(paths.codex,'utf8')+'\n# external edit before confirmation\n';fs.writeFileSync(paths.codex,external);
  await page.locator('#takeover').click();await idle();
  assert.equal(fs.readFileSync(paths.codex,'utf8'),external);assert.equal((await state()).clients.recovery_pending,false);
  assert.ok((await page.locator('.toast').textContent()).includes('配置已变化'));
  pass('Configuration changes after preview are rejected before client writes');
  for(const client of ['codex','claude']){
    const localOriginal=original(client,'http://127.0.0.1:1/v1');fs.writeFileSync(paths[client],localOriginal);
    await page.locator('#takeover-client').selectOption(client);await idle();
    await page.locator('#refresh-clients').click();await idle();
    await page.locator('#proxy-connection').selectOption('');await idle();
    assert.equal(await page.locator('#client-base-url').inputValue(),'');
    assert.equal(await page.locator('#client-model').inputValue(),'qa-model');
    await page.locator('#client-base-url').fill(base);
    await page.locator('#takeover').click();await idle();
    assert.equal((await state()).clients.recovery_pending,false);
    assert.equal(fs.readFileSync(paths[client],'utf8'),localOriginal);
    await page.locator('#client-key').fill('synthetic-real-upstream');
    await page.locator('#takeover').click();await idle();
    s=await state();assert.equal(s.clients.pending_client,client);assert.equal(s.proxy.client_confirmed,false);
    const callsBeforeHelp=calls;
    for(const id of ['takeover','restore','proxy-stop','proxy-audit','proxy-check','refresh-clients']){
      await page.locator(`[data-field-help="${id}"]`).click();
      assert.ok((await page.locator('#field-help-body').textContent()).trim().length>20);
      await page.keyboard.press('Escape');
    }
    assert.equal(calls,callsBeforeHelp,'button help makes no model calls');
    assert.equal((await state()).clients.recovery_pending,true,'help does not restore or stop the client');
    assert.notEqual(await page.locator('[data-tab="maintenance"] path').getAttribute('d'),await page.locator('[data-tab="references"] path').getAttribute('d'));
    const activeText=await page.locator('main').textContent();assert.ok(!activeText.includes('检测到未完成的接管记录'));assert.ok(!activeText.includes('原配置已恢复'));
    assert.equal(await page.locator('#proxy-stop').isDisabled(),true);
    const confirmation=await page.evaluate(()=>window.qaConfirmations.at(-1));
    assert.ok(confirmation.includes('http://127.0.0.1:1/v1') && confirmation.includes(base));
    assert.ok(!confirmation.includes('synthetic-real-upstream'));
    assert.equal(s.clients.original_connection.model,'qa-model');
    const config=fs.readFileSync(paths[client],'utf8');
    const token=client==='codex'?config.split('[model_providers.modelmonitor]')[1].match(/experimental_bearer_token\s*=\s*"([^"]+)"/)[1]:JSON.parse(config).env.ANTHROPIC_API_KEY;
    const send=async model=>{const r=await fetch(s.proxy.address+(client==='codex'?'/v1/responses':'/v1/messages'),{method:'POST',headers:{Authorization:'Bearer '+token,'Content-Type':'application/json'},body:JSON.stringify({model,input:[{content:'OK'}],messages:[{role:'user',content:'OK'}]})});assert.equal(r.status,200);await r.text();const observed=received.at(-1);assert.equal(observed.model,model);if(client==='codex')assert.equal(observed.auth,'Bearer synthetic-real-upstream');else assert.equal(observed.key,'synthetic-real-upstream');};
    await send('qa-model');await page.locator('#refresh-clients').click();await idle();
    s=await state();assert.equal(s.proxy.client_confirmed,true);assert.equal(s.proxy.client_request_success,true);
    assert.ok((await page.locator('#client-connection-state').textContent()).includes('已观察到'));
    await send('different-model');await page.locator('#refresh-clients').click();await idle();
    assert.equal(await page.locator('#proxy-audit').isDisabled(),true);
    assert.ok((await page.locator('#client-connection-state').textContent()).includes('模型与本次待测模型不同'));
    await send('qa-model');await page.locator('#refresh-clients').click();await idle();
    await snapshot('client-'+client+'-confirmed.png');
    await page.locator('#proxy-audit').click();await idle();
    assert.equal(await page.locator('#relay-route').count(),1);assert.equal(await page.locator('[data-tab="clients"]').getAttribute('aria-current'),'page');assert.equal(await page.locator('#saved-connection').count(),0);
    await page.locator('[data-tab="clients"]').click();await idle();
    await page.locator('#language-toggle').click();await idle();
    await page.locator('[data-field-help="proxy-check"]').click();assert.ok((await page.locator('#field-help-body').textContent()).includes('one simple request'));await page.keyboard.press('Escape');
    await snapshot('client-'+client+'-en.png');
    await page.locator('#language-toggle').click();await idle();
    await page.locator('#restore').click();await idle();await page.locator('#proxy-stop').click();await idle();
    if(client==='codex')assert.equal(fs.readFileSync(paths[client],'utf8').trimEnd(),localOriginal.trimEnd());
    else assert.deepEqual(JSON.parse(fs.readFileSync(paths[client],'utf8')),JSON.parse(localOriginal));
    pass(client+': local original retained, only missing upstream supplemented, observed requests and model changes distinguished, original restored');
  }
  assert.deepEqual(errors,[]);assert.deepEqual(await app.evaluate(()=>globalThis.qaNativeDialogs),[]);
  assert.equal((await state()).clients.recovery_pending,false);
  await app.close();app=null;await new Promise(r=>server.close(r));server=null;
  fs.writeFileSync(path.join(out,'result.json'),JSON.stringify({version:JSON.parse(fs.readFileSync(path.join(root,'package.json'))).version,passed,loopbackRequests:calls,rendererErrors:errors,dailyConfigurationsChanged:false},null,2));
  console.log('CLIENT_WORKFLOW_PASS:',passed.length,'checks;',calls,'loopback requests');
})().catch(async e=>{console.error(e);if(app)await app.evaluate(({app})=>app.exit(1)).catch(()=>{});if(server)server.close();process.exitCode=1;});

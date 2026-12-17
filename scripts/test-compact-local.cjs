// Formal renderer acceptance: synthetic configurations, isolated database, loopback model only.
const {_electron}=require('playwright'),fs=require('node:fs'),path=require('node:path'),os=require('node:os'),http=require('node:http'),cp=require('node:child_process'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..');
(async()=>{
 const folder=fs.mkdtempSync(path.join(os.tmpdir(),'mm-compact-')),home=path.join(folder,'test-home');
 fs.mkdirSync(path.join(home,'.codex'),{recursive:true});fs.mkdirSync(path.join(home,'.claude'),{recursive:true});fs.mkdirSync(path.join(folder,'references'));
 fs.writeFileSync(path.join(home,'.codex/config.toml'),'model="gpt-compact-fixture"\n');fs.writeFileSync(path.join(home,'.codex/auth.json'),JSON.stringify({auth_mode:'chatgpt',tokens:{access_token:'synthetic-local-only',account_id:'fixture'}}));
 fs.writeFileSync(path.join(home,'.claude/settings.json'),JSON.stringify({env:{ANTHROPIC_BASE_URL:'https://example.invalid/v1',ANTHROPIC_API_KEY:'synthetic-local-only',ANTHROPIC_MODEL:'claude-compact-fixture'}}));
 const ref={reference_model:'openai/gpt-compact-fixture',timestamp:'2026-11-29',probes:Array.from({length:12},(_,i)=>({domain:'chemistry_bp',name:'Probe-'+i,cloze_consensus:30+i})),target_results:{'gpt-compact-fixture':{total:12,hamming:0}}};fs.writeFileSync(path.join(folder,'references/fixture.json'),JSON.stringify(ref));
 cp.execFileSync(path.join(root,'.venv/bin/python'),['-c',`import sys\nsys.path.insert(0,sys.argv[1])\nfrom core import Store,environment\ns=Store(sys.argv[2],sys.argv[3])\nrid=next(k for k,v in s.refs.items() if v['reference_model']=='openai/gpt-compact-fixture')\ns.calibrate(rid,list(range(30,42)),environment('api',{'protocol':'openai-responses'}),'synthetic-fixture')\nfor i in range(12):\n t={'id':'fixture-'+str(i),'origin':'local','kind':'audit','created':'2026-11-29T10:%02d:00+00:00'%i,'status':'complete','done':60,'total':60,'reference':None,'connection':{'declared_model':'history-native' if i%2 else 'history-api','protocol':'openai-responses','via_proxy':False},'confirmed_settings':{'transport':'codex-account' if i%2 else '', 'protocol':'openai-responses','model':'history-native' if i%2 else 'history-api','base_url':'https://example.invalid','stages':[]},'usage':{'requests':61,'reported_tokens':82400,'reserved_tokens':82400,'stages':{},'unknown_usage':False},'report':None}\n if i==10:t.update(kind='check',preflight=True,consumed_by='fixture-11')\n s.put('task',t)`,path.join(root,'engines/kbf'),folder,path.join(root,'resources/references')]);
 let app,calls=0;const errors=[],paths=[],efforts=[];
 const server=http.createServer(async(req,res)=>{let raw='';for await(const part of req)raw+=part;calls++;
  paths.push(req.url);
  if(req.url==='/missing/responses'){res.writeHead(404);res.end('Not found');return;}
  const b=JSON.parse(raw);
  const local=req.url==='/api/plan/v3/responses';
  if(local){
   efforts.push(b.reasoning?.effort);
   if(b.reasoning?.effort!=='low'){res.writeHead(422);res.end('{}');return;}
  }
  const input=typeof b.input==='string'?b.input:b.input?.[0]?.content || b.messages?.at(-1)?.content || '';const text=typeof input==='string'?input:JSON.stringify(input);const numbered=[...text.matchAll(/\((\d+)\)[^\n]*?Probe-(\d+)/g)];const answer=numbered.map(m=>`(${m[1]}) ${30+Number(m[2])}`).join('\n')||[...text.matchAll(/^\((\d+)\)/gm)].map(m=>`(${m[1]}) 10`).join('\n')||'OK';const usage={input_tokens:20,output_tokens:10,output_tokens_details:{reasoning_tokens:local?3:0}};res.writeHead(200,{'Content-Type':'application/json'});res.end(JSON.stringify(req.url.includes('messages')?{content:[{type:'text',text:answer}],usage}:{output_text:answer,usage}));});await new Promise(r=>server.listen(0,'127.0.0.1',r));
 try{
  const env={...process.env,MODELMONITOR_TEST_DATA:folder};delete env.ELECTRON_RUN_AS_NODE;
  app=await _electron.launch({...(process.env.MODELMONITOR_EXECUTABLE?{executablePath:process.env.MODELMONITOR_EXECUTABLE,args:[]}:{args:[root]}),env,timeout:60000});const page=await app.firstWindow();page.on('pageerror',e=>errors.push(e.message));await page.waitForSelector('#local-info',{timeout:60000});
  await app.evaluate(({safeStorage})=>{globalThis.cryptoCalls=0;for(const m of ['isEncryptionAvailable','encryptString','decryptString'])safeStorage[m]=()=>{globalThis.cryptoCalls++;throw new Error('No Keychain access');};});
  const idle=()=>page.waitForFunction(()=>document.querySelector('#app').getAttribute('aria-busy')==='false');
  const state=()=>page.evaluate(()=>window.monitor.call('bootstrap'));
  const waitTask=async(kind,old=[])=>{for(let end=Date.now()+60000;Date.now()<end;){const s=await state(),t=s.tasks.find(x=>x.kind===kind&&!old.includes(x.id)&&x.status!=='running');if(t)return t;await new Promise(r=>setTimeout(r,150));}throw new Error('Task timeout');};
  await page.setViewportSize({width:1280,height:900});
  assert.equal(await page.locator('[data-tab="clients"],#local-go-client').count(),0);
  assert.ok((await page.locator('#local-detail').textContent()).includes('计费方式'));assert.equal(await page.locator('#local-token-limit').count(),0);
  assert.equal(await page.locator('.compact-task').count(),1);assert.equal(await page.locator('.compact-history-row').count(),10);assert.equal(await page.locator('.compact-task-history').getAttribute('open'),null);
  await page.locator('.compact-task-history summary').click();const history=await page.locator('.compact-history-scroll').evaluate(el=>({height:el.clientHeight,scroll:el.scrollHeight}));assert.ok(history.height<=180&&history.scroll>history.height);
  const methods=await page.locator('.compact-history-row').allTextContents();assert.ok(methods.some(x=>x.includes('独立 Codex 会话'))&&methods.some(x=>x.includes('独立 API 请求')));
  const s=await state(),claude=s.local_connections.find(c=>c.client==='claude');await page.locator(`[data-local-select="${claude.id}"]`).click();assert.deepEqual(await page.locator('.compact-history-row').allTextContents(),methods,'history uses stored task method, not selected connection');
  const line=await page.locator('.compact-task-usage span').evaluateAll(nodes=>nodes.map(n=>n.getBoundingClientRect().top));assert.ok(Math.max(...line)-Math.min(...line)<2);
  await page.locator('#local-info').click();await page.locator('#local-token-limit').fill('123456');await page.locator('#local-info-done').click();await page.locator('#local-info').click();assert.equal(await page.locator('#local-token-limit').inputValue(),'123456');await page.keyboard.press('Escape');assert.equal(await page.locator('#local-info-dialog').isVisible(),false);
  await page.locator('.compact-history-row').filter({hasText:'history-api'}).first().locator('[data-task-detail]').click();assert.ok((await page.locator('#task-info-body').textContent()).includes('独立 API 请求'));await page.locator('#task-info-close').click();
  await page.locator('#language-toggle').click();await idle();assert.ok((await page.locator('#local-detail').textContent()).includes('Billing'));await page.locator('#local-info').click();assert.ok((await page.locator('#local-info-dialog').textContent()).includes('Test details and settings'));await page.keyboard.press('Escape');await page.locator('[data-appearance="day"]').click();assert.equal(await page.locator('html').getAttribute('data-appearance'),'day');
  await page.setViewportSize({width:900,height:780});assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);await page.setViewportSize({width:1280,height:900});
  await page.locator('#language-toggle').click();await idle();await page.locator('[data-appearance="night"]').click();
  await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
  await page.waitForTimeout(250);
  const out=process.env.MODELMONITOR_QA_DIR||'/tmp/mm-compact-qa';fs.mkdirSync(out,{recursive:true});const png=await app.evaluate(async({BrowserWindow})=>(await BrowserWindow.getAllWindows()[0].webContents.capturePage(undefined,{stayHidden:true,stayAwake:true})).toPNG().toString('base64'));fs.writeFileSync(path.join(out,'compact-local.png'),Buffer.from(png,'base64'));
  // Approved local add flow: session-only entry, no confirmation dialog, same engine audit.
  assert.equal(await page.locator('.local-inventory #local-add').count(),1);
  const host='http://127.0.0.1:'+server.address().port;
  await page.locator('#local-add').click();
  await page.locator('#local-add-url').fill(host);
  assert.match(await page.locator('#local-add-url-hint').innerText(),/域名/);
  await page.locator('#local-add-name').fill('Manual fixture');await page.locator('#local-add-client').selectOption('kimi');await page.locator('#local-add-url').fill(host+'/api/plan/v3/');await page.locator('#local-add-model').fill('gpt-compact-fixture');await page.locator('#local-add-key').fill('synthetic');await page.locator('#local-add-form button[type="submit"]').click();await idle();
  assert.equal(await page.locator('#local-add-dialog').isVisible(),false);assert.ok((await page.locator('.local-other').textContent()).includes('Manual fixture'));
  // Neither step should ask for a second click in either connection flow.
  page.on('dialog',async dialog=>{errors.push('Unexpected '+dialog.type());await dialog.dismiss();});
  await page.locator('#local-reference').selectOption(s.references.find(r=>r.model===ref.reference_model).id);await idle();
  let localOld=(await state()).tasks.map(t=>t.id);await page.locator('#local-preflight').click();await idle();assert.equal((await waitTask('check',localOld)).status,'complete');await page.waitForFunction(()=>document.querySelector('#local-start-audit')&&!document.querySelector('#local-start-audit').disabled);
  assert.deepEqual(efforts,['none','minimal','low']);
  assert.match(await page.locator('.local-request-model').innerText(),/已请求 Low/);
  await page.locator('#local-info').click();
  assert.match(await page.locator('#local-info-body').innerText(),/已请求 Low · 检测到推理/);
  await page.keyboard.press('Escape');
  localOld=(await state()).tasks.map(t=>t.id);await page.locator('#local-start-audit').click();await idle();assert.equal((await waitTask('audit',localOld)).status,'complete');
  assert.ok(efforts.length>3 && efforts.slice(3).every(e=>e==='low'));
  assert.ok(paths.length>0 && paths.every(p=>p==='/api/plan/v3/responses'),JSON.stringify(paths));
  // Existing manual detection still runs through the UI.
  const reference=s.references.find(r=>r.model===ref.reference_model);await page.locator('[data-tab="manual"]').click();await idle();await page.locator('#reference-model').selectOption(ref.reference_model);await idle();await page.locator('#answers').fill(ref.probes.map((p,i)=>`(${i+1}) ${p.cloze_consensus}`).join('\n'));await page.locator('#evaluate').click();await idle();assert.ok((await page.locator('main').textContent()).includes('0.0%'));
  // Existing API preflight and audit use only loopback service.
  await page.locator('[data-tab="api"]').click();await idle();await page.locator('#reference-model').selectOption(ref.reference_model);await idle();await page.locator('#base-url').fill(`http://127.0.0.1:${server.address().port}/v1`);await page.locator('#api-key').fill('synthetic');await page.locator('#target-model').fill('openai/gpt-6.1-sol');await page.locator('#protocol').selectOption('openai-responses');
  assert.equal(await page.locator('.audit-panel #token-limit,.audit-panel #request-limit,.audit-panel .audit-numbers').count(),0);
  await page.locator('#api-settings').click();await page.locator('#request-limit').fill('110');await page.locator('#token-limit').fill('120000');assert.equal(await page.locator('#input-price,#output-price').count(),0);assert.ok((await page.locator('#api-settings-dialog').innerText()).includes('OpenRouter'));await page.locator('#api-settings-close').click();
  await page.locator('#language-toggle').click();await idle();assert.ok((await page.locator('.api-basic-fields').textContent()).includes('Usage-based'));await page.locator('#api-settings').click();assert.equal(await page.locator('#token-limit').inputValue(),'120000');await page.locator('#api-settings-close').click();await page.locator('#language-toggle').click();await idle();
  assert.equal(await page.locator('#start-task').isDisabled(),true);
  const beforePreflight=paths.length;
  let old=(await state()).tasks.map(t=>t.id);await page.locator('#prepare-api').click();await idle();assert.equal((await waitTask('check',old)).status,'complete');await page.locator('#start-task').waitFor();await page.waitForFunction(()=>!document.querySelector('#start-task').disabled).catch(async e=>{console.log('API diagnostics',await page.locator('main').textContent(),JSON.stringify((await state()).tasks.filter(t=>!t.id.startsWith('fixture'))));throw e;});
  assert.deepEqual(paths.slice(beforePreflight),['/v1/responses']);
  assert.match(await page.locator('#connection-verification').innerText(),/已请求关闭 · 上游报告零推理用量/);
  await page.locator('#language-toggle').click();await idle();
  assert.match(await page.locator('#connection-verification').innerText(),/Off requested · Zero reasoning reported/);
  await page.locator('#language-toggle').click();await idle();
  assert.deepEqual((await state()).tasks.filter(t=>!old.includes(t.id)).map(t=>t.kind),['check']);
  assert.deepEqual(errors,[]);
  const preparedPng=await app.evaluate(async({BrowserWindow})=>(await BrowserWindow.getAllWindows()[0].webContents.capturePage(undefined,{stayHidden:true,stayAwake:true})).toPNG().toString('base64'));fs.writeFileSync(path.join(out,'api-prepared.png'),Buffer.from(preparedPng,'base64'));old=(await state()).tasks.map(t=>t.id);await page.locator('#start-task').click();await idle();const audit=await waitTask('audit',old);assert.equal(audit.status,'complete');assert.equal((await state()).reports.find(r=>r.id===audit.report).metrics.error_rate,0);
  assert.equal(await page.locator('.status-panel.compact-status').count(),1);assert.ok((await page.locator('.api-cost-estimate').textContent()).includes('OpenRouter'));assert.equal(audit.usage.price_source,'openrouter');assert.ok(audit.usage.estimated_cost>0);assert.ok((await page.locator('.audit-totals').textContent()).includes('$'));assert.ok(audit.timing.elapsed_ms>0);const logs=await page.evaluate(id=>window.monitor.call('task_log_export',{id}),audit.id);assert.ok(logs.events.some(x=>x.event==='http_end'));assert.equal(JSON.stringify(logs).includes('synthetic'),false);
  const exportedLog=path.join(folder,'exported-task-log.json');await app.evaluate(({dialog},file)=>{dialog.showSaveDialog=async()=>({canceled:false,filePath:file});},exportedLog);await page.locator('.compact-task [data-task-detail]').first().click();assert.ok((await page.locator('#task-info-body').textContent()).includes('检测耗时与日志'));await page.locator('#task-info-body [data-log-export]').click();await page.waitForTimeout(150);assert.ok(fs.existsSync(exportedLog));const exported=JSON.parse(fs.readFileSync(exportedLog,'utf8'));assert.ok(exported.available);assert.ok(exported.events.some(e=>e.event==='http_end'));assert.equal(JSON.stringify(exported).includes('synthetic'),false);await page.locator('#task-info-close').click();
  const apiPng=await app.evaluate(async({BrowserWindow})=>(await BrowserWindow.getAllWindows()[0].webContents.capturePage(undefined,{stayHidden:true,stayAwake:true})).toPNG().toString('base64'));fs.writeFileSync(path.join(out,'compact-api.png'),Buffer.from(apiPng,'base64'));
  const before=paths.length;
  await page.locator('#base-url').fill(host+'/api/plan/v3/messages');
  await page.locator('#prepare-api').click();await idle();
  assert.match(await page.locator('#base-url-hint').innerText(),/协议/);
  assert.equal(paths.length,before);
  await page.locator('#base-url').fill(host+'/missing');
  assert.equal(await page.locator('#base-url-hint').isVisible(),false);
  await page.locator('#prepare-api').click();await idle();
  const warning=page.locator('#connection-verification .warning');
  await warning.filter({hasText:'HTTP 404'}).waitFor();
  assert.match(await warning.innerText(),/API 地址格式可能有误/);
  assert.equal(await page.locator('#start-task').isDisabled(),true);
  await page.locator('#language-toggle').click();await idle();
  assert.match(await warning.innerText(),/HTTP 404.*API URL/);
  assert.deepEqual(paths.slice(before),['/missing/responses']);
  assert.ok(calls>0);assert.equal(await app.evaluate(()=>globalThis.cryptoCalls),0);assert.deepEqual(errors,[]);
  console.log('COMPACT_LOCAL_PASS: help/settings, immutable historical methods, cumulative grouping, scroll cap, horizontal usage, bilingual/theme, narrow layout, manual and API full tests, no preflight or audit dialogs, zero Keychain calls. Mock requests: '+calls);
 }finally{if(app){await app.evaluate(({dialog})=>{dialog.showMessageBox=async()=>({response:0})}).catch(()=>{});await app.close();}server.closeAllConnections();await new Promise(r=>server.close(r));fs.rmSync(folder,{recursive:true,force:true});}
})().catch(e=>{console.error(e);process.exitCode=1;});

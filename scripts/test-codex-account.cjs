// Actual Electron + bundled engine + installed Codex; synthetic auth and loopback upstream only.
const {_electron}=require('playwright');
const fs=require('node:fs'),path=require('node:path'),os=require('node:os'),assert=require('node:assert/strict'),http=require('node:http');
const root=path.resolve(__dirname,'..');
(async()=>{
 const folder=fs.mkdtempSync(path.join(os.tmpdir(),'mm-codex-account-ui-')),home=path.join(folder,'test-home/.codex');fs.mkdirSync(home,{recursive:true});fs.mkdirSync(path.join(folder,'references'));
 const jwt=data=>Buffer.from(JSON.stringify(data)).toString('base64url');const token=jwt({alg:'none'})+'.'+jwt({exp:Math.floor(Date.now()/1000)+3600,'https://api.openai.com/auth':{chatgpt_account_id:'synthetic-account',chatgpt_plan_type:'plus'}})+'.synthetic';
 const auth=JSON.stringify({auth_mode:'chatgpt',tokens:{id_token:token,access_token:token,refresh_token:'synthetic-refresh',account_id:'synthetic-account'},last_refresh:new Date().toISOString()});fs.writeFileSync(path.join(home,'auth.json'),auth);const config='model="gpt-account-fixture"\n';fs.writeFileSync(path.join(home,'config.toml'),config);
 const ref={reference_model:'openai/gpt-account-fixture',timestamp:'2026-11-26',probes:Array.from({length:12},(_,i)=>({domain:'chemistry_bp',name:'Probe-'+i,cloze_consensus:30+i})),target_results:{'gpt-account-fixture':{total:12,hamming:0}}};fs.writeFileSync(path.join(folder,'references/fixture.json'),JSON.stringify(ref));
 let calls=0,authValid=true,app;const errors=[];
 const server=http.createServer(async(req,res)=>{
  if(req.method==='GET'){res.setHeader('Content-Type','application/json');return res.end('{"models":[]}');}
  calls++;authValid&&=req.headers.authorization==='Bearer '+token&&req.headers['chatgpt-account-id']==='synthetic-account';
  const chunks=[];for await(const c of req)chunks.push(c);let body;
  try{body=JSON.parse(Buffer.concat(chunks).toString())}catch{res.writeHead(400);return res.end('{}');}
  const texts=[];const walk=x=>{if(typeof x==='string')texts.push(x);else if(Array.isArray(x))x.forEach(walk);else if(x&&typeof x==='object')Object.values(x).forEach(walk)};walk(body.input);
  const indices=[...texts.join('\n').matchAll(/Probe-(\d+)/g)].map(x=>Number(x[1]));
  const answer=[...new Set(indices)].map((x,i)=>`(${i+1}) ${30+x}`).join('\n');
  const item={id:'msg_fixture',type:'message',role:'assistant',status:'completed',content:[{type:'output_text',text:answer,annotations:[]}]};
  const response={id:'resp_fixture',object:'response',created_at:Math.floor(Date.now()/1000),model:body.model,status:'completed',output:[item],usage:{input_tokens:20,output_tokens:10,total_tokens:30,input_tokens_details:{cached_tokens:0},output_tokens_details:{reasoning_tokens:0}}};
  const events=[{type:'response.created',response:{...response,status:'in_progress',output:[]}},{type:'response.output_item.added',output_index:0,item:{...item,status:'in_progress',content:[]}},{type:'response.output_text.delta',item_id:item.id,output_index:0,content_index:0,delta:answer},{type:'response.output_item.done',output_index:0,item},{type:'response.completed',response}];
  res.writeHead(200,{'Content-Type':'text/event-stream'});res.end(events.map((e,i)=>'event: '+e.type+'\ndata: '+JSON.stringify({...e,sequence_number:i})+'\n\n').join(''));
 });
 await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
 try{
  const env={...process.env,MODELMONITOR_TEST_DATA:folder,MODELMONITOR_TEST_CODEX_UPSTREAM:`http://127.0.0.1:${server.address().port}`};delete env.ELECTRON_RUN_AS_NODE;
  env.PATH='/usr/bin:/bin:/usr/sbin:/sbin'; // Reproduce Finder's environment, including native execution.
  app=await _electron.launch({...(process.env.MODELMONITOR_EXECUTABLE?{executablePath:process.env.MODELMONITOR_EXECUTABLE,args:[]}:{args:[root]}),env,timeout:60000});const page=await app.firstWindow();
  const waitTask=async kind=>{const end=Date.now()+120000;while(Date.now()<end){const state=await page.evaluate(()=>window.monitor.call('bootstrap'));const task=state.tasks.find(t=>t.kind===kind&&t.status!=='running');if(task)return task;await new Promise(r=>setTimeout(r,200));}throw new Error('Task timeout: '+kind)};page.on('pageerror',e=>errors.push(e.message));
  await page.waitForSelector('#local-detail',{timeout:60000});await app.evaluate(({safeStorage})=>{globalThis.cryptoCalls=0;for(const method of ['isEncryptionAvailable','encryptString','decryptString'])safeStorage[method]=()=>{globalThis.cryptoCalls++;throw new Error('Keychain must not be used');};});
  await page.evaluate(()=>{window.confirm=()=>true});const s=await page.evaluate(()=>window.monitor.call('bootstrap'));const c=s.local_connections.find(x=>x.client==='codex');assert.equal(c.ready,true);assert.equal(c.transport,'codex-account');assert.ok(!JSON.stringify(s).includes(token));
  await page.locator(`[data-local-select="${c.id}"]`).click();const reference=s.references.find(x=>x.model==='openai/gpt-account-fixture');await page.locator('#local-reference').selectOption(reference.id);assert.equal(await page.locator('#local-input-price').count(),0);
  console.log('QA: start preflight');await page.locator('#local-preflight').click();console.log('QA: preflight clicked');
  await waitTask('check');
  console.log('QA: preflight finished');let state=await page.evaluate(()=>window.monitor.call('bootstrap'));assert.equal(state.tasks.find(t=>t.preflight).status,'complete',JSON.stringify(state.tasks));
  await page.locator('#local-start-audit').waitFor({state:'visible',timeout:15000});assert.ok(await page.locator('#local-detail').textContent().then(x=>x.includes('OpenRouter 价格预估')));console.log('QA: start audit');await page.locator('#local-start-audit').click();console.log('QA: audit clicked');
  await waitTask('audit');
  console.log('QA: audit finished');state=await page.evaluate(()=>window.monitor.call('bootstrap'));const task=state.tasks.find(t=>t.kind==='audit');assert.equal(task.status,'complete',JSON.stringify(task));assert.equal(task.usage.requests,3);assert.equal(task.usage.billing,'account-plan');assert.equal(task.usage.price_source,'openrouter');const logs=await page.evaluate(id=>window.monitor.call('task_log_export',{id}),task.id);assert.ok(logs.events.some(e=>e.event==='native_http_end'&&e.method==='POST'&&e.status===200&&e.first_byte_ms>=0));assert.equal(JSON.stringify(logs).includes(token),false);assert.equal(task.usage.reported_tokens,90);const report=state.reports.find(r=>r.id===task.report);assert.equal(report.metrics.error_rate,0);assert.equal(report.environment.client,'codex');assert.ok(!('match' in report));
  await page.waitForFunction(()=>document.querySelector('#local-detail').textContent.includes('CP99'),null,{timeout:10000,polling:200});
  assert.equal(await page.locator('.compact-task').count(),1,'preflight grouped with audit');
  assert.equal(await page.locator('.compact-task-history').count(),0,'no duplicate preflight row');
  await page.locator('[data-task-detail]').click();await page.locator('#task-info-dialog').waitFor({state:'visible'});assert.ok((await page.locator('#task-info-body').textContent()).includes('3'));await page.locator('#task-info-close').click();
  const line=await page.locator('.compact-task-usage span').evaluateAll(nodes=>nodes.map(n=>n.getBoundingClientRect().top));assert.ok(Math.max(...line)-Math.min(...line)<2,'requests and tokens share a line');
  assert.equal(calls,3);assert.equal(authValid,true);assert.equal(fs.readFileSync(path.join(home,'auth.json'),'utf8'),auth);assert.equal(fs.readFileSync(path.join(home,'config.toml'),'utf8'),config);assert.equal(await app.evaluate(()=>globalThis.cryptoCalls),0);assert.deepEqual(errors,[]);
  await page.locator('#language-toggle').click();await page.waitForFunction(()=>document.querySelector('h1').textContent.includes('Local connections'));await page.locator('[data-appearance="day"]').click();assert.equal(await page.locator('html').getAttribute('data-appearance'),'day');await page.locator('#language-toggle').click();await page.locator('[data-appearance="night"]').click();
  const out=process.env.MODELMONITOR_QA_DIR||path.join(os.tmpdir(),'mm-codex-account-qa');fs.mkdirSync(out,{recursive:true});await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));const png=await app.evaluate(async({BrowserWindow})=>(await BrowserWindow.getAllWindows()[0].webContents.capturePage(undefined,{stayHidden:true,stayAwake:true})).toPNG().toString('base64'));fs.writeFileSync(path.join(out,'codex-account-result.png'),Buffer.from(png,'base64'));
  // Real native process must be stopped by the relay budget gate before any additional model call.
  await page.locator('#local-reset').click();await page.locator('#local-info').click();await page.locator('#local-token-limit').fill('1');await page.locator('#local-info-done').click();await page.locator('#local-preflight').click();
  const budgetEnd=Date.now()+30000;let budgetTask;
  while(Date.now()<budgetEnd){const latest=await page.evaluate(()=>window.monitor.call('bootstrap'));budgetTask=latest.tasks.find(t=>t.preflight&&t.status==='budget_exhausted');if(budgetTask)break;await new Promise(r=>setTimeout(r,200));}
  if(!budgetTask){console.log('Budget diagnostics',await page.evaluate(async()=>({text:document.querySelector('#local-detail').textContent,toasts:[...document.querySelectorAll('.toast')].map(x=>x.textContent),tasks:(await window.monitor.call('bootstrap')).tasks.map(t=>({kind:t.kind,status:t.status,limit:t.confirmed_settings.token_limit}))})));}
  assert.ok(budgetTask,'native budget gate should stop the task');assert.equal(budgetTask.usage.requests,0);assert.equal(calls,3,'no additional model request under insufficient budget');
  await page.waitForFunction(()=>document.querySelector('.compact-task-history'));
  assert.equal(await page.locator('.compact-task-history').getAttribute('open'),null);
  await page.locator('.compact-task-history summary').click();assert.ok((await page.locator('.compact-history-row').textContent()).includes('Codex'));
  await page.locator('#language-toggle').click();await page.locator('#local-info').click();assert.ok((await page.locator('#local-info-dialog').textContent()).includes('Test details and settings'));await page.keyboard.press('Escape');
  assert.equal(await page.locator('#local-info-dialog').isVisible(),false);
  assert.equal(await app.evaluate(()=>globalThis.cryptoCalls),0);assert.deepEqual(errors,[]);
  console.log('CODEX_ACCOUNT_PASS: native Codex CLI, preflight + full audit, 3 mock requests, 90 reported tokens, zero-error report, original auth/config unchanged, zero Keychain calls, bilingual/theme, native budget gate');
 }catch(error){console.error('QA failure:',error);throw error;}finally{if(app){await app.evaluate(({dialog})=>{dialog.showMessageBox=async()=>({response:0})}).catch(()=>{});await app.close();}server.closeAllConnections();await new Promise(resolve=>server.close(resolve));fs.rmSync(folder,{recursive:true,force:true});}
})().catch(e=>{console.error(e);process.exitCode=1;});

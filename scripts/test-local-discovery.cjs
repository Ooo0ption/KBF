// Electron acceptance with synthetic files; no upstream calls or Keychain access.
const {_electron}=require('playwright');
const fs=require('node:fs'),path=require('node:path'),os=require('node:os'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..');
(async()=>{
 const folder=fs.mkdtempSync(path.join(os.tmpdir(),'mm-local-discovery-')),home=path.join(folder,'test-home');
 const settings=path.join(home,'.claude/settings.json'),codex=path.join(home,'.codex/config.toml');
 for(const p of [settings,codex])fs.mkdirSync(path.dirname(p),{recursive:true});
 const secret='synthetic-private-upstream-key';
 const original={env:{ANTHROPIC_BASE_URL:'https://example.invalid/api/plan',ANTHROPIC_AUTH_TOKEN:secret,ANTHROPIC_MODEL:'ark-code-latest',ANTHROPIC_DEFAULT_HAIKU_MODEL:'ark-code-latest'}};
 fs.writeFileSync(settings,JSON.stringify(original));fs.writeFileSync(codex,'model="gpt-test"\n');
 fs.writeFileSync(path.join(home,'.codex/auth.json'),JSON.stringify({auth_mode:'chatgpt',tokens:{access_token:'synthetic-oauth'}}));
 // An existing locked store must not be decrypted during ordinary startup/refresh.
 fs.writeFileSync(path.join(folder,'connections.enc'),'locked synthetic store');
 const env={...process.env,MODELMONITOR_TEST_DATA:folder};delete env.ELECTRON_RUN_AS_NODE;
 let app;const errors=[];
 try{
  app=await _electron.launch({...(process.env.MODELMONITOR_EXECUTABLE?{executablePath:process.env.MODELMONITOR_EXECUTABLE,args:[]}:{args:[root]}),env,timeout:60000});
  const page=await app.firstWindow();page.on('pageerror',e=>errors.push(e.message));
  await page.waitForSelector('#local-detail',{timeout:60000});
  await app.evaluate(({safeStorage})=>{globalThis.cryptoCalls=0;for(const key of ['isEncryptionAvailable','encryptString','decryptString'])safeStorage[key]=()=>{globalThis.cryptoCalls++;throw new Error('Keychain must not be used');};});
  await page.evaluate(()=>{window.confirm=()=>false;});
  const idle=()=>page.waitForFunction(()=>document.querySelector('#app').getAttribute('aria-busy')==='false');
  const state=()=>page.evaluate(()=>window.monitor.call('bootstrap'));
  let s=await state();assert.equal(s.local_connections.length,2);assert.ok(!JSON.stringify(s).includes(secret));
  assert.equal(s.local_connections.find(x=>x.client==='codex').transport,'codex-account');
  const claude=s.local_connections.find(x=>x.client==='claude');
  await page.locator(`[data-local-select="${claude.id}"]`).click();
  const ref=s.references.find(r=>r.baseline_available);await page.locator('#local-reference').selectOption(ref.id);
  await page.locator('#local-preflight').click();await idle();assert.equal((await state()).tasks.length,0,'cancelled consent must not start');
  assert.deepEqual(JSON.parse(fs.readFileSync(settings)),original);
  await page.locator('#local-go-client').click();await idle();
  assert.equal(await page.locator('#takeover-client').inputValue(),'claude');
  await page.evaluate(()=>{window.confirm=()=>true;});
  await page.locator('#takeover').click();await idle();
  s=await state();assert.equal(s.clients.recovery_pending,true);assert.equal(s.proxy.running,true);
  const during=JSON.parse(fs.readFileSync(settings));assert.equal(during.env.ANTHROPIC_AUTH_TOKEN,secret);assert.equal(during.env.ANTHROPIC_API_KEY,undefined);
  assert.notEqual(during.env.ANTHROPIC_BASE_URL,original.env.ANTHROPIC_BASE_URL);
  assert.ok(fs.existsSync(path.join(folder,'recovery-route.json')));assert.ok(!fs.readFileSync(path.join(folder,'recovery-route.json'),'utf8').includes(secret));
  assert.ok(!fs.existsSync(path.join(folder,'recovery.enc')));
  await page.locator('#restore').click();await idle();await page.locator('#proxy-stop').click();await idle();
  assert.deepEqual(JSON.parse(fs.readFileSync(settings)),original);
  assert.equal(fs.readFileSync(path.join(folder,'connections.enc'),'utf8'),'locked synthetic store');
  for(const tab of ['manual','api','references','history','local']){await page.locator(`[data-tab="${tab}"]`).click();await idle();}
  await page.locator('#language-toggle').click();await idle();assert.ok((await page.locator('h1').textContent()).includes('Local connections'));
  await page.locator('[data-appearance="day"]').click();assert.equal(await page.locator('html').getAttribute('data-appearance'),'day');
  await page.locator('#language-toggle').click();await idle();await page.locator('[data-appearance="night"]').click();
  const out=process.env.MODELMONITOR_QA_DIR || path.join(os.tmpdir(),'mm-local-ui-qa');fs.mkdirSync(out,{recursive:true});
  await page.waitForFunction(()=>document.documentElement.dataset.appearance==='night');
  await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
  const png=await app.evaluate(async({BrowserWindow})=>(await BrowserWindow.getAllWindows()[0].webContents.capturePage(undefined,{stayHidden:true,stayAwake:true})).toPNG().toString('base64'));fs.writeFileSync(path.join(out,'local-connections.png'),Buffer.from(png,'base64'));
  assert.equal(await app.evaluate(()=>globalThis.cryptoCalls),0);assert.deepEqual(errors,[]);
  console.log('LOCAL_DISCOVERY_PASS: startup scan, locked-store isolation, cancelled test, route-only takeover/restore, zero Keychain calls, language/theme and existing navigation');
 }finally{if(app)await app.close();fs.rmSync(folder,{recursive:true,force:true});}
})().catch(e=>{console.error(e);process.exitCode=1;});

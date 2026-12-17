// Exercise stale defaults and edited saved API connections in an isolated installation.
const { _electron } = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');

async function check() {
  const root = path.resolve(__dirname, '..');
  const executablePath = process.env.MODELMONITOR_EXECUTABLE ||
    path.join(root,'build/package/mac-arm64/ModelMonitor.app/Contents/MacOS/ModelMonitor');
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'mm-connection-changes-'));
  const settings = path.join(dir,'test-home/.claude/settings.json');
  fs.mkdirSync(path.dirname(settings),{recursive:true});
  const configure = model => fs.writeFileSync(settings, JSON.stringify({model,env:{
    ANTHROPIC_BASE_URL:'https://example.invalid',ANTHROPIC_API_KEY:'synthetic'
  }}));
  configure('fixture-before');
  const env = {...process.env, MODELMONITOR_TEST_DATA:dir};
  delete env.ELECTRON_RUN_AS_NODE;
  let app;
  try {
    app=await _electron.launch({executablePath,args:[],env,timeout:60000});
    const page=await app.firstWindow();
    page.setDefaultTimeout(10000);
    const idle=()=>page.waitForFunction(()=>document.querySelector('#app').getAttribute('aria-busy')==='false');
    await page.waitForSelector('#local-reference',{timeout:60000});
    // No real credential storage. Only synthetic inputs reach these replacements.
    await app.evaluate(({safeStorage})=>{
      safeStorage.isEncryptionAvailable=()=>true;
      safeStorage.encryptString=text=>Buffer.from(text);
      safeStorage.decryptString=buffer=>buffer.toString();
    });
    const local=page.locator('#local-reference');
    await local.selectOption({index:1});await idle();
    assert.ok(await local.inputValue());
    configure('fixture-after');
    await page.locator('#local-refresh').click();await idle();
    assert.equal(await local.inputValue(),'');
    assert.ok((await page.locator('.local-row').innerText()).includes('fixture-after'));
    assert.ok((await page.locator('.local-row').innerText()).includes('.claude/settings.json'));
    fs.writeFileSync(settings,'invalid');
    await page.locator('#local-refresh').click();await idle();
    assert.equal(await page.locator('#local-use-conversation').count(),1);
    await page.locator('[data-tab="api"]').click();await idle();
    const url='https://example.invalid/v1';
    await page.locator('#connection-name').fill('fixture');
    await page.locator('#base-url').fill(url);
    await page.locator('#api-key').fill('synthetic');
    await page.locator('#target-model').fill('saved-model');
    await page.locator('#save-connection').click();await idle();
    const id=await page.locator('#saved-connection').inputValue();
    assert.ok(id);
    assert.equal(await page.locator('#api-key').inputValue(),'');
    const result=await page.evaluate(async ({id,url})=>{
      const state=await window.monitor.call('bootstrap');
      const row=(await window.monitor.connections()).find(c=>c.id===id);
      const payload={kind:'check',preflight:true,connection_id:id,model:'edited-model',base_url:url,protocol:row.protocol,
        request_limit:50,token_limit:100000,reference:state.references[0].id};
      const estimate=await window.monitor.call('estimate',payload);
      let denied=false;
      try { await window.monitor.call('estimate',{...payload,base_url:'https://different.invalid/v1'}); }
      catch(e){denied=e.message.includes('connection_required');}
      return [estimate.summary.model,denied,'api_key' in row];
    },{id,url});
    assert.deepEqual(result,['edited-model',true,false]);
    await page.locator('#target-model').fill('new-model');
    assert.equal(await page.locator('#saved-connection').inputValue(),id);
    await page.locator('#base-url').fill('https://different.invalid/v1');
    assert.equal(await page.locator('#saved-connection').inputValue(),'');
    assert.equal(await page.locator('#api-key').inputValue(),'');
    console.log('PASS: default model changes, invalid config fallback, saved model edit and endpoint separation. No model requests.');
  } finally {
    if(app)await app.close();
    fs.rmSync(dir,{recursive:true,force:true});
  }
}
check().catch(err=>{console.error(err);process.exitCode=1;});

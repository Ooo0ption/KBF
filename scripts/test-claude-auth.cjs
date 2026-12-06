// Isolated Electron -> saved connection -> Python relay regression. No real credentials.
const {_electron}=require('playwright');
const fs=require('node:fs');const os=require('node:os');const path=require('node:path');
const http=require('node:http');const assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..');
(async()=>{
 const folder=fs.mkdtempSync(path.join(os.tmpdir(),'modelmonitor-claude-auth-'));
 const config=path.join(folder,'test-home/.claude/settings.json');fs.mkdirSync(path.dirname(config),{recursive:true});
 let seen;const server=http.createServer((req,res)=>{let raw='';req.on('data',c=>raw+=c);req.on('end',()=>{seen={headers:req.headers,url:req.url,body:JSON.parse(raw)};res.writeHead(200,{'Content-Type':'application/json'});res.end('{"content":[{"type":"text","text":"OK"}]}');});});
 await new Promise(r=>server.listen(0,'127.0.0.1',r));
 const original={env:{ANTHROPIC_BASE_URL:'https://example.invalid/coding',ANTHROPIC_AUTH_TOKEN:'synthetic-bearer',ANTHROPIC_MODEL:'kimi-test',ANTHROPIC_DEFAULT_HAIKU_MODEL:'kimi-test'},permissions:{allow:['Read']}};
 fs.writeFileSync(config,JSON.stringify(original));
 const env={...process.env,MODELMONITOR_TEST_DATA:folder};delete env.ELECTRON_RUN_AS_NODE;
 let app;
 try{
  app=await _electron.launch({...(process.env.MODELMONITOR_EXECUTABLE?{executablePath:process.env.MODELMONITOR_EXECUTABLE,args:[]}:{args:[root]}),env,timeout:60000});const page=await app.firstWindow();await page.waitForSelector('[data-tab="manual"]',{timeout:60000}); await page.locator('[data-tab="manual"]').click();
  await page.waitForSelector('#answers',{timeout:60000});
  const result=await page.evaluate(async base=>{
   const row=await window.monitor.prepareClientConnection({client:'claude',base_url:base,api_key:'synthetic-bearer'});
   if('api_key' in row.connection)throw new Error('credential exposed');
   await window.monitor.call('proxy_start',{connection_id:row.connection.id});
   await window.monitor.call('takeover',{client:'claude',configuration_id:row.configuration_id,consent:true});
   return row.connection;
  },`http://127.0.0.1:${server.address().port}/coding`);
  assert.equal(result.auth_scheme,'bearer');
  const live=JSON.parse(fs.readFileSync(config)).env;
  const response=await fetch(live.ANTHROPIC_BASE_URL+'/v1/messages?beta=true',{method:'POST',headers:{'Authorization':'Bearer '+live.ANTHROPIC_AUTH_TOKEN,'Content-Type':'application/json','User-Agent':'claude-cli/test','x-app':'cli'},body:JSON.stringify({model:live.ANTHROPIC_MODEL,max_tokens:16,messages:[{role:'user',content:'OK'}]})});
  assert.equal(response.status,200);await response.text();
  assert.equal(seen.headers.authorization,'Bearer synthetic-bearer');assert.equal(seen.headers['x-api-key'],undefined);assert.equal(seen.headers['user-agent'],'claude-cli/test');assert.equal(seen.url,'/coding/v1/messages?beta=true');assert.equal(seen.body.model,'kimi-test');
  await page.evaluate(async()=>{await window.monitor.call('restore');await window.monitor.call('proxy_stop');});
  assert.deepEqual(JSON.parse(fs.readFileSync(config)),original);
  console.log('CLAUDE_AUTH_PASS: credential stays private; encrypted saved connection retains bearer auth; upstream path/model/client identity preserved; config restored');
 }finally{if(app)await app.close();await new Promise(r=>server.close(r));fs.rmSync(folder,{recursive:true,force:true});}
})().catch(e=>{console.error(e);process.exitCode=1;});

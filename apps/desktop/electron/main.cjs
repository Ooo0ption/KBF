const { app, BrowserWindow, ipcMain, clipboard, dialog, safeStorage, shell } = require('electron');
const { spawn } = require('node:child_process');
const { createInterface } = require('node:readline');
const fs = require('node:fs');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { attachRecoveryCrypto } = require('./recovery-crypto.cjs');

let window, child, closing = false, ready, quitPending = false;
let serial = 0;
const transientConnections = new Map();
let savedConnectionsUnlocked = false;
let currentLanguage='zh';
let startEngine, restarting, restartCount=0;
const tr=(zh,en)=>currentLanguage==='zh'?zh:en;
const pending = new Map();
const root = path.resolve(__dirname, '../../..');
const allowed = new Set(['ui_language','bootstrap','reference_sync','reference_sync_status','task_progress','questions','manual','manual_calibrate','estimate','start','cancel',
  'draft_save','draft_load','manual_session_create','report_export','reanalyze','proxy_start','takeover','restore','restore_preserve','proxy_stop','local_scan','local_add_manual','task_log_export','settings_logs','settings_log']);
const entry = pathToFileURL(path.join(root, 'dist/index.html')).href;
// Keep the existing data location and one lock across source/packaged versions.
app.setName('ModelMonitor');
app.setPath('userData',process.env.MODELMONITOR_TEST_DATA || path.join(app.getPath('appData'),'modelmonitor-desktop'));
if(process.platform==='win32')app.setAppUserModelId('org.modelmonitor.desktop');
let activateWhenReady=false;
function activateWindow(){
  if(!window || window.isDestroyed()){activateWhenReady=true;return;}
  if(window.isMinimized())window.restore();
  window.show();window.focus();
}

function validate(event) {
  if (!window || event.sender !== window.webContents || event.senderFrame !== window.webContents.mainFrame || event.senderFrame.url !== entry)
    throw new Error('Untrusted caller');
}
function dataRoot() { return process.env.MODELMONITOR_TEST_DATA || app.getPath('userData'); }
async function request(action, data = {}) {
  if(restarting)await restarting;
  if (!child || child.exitCode!==null || child.signalCode!==null) {
    if(!restarting){
      if(!startEngine || restartCount>=1)throw new Error('engine_unavailable');
      restartCount++;
      restarting=startEngine().finally(()=>{restarting=null;});
    }
    await restarting;
  }
  return new Promise((resolve, reject) => {
    const id = ++serial;
    const timer = setTimeout(() => { pending.delete(id); reject(new Error('engine_timeout')); }, 60000);
    pending.set(id, { resolve, reject, timer });
    child.stdin.write(JSON.stringify({ id, action, data }) + '\n', (error) => {
      if (error) { clearTimeout(timer); pending.delete(id); reject(new Error('engine_unavailable')); }
    });
  });
}
function credentials() {
  const file = path.join(dataRoot(), 'connections.enc');
  if (!fs.existsSync(file)) return [];
  return JSON.parse(safeStorage.decryptString(fs.readFileSync(file)));
}
function publicConnections() { return [...(savedConnectionsUnlocked?credentials():[]),...transientConnections.values()].map(({ api_key, ...row }) => row); }
function saveConnection(data) {
  savedConnectionsUnlocked = true;
  if (!safeStorage.isEncryptionAvailable() || (process.platform === 'linux' && safeStorage.getSelectedStorageBackend() === 'basic_text'))
    throw new Error('credential_storage_unavailable');
  const rows = credentials();
  const existing = rows.find(row => row.id === data.connection_id);
  const sameEndpoint=existing && existing.base_url===data.base_url && existing.protocol===data.protocol;
  const key = data.api_key || (sameEndpoint && existing.api_key);
  if (!key || !data.base_url || !data.model || !String(data.name || '').trim()) throw new Error('connection_required');
  const row = { id: existing?.id || require('node:crypto').randomUUID(), name: String(data.name).trim().slice(0,80),
    base_url: String(data.base_url), model: String(data.model), protocol: String(data.protocol), api_key:String(key),
    auth_scheme: ['bearer','x-api-key'].includes(data.auth_scheme) ? data.auth_scheme :
      existing?.auth_scheme || (data.protocol === 'anthropic-messages' ? 'x-api-key' : 'bearer') };
  if (existing) rows[rows.indexOf(existing)] = row; else rows.push(row);
  const file = path.join(dataRoot(),'connections.enc');
  fs.writeFileSync(file+'.tmp',safeStorage.encryptString(JSON.stringify(rows)),{mode:0o600});
  fs.renameSync(file+'.tmp',file);
  return publicConnections();
}

if (!app.requestSingleInstanceLock()) app.quit();
else {
  app.on('second-instance', activateWindow);
  app.whenReady().then(async () => {
    fs.mkdirSync(dataRoot(), { recursive: true });
    const languageFile=path.join(dataRoot(),'ui-language.json');
    try{currentLanguage=JSON.parse(fs.readFileSync(languageFile,'utf8'))==='en'?'en':'zh';}catch{}
    const packaged = app.isPackaged;
    const python = process.env.MODELMONITOR_PYTHON || path.join(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
    const binary = path.join(process.resourcesPath, 'engine', process.platform === 'win32' ? 'modelmonitor-engine.exe' : 'modelmonitor-engine');
    const args = ['--data', dataRoot(), '--references', packaged ? path.join(process.resourcesPath, 'references') : path.join(root, 'resources/references')];
    if (!packaged) args.unshift(path.join(root, 'engines/kbf/service.py'));
    const useParentCredentials = process.platform === 'darwin';
    if (useParentCredentials) args.push('--credential-fd', '3');
    startEngine = () => new Promise((resolve, reject) => {
      child = spawn(packaged ? binary : python, args, { windowsHide: true,
        env: { ...process.env, ...(process.env.MODELMONITOR_TEST_DATA ? { MODELMONITOR_TEST_HOME:path.join(dataRoot(),'test-home') } : {}),
          PYTHONIOENCODING: 'utf-8', PYTHONUNBUFFERED: '1' }, stdio: useParentCredentials ? ['pipe','pipe','pipe','pipe'] : ['pipe','pipe','pipe'] });
      if (useParentCredentials) attachRecoveryCrypto(child.stdio[3], safeStorage);
      child.on('error', () => reject(new Error('engine_start_failed')));
      const lines = createInterface({ input: child.stdout });
      lines.on('line', line => {
        try {
          const message = JSON.parse(line);
          if (message.ready) resolve();
          const item = pending.get(message.id);
          if (item) { clearTimeout(item.timer); pending.delete(message.id);
            message.error ? item.reject(new Error(message.error)) : item.resolve(message.result); }
        } catch { /* Do not forward research-script output or raw diagnostics. */ }
      });
      child.stderr.on('data', () => {});
      child.stdin.on('error',()=>{});
      child.on('exit', () => {
        reject(new Error('engine_exited'));
        for (const item of pending.values()) { clearTimeout(item.timer); item.reject(new Error('engine_exited')); }
        pending.clear();
      });
    });
    ready=startEngine();
    try { await ready; } catch {
      dialog.showErrorBox('ModelMonitor',tr('检测引擎无法启动。开发环境请先运行 npm run setup。','The local engine could not start. In development, run npm run setup.'));
      app.exit(1); return;
    }
    ipcMain.handle('monitor:call', async (event, action, data) => {
      validate(event);
      if (!allowed.has(action)) throw new Error('unsupported_action');
      if(action==='ui_language'){
        currentLanguage=data.language==='en'?'en':'zh';
        fs.writeFileSync(languageFile,JSON.stringify(currentLanguage));
        return {language:currentLanguage};
      }
      if (data.connection_id && ['start','estimate','proxy_start'].includes(action)) {
        const connection = transientConnections.get(data.connection_id) || (savedConnectionsUnlocked ? credentials().find(c => c.id === data.connection_id) : null);
        if (!connection) throw new Error('connection_required');
        if ((data.base_url && data.base_url!==connection.base_url) ||
            (data.protocol && data.protocol!==connection.protocol)) throw new Error('connection_required');
        data = { ...data, ...connection, model: data.model ?? connection.model, api_key: data.api_key || connection.api_key };
      }
      if (['start','estimate'].includes(action) && data.contrast_id) {
        const contrast = savedConnectionsUnlocked ? credentials().find(c => c.id === data.contrast_id) : null;
        if (!contrast) throw new Error('connection_required');
        data = { ...data, contrast };
      }
      return request(action, data);
    });
    const settingsPaths = () => ({references:path.join(dataRoot(),'references'),logs:path.join(dataRoot(),'logs'),
      bundled:packaged?path.join(process.resourcesPath,'references'):path.join(root,'resources/references')});
    ipcMain.handle('monitor:settings', event => {validate(event);return {paths:settingsPaths(),version:app.getVersion()};});
    ipcMain.handle('monitor:openSettingsFolder', async (event, kind) => {
      validate(event);
      const target=settingsPaths()[kind];
      if(!Object.hasOwn(settingsPaths(),kind) || typeof target!=='string')throw new Error('invalid_input');
      if(kind!=='bundled')fs.mkdirSync(target,{recursive:true});
      if(await shell.openPath(target))throw new Error('operation_failed');
      return true;
    });
    ipcMain.handle('monitor:copy', (event, text) => { validate(event); clipboard.writeText(String(text)); });
    ipcMain.handle('monitor:paste', event => { validate(event); return clipboard.readText(); });
    ipcMain.handle('monitor:unlockConnections', event => { validate(event); savedConnectionsUnlocked=true; return publicConnections(); });
    ipcMain.handle('monitor:chooseLocalDirectory', async event => {
      validate(event);
      const result=await dialog.showOpenDialog(window,{properties:['openDirectory']});
      return result.canceled ? null : request('local_add_directory',{directory:result.filePaths[0]});
    });
    ipcMain.handle('monitor:connections', event => { validate(event); return publicConnections(); });
    ipcMain.handle('monitor:saveConnection', (event, data) => {
      validate(event);
      return saveConnection(data);
    });
    ipcMain.handle('monitor:discoverConnection', async (event, client) => {
      validate(event);
      if (!['codex','claude'].includes(client)) throw new Error('unsupported_client');
      const connection=await request('discover_client',{client});
      const row={...connection,id:'session-'+require('node:crypto').randomUUID()};
      transientConnections.set(row.id,row);return publicConnections();
    });
    ipcMain.handle('monitor:prepareClientConnection', async (event, data) => {
      validate(event);
      if (!['codex','claude'].includes(data.client)) throw new Error('unsupported_client');
      const selected=data.connection_id ? transientConnections.get(data.connection_id) || (savedConnectionsUnlocked?credentials().find(c=>c.id===data.connection_id):null) : null;
      if(data.connection_id && !selected)throw new Error('connection_required');
      const prepared=await request('prepare_client',{client:data.client,configuration_id:data.configuration_id,
        overrides:selected || {base_url:data.base_url,model:data.model,api_key:data.api_key}});
      const row={...prepared.connection,id:'session-'+require('node:crypto').randomUUID()};
      transientConnections.set(row.id,row);
      const {api_key,...publicRow}=row;
      return {connection:publicRow,configuration_id:prepared.configuration_id};
    });
    ipcMain.handle('monitor:export', async (event, kind, data) => {
      validate(event);
      if (!['report','reference','task_log','history','logs'].includes(kind)) throw new Error('unsupported_action');
      const csv = kind==='history' && data.format==='csv';
      const result = await request(kind + '_export', kind==='reference'?{...data,bundle:true}:data);
      const ext=csv?'csv':'json';
      const file = await dialog.showSaveDialog(window, { defaultPath:'modelmonitor-'+kind+'.'+ext,
        filters:[{name:csv?'CSV':'JSON',extensions:[ext]}] });
      if (!file.canceled) fs.writeFileSync(file.filePath,csv?result.content:JSON.stringify(result,null,2));
      return !file.canceled;
    });
    ipcMain.handle('monitor:import', async event => {
      validate(event);
      const file = await dialog.showOpenDialog(window, { properties: ['openFile'], filters: [{ name: 'KBF reference', extensions: ['json'] }] });
      if (file.canceled) return null;
      if (fs.statSync(file.filePaths[0]).size > 20_000_000) throw new Error('invalid_reference');
      return request('reference_import', { reference_data: JSON.parse(fs.readFileSync(file.filePaths[0], 'utf8')) });
    });
    window = new BrowserWindow({ width: 1280, height: 880, minWidth: 760, minHeight: 720,
      show:!process.env.MODELMONITOR_TEST_DATA || process.env.MODELMONITOR_TEST_VISIBLE==='1',
      title: 'ModelMonitor', backgroundColor: '#ffffff', autoHideMenuBar: true,
      webPreferences: { preload: path.join(__dirname, 'preload.cjs'), contextIsolation: true, nodeIntegration: false, sandbox: true,
        backgroundThrottling:!process.env.MODELMONITOR_TEST_DATA } });
    window.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
    window.on('close', event => {
      if (!closing) { event.preventDefault(); app.quit(); }
    });
    window.webContents.on('will-navigate', (event, url) => { if (url !== entry) event.preventDefault(); });
    window.webContents.session.setPermissionRequestHandler((_, __, callback) => callback(false));
    await window.loadFile(path.join(root, 'dist/index.html'));
    if(activateWhenReady)activateWindow();
  });
  app.on('before-quit', event => {
    if (closing || !child) return;
    event.preventDefault();
    if (quitPending) return;
    quitPending = true;
    (async () => {
      try {
        const state = await request('bootstrap');
        if (state.tasks.some(t => t.status === 'running') || state.clients.recovery_pending) {
          const choice = await dialog.showMessageBox(window, { type: 'question', buttons: [tr('取消','Cancel'),tr('停止任务并恢复连接后退出','Stop, restore and quit')], defaultId: 0, cancelId: 0,
            message: tr('退出将停止后续检测请求并恢复原连接。在途请求仍可能计费。','Quitting stops future requests and restores the original connection. In-flight requests may still be billed.') });
          if (choice.response !== 1) return;
        }
        const result = await request('shutdown');
        if (!result.restored) { dialog.showErrorBox('ModelMonitor',tr('配置存在外部修改，恢复未完成。请先处理冲突，接管记录已加密保留。','External configuration changes prevent restoration. Resolve the conflict first. The encrypted recovery record is retained.')); return; }
        closing = true; child.kill(); app.quit();
      } catch {
        if(child?.exitCode!==null || child?.signalCode!==null){
          if(fs.existsSync(path.join(dataRoot(),'recovery.enc'))){
            const choice=await dialog.showMessageBox(window,{type:'warning',buttons:[tr('取消','Cancel'),tr('保留恢复记录并退出','Keep recovery record and quit')],defaultId:0,cancelId:0,
              message:tr('检测引擎不可用，尚未确认连接恢复。加密记录会保留，重启后请先恢复原连接。','The engine is unavailable and restoration is unconfirmed. Encrypted recovery records will remain. Restore the original connection after restarting.')});
            if(choice.response!==1)return;
          }
          closing=true;child?.kill();app.quit();
        }else dialog.showErrorBox('ModelMonitor',tr('无法确认连接已恢复，已取消退出。请处理恢复状态后重试。','Could not confirm restoration. Exit cancelled. Resolve recovery status and try again.'));
      } finally { quitPending = false; }
    })();
  });
  app.on('window-all-closed', () => app.quit());
}

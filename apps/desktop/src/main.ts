import './style.css';
import './appearance.css';
import './local-connections.css';
import './reference-sync.css';
import { metricTone } from './result-metrics';
import { copy } from './i18n';
import { helpSections } from './help';
import { fieldHelp } from './field-help';
import { pageGuides } from './page-guide';
import { settingsView, bindSettings, settingsIcon } from './settings';

type Row = Record<string, any>;
interface Bridge {
  settings(): Promise<Row>;
  openSettingsFolder(kind: string): Promise<boolean>;
  call(action: string, data?: Row): Promise<any>;
  copy(text: string): Promise<void>;
  readClipboard(): Promise<string>;
  exportFile(kind: string, data: Row): Promise<boolean>;
  importFile(): Promise<any>;
  saveConnection(data: Row): Promise<Row[]>;
  connections(): Promise<Row[]>;
  chooseLocalDirectory(): Promise<Row[]|null>;
  unlockConnections(): Promise<Row[]>;
  discoverConnection(client: string): Promise<Row[]>;
  prepareClientConnection(data: Row): Promise<Row>;
}
declare global { interface Window { monitor: Bridge } }
const api = window.monitor;
// Temporarily hide client-access entry points; retain the implementation for later.
const showClientAccess = false;
let lang: 'zh' | 'en' = localStorage.getItem('language') === 'en' ? 'en' : 'zh';
type Appearance = 'day' | 'night';
let appearance: Appearance = localStorage.getItem('appearance') === 'day' ? 'day' : 'night';
function applyAppearance(next: Appearance) {
  appearance = next;
  document.documentElement.dataset.appearance = appearance;
  root?.querySelectorAll<HTMLButtonElement>('[data-appearance]').forEach(control => {
    control.setAttribute('aria-pressed', String(control.dataset.appearance === appearance));
  });
}
// Apply before bootstrap so the stored theme is used while the engine loads.
document.documentElement.dataset.appearance = appearance;
let tab = 'local';
let state: Row = { references: [], calibrations: [], reports: [], tasks: [], clients: { clients: [] }, proxy: {} };
let connections: Row[] = [];
let settingsMeta: Row = {};
let selected = localStorage.getItem('reference') || '';
let questions = '';
let draft = '';
let integrity: Row | null = null;
let report: Row | null = null;
let manualRevision = 0;
let copiedQuestions = false;
let librarySearch = '';
let folderEdit: string | null = null;
let syncPoll: ReturnType<typeof setTimeout> | undefined;
let quoteRevision = 0;
let quoteTimer: ReturnType<typeof setTimeout>;
let manualEdited = false;
let manualSession = '';
let draftTimer: ReturnType<typeof setTimeout>;
let viewedReport = '';
let busy = false;
let conflict = false;
let lastRestore: Row | null = null;
let takeoverClient = 'codex';
let clientForm: Row | null = null;
let clientConnection = '';
let preparedConfiguration = '';

let polling = false;
const disclosureStates = new Map<string, boolean>();
// Each task surface owns its connection, reference, confirmation and budget.
// Rendering helpers are shared; mutable task state is not.
const DEFAULT_TOKEN_LIMIT = 500000;
const CODEX_ACCOUNT_TOKEN_LIMIT = 1000000;
type Workspace = { form: Row; estimate: Row | null; touched: boolean; reference: string; route: string };
const workspaces: Record<string, Workspace> = Object.fromEntries(['api','clients','maintenance'].map(page=>[page,{
  form:{protocol:'openai-chat',kind:page==='maintenance'?'calibrate':'audit',request_limit:100,token_limit:DEFAULT_TOKEN_LIMIT},
  estimate:null,touched:false,reference:page==='clients'?'':localStorage.getItem('reference:'+page)||'',route:''
}]));
const taskWorkspace = () => workspaces[tab] || workspaces.api;
let manualReference = selected;
let loadedManualReference = '';
let useReference = '';
const root = document.querySelector<HTMLDivElement>('#app')!;
const escape = (v: unknown) => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]!));
const t = (key: string): string => (copy[lang] as Record<string, string>)[key] || (copy.en as Record<string,string>)[key] || (lang==='zh'?'暂无说明':'No description available');
const labelValue=(v:unknown)=>((copy[lang] as Record<string,string>)[String(v)] || String(v));
const button = (id: string, key: string, cls = '') => `<button id="${id}" class="${cls}">${t(key)}</button>`;
const option = (value: string, label: string, current: string) => `<option value="${escape(value)}" ${value === current ? 'selected' : ''}>${escape(label)}</option>`;
const ref = () => state.references.find((r: Row) => r.id === selected);
function canonicalModel(model:string){
  const name=model.trim().toLowerCase().split('/').at(-1) || '';
  return ({'deepseek-flash':'deepseek-v4.1-flash','deepseek-v4-flash':'deepseek-v4.1-flash',
    'claude-sonnet-4-6':'claude-sonnet-4.6','claude-opus-4-6':'claude-opus-4.6'} as Record<string,string>)[name] || name;
}
function newestReference(a:Row,b:Row){
  return (b.date||'').localeCompare(a.date||'') || (b.synced||'').localeCompare(a.synced||'');
}
function suggestedReference(model:string){
  return state.references.filter((r:Row)=>r.baseline_available && canonicalModel(r.model)===canonicalModel(model)).sort(newestReference)[0];
}
function rememberReference(){
  if(tab==='manual')manualReference=selected;
  if(workspaces[tab]){
    taskWorkspace().reference=selected;
    if(tab!=='clients')localStorage.setItem('reference:'+tab,selected);
  }
}
async function navigate(next:string, reference?:string){
  quoteRevision++;
  await saveDraft();captureApi();rememberReference();
  tab=next;
  if(tab==='manual')selected=reference ?? manualReference;
  else if(workspaces[tab])selected=reference ?? taskWorkspace().reference;
  if(reference!==undefined && workspaces[tab]){taskWorkspace().touched=true;taskWorkspace().estimate=null;if(tab==='api')taskWorkspace().form.preparation_id='';}
  if(tab==='api'){taskWorkspace().form.via_proxy=false;if(!['audit','check'].includes(taskWorkspace().form.kind))taskWorkspace().form.kind='audit';}
  await refresh();
  if(tab==='manual' && selected!==loadedManualReference)await loadReference();
  rememberReference();render();window.scrollTo({top:0});
}
function syncClientTask(){
  const w=workspaces.clients,c=connections.find(c=>c.id===state.proxy.connection_id);
  if(!state.proxy.running || !c){w.route='';return;}
  const route=JSON.stringify([c.id,c.model,c.base_url,c.protocol]);
  if(w.route!==route){
    w.reference=suggestedReference(c.model)?.id || '';w.touched=false;w.estimate=null;w.route=route;
    w.form={...w.form,...c,connection_id:c.id,kind:'audit',via_proxy:true,open:false};
  }
  const maintenance=workspaces.maintenance;
  if(maintenance.form.via_proxy && maintenance.form.connection_id!==c.id){
    maintenance.form={...maintenance.form,...c,connection_id:c.id};maintenance.estimate=null;
  }
  if(tab==='clients')selected=w.reference;
}
const value = (id: string) => (document.getElementById(id) as HTMLInputElement | HTMLSelectElement | null)?.value || '';
const checked = (id: string) => (document.getElementById(id) as HTMLInputElement | null)?.checked || false;
const fmtDate = (date: string) => date && Number.isFinite(new Date(date).getTime()) ? new Date(date).toLocaleString(lang === 'zh' ? 'zh-CN' : 'en-US') : '—';
const fmtNumber = (n:number) => Number(n).toLocaleString(lang==='zh'?'zh-CN':'en-US');

function toast(message: string, error = false) {
  document.querySelector('.toast')?.remove();
  const box = document.createElement('div'); box.className = `toast ${error ? 'error' : ''}`;
  box.setAttribute('role', error ? 'alert' : 'status'); box.textContent = message; document.body.append(box);
  setTimeout(() => box.remove(), 6500);
}
async function action(fn: () => Promise<void>) {
  if (busy) return;
  document.querySelector('.toast')?.remove();
  busy = true;
  root.setAttribute('aria-busy','true');
  try { await fn(); } catch (error) {
    const raw = error instanceof Error ? error.message : '';
    const key = raw.match(/(?:Error:\s*)?([a-z]+(?:_[a-z]+)+)\s*$/)?.[1] || 'operation_failed';
    if(['invalid_endpoint','protocol_path_mismatch','https_required'].includes(key)){
      const id=tab==='local'?'local-add-url':'base-url';
      const field=document.getElementById(id) as HTMLInputElement|null;
      const hint=document.getElementById(id+'-hint');
      if(field && hint && field.getClientRects().length && !field.disabled){
        field.setAttribute('aria-invalid','true');
        hint.textContent=t(key);hint.hidden=false;field.focus();
        return;
      }
    }
    if(tab==='local' && ['client_configuration_changed','local_connection_missing','local_credentials_missing','local_login_unavailable','invalid_configuration'].includes(key)){
      try{await refresh();render();}catch{/* Show the original connection error. */}
    }
    toast(t(key) === key ? t('operation_failed') : t(key), true);
  } finally { busy = false; root.setAttribute('aria-busy','false'); }
}
async function refresh() {
  state = await api.call('bootstrap');
  connections = await api.connections();
  if(tab==='settings')settingsMeta=await api.settings();
  syncClientTask();
  if (!ref() && tab!=='clients' && tab!=='local') selected = state.references.find((r: Row) => r.model === 'openai/gpt-5.4')?.id || state.references[0]?.id || '';
}
function showStartedTask(task:Row, preparationId?:string){
  // The start reply already contains the new task. Don't rescan local clients.
  const previous=state.tasks.find((row:Row)=>row.id===preparationId);
  if(previous)previous.consumed_by=task.id;
  nextPoll=0;
  state.tasks=[task,...state.tasks.filter((row:Row)=>row.id!==task.id)];
  render();
}
async function loadReference() {
  rememberReference();
  if(workspaces[tab])taskWorkspace().estimate=null;
  if(tab!=='manual')return;
  if (!selected) return;
  localStorage.setItem('reference', selected);
  questions = (await api.call('questions', { reference: selected })).text;
  const sessions=(state.manual_sessions || []).filter((s:Row)=>s.reference===selected);
  const remembered=localStorage.getItem('manual-session:'+selected);
  let session=sessions.find((s:Row)=>s.id===remembered) || sessions[0];
  if (!session) {
    session=await api.call('manual_session_create',{reference:selected,migrate_legacy:true});
    state.manual_sessions=[...(state.manual_sessions||[]),session];
  }
  manualSession=session.id;localStorage.setItem('manual-session:'+selected,manualSession);
  const saved=await api.call('draft_load', { reference: selected,session:manualSession });
  draft=saved.text;
  loadedManualReference=selected;
  manualRevision++;
  integrity = null; report = null; manualEdited = false; copiedQuestions = false;
}
const calOptions = (mode: string, current = '') => option('', t('autoCalibration'), current) + state.calibrations
  .filter((c: Row) => c.reference === selected && c.environment.mode === mode && c.method===ref()?.method)
    .map((c: Row) => option(c.id, `${fmtDate(c.created)} · ${c.environment.client || c.environment.protocol} · ${t(c.provenance?.purpose || (c.source.startsWith('published-')?'published-reference':'trusted-reference'))}`, current)).join('');

const familyOrder = ['GPT','Claude','Gemini','DeepSeek','Qwen','GLM','Kimi','Llama','MiniMax','Hunyuan','Seed'];
function familyName(r:Row):string {
  const name=r.model.split('/').at(-1).toLowerCase();
  if(/^hy(?:[-\d]|$)/.test(name))return 'Hunyuan';
  return familyOrder.find(f=>name.includes(f.toLowerCase())) || r.family || 'Other';
}
function modelOrder(a:Row,b:Row):number {
  const af=familyName(a),bf=familyName(b);
  const ai=familyOrder.indexOf(af),bi=familyOrder.indexOf(bf);
  if(af!==bf)return (ai<0?99:ai)-(bi<0?99:bi) || af.localeCompare(bf);
  const version=(name:string)=>(name.split('/').at(-1)?.match(/\d+(?:[.-]\d+)*/)?.[0] || '0').split(/[.-]/).map(Number);
  const av=version(a.model),bv=version(b.model);
  for(let i=0;i<Math.max(av.length,bv.length);i++){const d=(bv[i]||0)-(av[i]||0);if(d)return d;}
  return a.model.localeCompare(b.model);
}
function latestReferences():Row[] {
  const rows=new Map<string,Row>();
  for(const r of state.references){const previous=rows.get(r.model);if(!previous || newestReference(r,previous)<0)rows.set(r.model,r);}
  return [...rows.values()].sort(modelOrder);
}
function modelOptions(current:string) {
  const grouped=new Map<string,Row[]>();
  for(const r of latestReferences()){const family=familyName(r);grouped.set(family,[...(grouped.get(family)||[]),r]);}
  return [...grouped].map(([family,rows])=>`<optgroup label="${escape(family)}">${rows.map(r=>option(r.model,r.model.split('/').at(-1),current)).join('')}</optgroup>`).join('');
}
const percent=(n:unknown)=>typeof n==='number' && Number.isFinite(n)?`${(n*100).toFixed(1)}%`:'—';
function metricSummary(r:Row){return r.metrics?percent(r.metrics.error_rate):t(r.status);}
function metricsContent(r:Row|null,withReport=false) {
  const m=r?.metrics, tone=metricTone(m);
  return `<div class="metric-heading"><h2>${t('errorRateTitle')}</h2><span>${escape(r?.model?.split('/').at(-1) || ref()?.model?.split('/').at(-1) || '')}</span></div>
    <div class="metric-grid ${tone}"><div><span>${t('currentError')}</span><strong>${percent(m?.error_rate)}</strong><small>${t('thisResponse')}</small></div>
    <div><span>${t('cp99Label')}</span><strong>${percent(m?.cp99_p0)}</strong><small>${t('cp99Description')}</small></div></div>
    <div class="metric-foot"><span class="${tone}">${tone!=='neutral'?t(tone==='above'?'aboveThreshold':'withinThreshold'):t(m?'thresholdUnavailable':r?.status || 'awaitingResult')}</span>${withReport&&r?`<button class="text-button" data-report-view="${r.id}">${t('details')} →</button>`:''}</div><p class="result-disclaimer">${t('continuousResultNote')}</p>`;
}
function referenceBar() {
  const r = ref();
  return `<section class="reference-bar"><div class="reference-fields"><div class="reference-emblem" aria-hidden="true">${escape(r?familyName(r)[0]:'○')}</div>
    <label>${t('model')}<select id="reference-model">${!r?option('',t('chooseReference'),''):''}${modelOptions(r?.model || '')}</select></label>
    <label class="reference-version">${t('version')}<select id="reference-version" ${!r?'disabled':''}>${r?state.references.filter((x:Row)=>x.model===r.model).sort(newestReference).map((x:Row)=>option(x.id,`${x.date.slice(0,10)} · ${x.version.slice(0,6)}`,selected)).join(''):option('',t('chooseReference'),'')}</select></label>
    <button data-reference-refresh class="small" title="${t('refreshReferences')}" aria-label="${t('refreshReferences')}">↻</button><div class="reference-meta"><span>${t('count')}</span><strong>${r?.count ?? '—'} <small>${t('questions')}</small></strong></div></div></section>`;
}

function disclosure(key: string, initiallyOpen = false) {
  return `data-disclosure="${escape(key)}" ${(disclosureStates.get(key) ?? initiallyOpen)?'open':''}`;
}
function rememberDisclosures(scope: ParentNode = root) {
  scope.querySelectorAll<HTMLDetailsElement>('details[data-disclosure]').forEach(el => {
    disclosureStates.set(el.dataset.disclosure!,el.open);
  });
}
function replaceContent(target: HTMLElement, content: () => string) {
  rememberDisclosures(target);
  const active=document.activeElement as HTMLElement | null;
  const focused=active && target.contains(active) ? active : null;
  const controls='button[data-cancel],button[data-report-view],button[data-use],button[data-ref-export],button[data-ref-calibrate],button[data-field-help],button[data-task-detail],button[data-log-export]';
  const controlKey=(el:HTMLElement)=>JSON.stringify(el.dataset);
  const existingControls=new Map(Array.from(target.querySelectorAll<HTMLButtonElement>(controls)).map(el=>[controlKey(el),el]));
  const existing=new Map(Array.from(target.querySelectorAll<HTMLDetailsElement>('details[data-disclosure]'))
    .map(el=>[el.dataset.disclosure!,el]));
  const next=target.cloneNode(false) as HTMLElement;
  next.innerHTML=content();
  // Keep the actual disclosure and summary nodes stable while their data updates.
  // This also avoids interrupting a click or keyboard focus at a polling boundary.
  Array.from(next.querySelectorAll<HTMLDetailsElement>('details[data-disclosure]')).reverse().forEach(fresh=>{
    const previous=existing.get(fresh.dataset.disclosure!);
    const summary=previous?.querySelector(':scope > summary');
    const newSummary=fresh.querySelector(':scope > summary');
    if(previous && summary && newSummary){
      summary.innerHTML=newSummary.innerHTML;
      previous.replaceChildren(summary,...Array.from(fresh.childNodes).filter(node=>node!==newSummary));
      previous.open=fresh.open;fresh.replaceWith(previous);
    }
  });
  next.querySelectorAll<HTMLButtonElement>(controls).forEach(fresh=>{
    const previous=existingControls.get(controlKey(fresh));
    if(previous){previous.textContent=fresh.textContent;previous.disabled=fresh.disabled;fresh.replaceWith(previous);}
  });
  target.replaceChildren(...Array.from(next.childNodes));
  if(focused?.isConnected)focused.focus({preventScroll:true});
}
function updateTasks() {
  const target=document.getElementById('tasks');
  if(target)replaceContent(target,tasksContent);
  const dialog=document.getElementById('task-info-dialog') as HTMLDialogElement|null;
  if(dialog?.open && dialog.dataset.liveTask)openTaskDetails(dialog.dataset.liveTask);
}
let activeHelpButton: HTMLButtonElement | null = null;
function closeFieldHelp(restoreFocus = false) {
  const panel=document.getElementById('field-help-panel');
  const button=activeHelpButton;
  if(panel?.matches(':popover-open'))panel.hidePopover();
  button?.setAttribute('aria-expanded','false');activeHelpButton=null;
  if(restoreFocus && button?.isConnected)button.focus({preventScroll:true});
}
function positionFieldHelp() {
  const panel=document.getElementById('field-help-panel');
  if(!panel?.matches(':popover-open') || !activeHelpButton?.isConnected)return;
  const anchor=activeHelpButton.getBoundingClientRect(),box=panel.getBoundingClientRect();
  const left=Math.max(12,Math.min(anchor.left,innerWidth-box.width-12));
  const below=anchor.bottom+8;
  const top=below+box.height<=innerHeight-12?below:Math.max(12,anchor.top-box.height-8);
  panel.style.left=`${left}px`;panel.style.top=`${top}px`;
}
function openFieldHelp(button: HTMLButtonElement) {
  const key=button.dataset.fieldHelp!,info=fieldHelp[lang][key];
  const panel=document.getElementById('field-help-panel')!;
  if(!info)return;
  if(activeHelpButton===button && panel.matches(':popover-open')){closeFieldHelp(true);return;}
  // Modal dialogs make sibling content inert, including a top-layer popover.
  // Keep field help inside its owning dialog so pointer and keyboard work.
  const owner=button.closest('dialog[open]') || root;
  if(panel.parentElement!==owner){closeFieldHelp();owner.append(panel);}
  activeHelpButton?.setAttribute('aria-expanded','false');activeHelpButton=button;
  document.getElementById('field-help-title')!.textContent=info.title;
  document.getElementById('field-help-body')!.innerHTML=`<p>${escape(info.what)}</p><p>${escape(info.how)}</p>${info.example?`<div class="field-help-example"><strong>${t('helpExample')}</strong><p>${escape(info.example)}</p></div>`:''}`;
  button.setAttribute('aria-expanded','true');
  if(!panel.matches(':popover-open'))panel.showPopover();
  positionFieldHelp();
}
function attachFieldHelp() {
  root.querySelectorAll<HTMLInputElement|HTMLSelectElement|HTMLTextAreaElement>('input[id],select[id],textarea[id]').forEach(control=>{
    if(control instanceof HTMLInputElement && control.type==='hidden')return;
    const helpKey=control.id==='task-kind' && tab==='maintenance'?'maintenance-kind':control.id;
    const info=fieldHelp[lang][helpKey];if(!info)return;
    const button=document.createElement('button');button.type='button';button.className='field-help-button';button.textContent='?';
    button.dataset.fieldHelp=helpKey;button.setAttribute('aria-label',`${info.title} — ${t('fieldHelp')}`);
    button.setAttribute('popovertarget','field-help-panel');
    button.setAttribute('aria-haspopup','dialog');button.setAttribute('aria-controls','field-help-panel');button.setAttribute('aria-expanded','false');
    const label=control.closest('label');
    if(label){
      const text=Array.from(label.childNodes).filter(node=>node.nodeType===Node.TEXT_NODE).map(node=>node.textContent).join('').trim();
      const wrapper=document.createElement('div');wrapper.className='field-wrapper'+(label.classList.contains('full')?' full':'');
      const isCheck=control instanceof HTMLInputElement && control.type==='checkbox';
      if(isCheck)wrapper.classList.add('check-field');
      const heading=document.createElement('div');heading.className='field-heading';
      label.replaceWith(wrapper);label.className='';label.htmlFor=control.id;label.replaceChildren(document.createTextNode(text));
      heading.append(label,button);
      if(isCheck)wrapper.append(control,heading);else wrapper.append(heading,control);
    }else if(control.id==='answers'){
      const heading=control.parentElement!.querySelector('h2')!;
      heading.classList.add('field-heading');heading.append(button);
    }else{
      const wrapper=document.createElement('div');wrapper.className='help-search';
      control.replaceWith(wrapper);wrapper.append(control,button);
    }
  });
  for(const id of ['takeover','restore','proxy-stop','proxy-audit','proxy-check','refresh-clients']){
    const control=document.getElementById(id),info=fieldHelp[lang][id];if(!control || !info)continue;
    const wrapper=document.createElement('span');wrapper.className='action-with-help';
    control.replaceWith(wrapper);wrapper.append(control);wrapper.insertAdjacentHTML('beforeend',helpButton(id));
  }
  root.querySelectorAll<HTMLDialogElement>('dialog').forEach(dialog=>dialog.addEventListener('close',()=>{
    const panel=document.getElementById('field-help-panel');
    if(panel && dialog.contains(panel)){closeFieldHelp();root.append(panel);}
  }));
  document.getElementById('field-help-panel')?.addEventListener('beforetoggle',event=>{
    if((event as ToggleEvent).newState==='closed'){
      activeHelpButton?.setAttribute('aria-expanded','false');activeHelpButton=null;
    }
  });
}
function helpButton(key:string,owner=''){
  const info=fieldHelp[lang][key];
  return `<button type="button" class="field-help-button" data-field-help="${key}" data-help-owner="${escape(owner)}" aria-label="${escape(info?.title || '')} — ${t('fieldHelp')}" aria-haspopup="dialog" aria-controls="field-help-panel" aria-expanded="false">?</button>`;
}
function pageGuideDialog(){return `<dialog id="page-guide-dialog" class="compact-dialog" aria-labelledby="page-guide-title"><div class="compact-dialog-heading"><h2 id="page-guide-title">${t('pageGuide')} · ${t(tab==='local'?'localConnections':tab)}</h2><button id="page-guide-close" class="compact-close" aria-label="${t('close')}">×</button></div><ol class="page-guide-steps">${(pageGuides[lang][tab] || []).map(step=>`<li>${escape(step)}</li>`).join('')}</ol></dialog>`;}
function priceNote(p:Row|null|undefined){return `<p class="price-source-note">${t('openrouterEstimate')}${p?.price_model?` · ${escape(p.price_model)}${p.price_basis==='reference-model'?` (${t('referencePriceFallback')})`:''}`:''}</p>`;}
function timingContent(task:Row){const v=task.timing,d=task.failure_detail;return `${task.alignment_hint_count?`<p class="inline-note">${t('alignmentHintNote')} (${task.alignment_hint_count})</p>`:''}${d?`<p class="warning">${t('formatFailure')}: ${t(d.reason)}<br>${t('batchNumber')} ${d.batch} · ${d.batch_size} ${t('count')} · ${t('attemptNumber')} ${d.attempt}</p>`:''}<section class="timing-summary"><h3>${t('timingTitle')}</h3>${v?`<div class="timing-grid">${[['elapsed_ms','timingTotal'],[v.network_active_ms==null?'network_ms':'network_active_ms','timingNetwork'],[v.retry_only_ms==null?'retry_wait_ms':'retry_only_ms','timingRetry'],['other_ms','timingOther']].map(([key,label])=>`<div><span>${t(label)}</span><strong>${(v[key]/1000).toFixed(1)} s</strong></div>`).join('')}</div><p class="inline-note">${t(v.network_active_ms==null?'timingNote':'timingActiveNote')}</p><button class="small" data-log-export="${escape(task.id)}">${t('exportLogs')}</button>`:`<p>${t('logsUnavailable')}</p>`}</section>`;}
function helpView() {
  return `<section class="panel"><h2>${t('helpStart')}</h2><div class="actions">${['manual','api','clients'].map(x=>`<button data-help-go="${x}" class="outline">${t(x)}</button>`).join('')}</div></section><div class="help-sections">${helpSections[lang].map(section=>`<details class="panel help-card" ${disclosure('help:'+section.id)}><summary>${escape(section.title)}</summary>${section.paragraphs.map(text=>`<p>${escape(text)}</p>`).join('')}${section.steps.length?`<ol>${section.steps.map(text=>`<li>${escape(text)}</li>`).join('')}</ol>`:''}</details>`).join('')}</div>`;
}
async function openRelayTask(kind: string) {
  syncClientTask();
  if(!state.proxy.running)throw new Error('proxy_not_running');
  workspaces.clients.form.kind=kind;workspaces.clients.form.open=true;workspaces.clients.estimate=null;
  render();document.getElementById('client-detection')?.scrollIntoView({block:'start'});
}
function manualView() {
  return referenceBar()+`<div class="flow-strip"><span class="${copiedQuestions?'done':''}">① ${t('copyAll')}</span><i></i><span class="${draft?'done':''}">② ${t('modelAnswer')}</span><i></i><span class="${report?'done':''}">③ ${t('evaluate')}</span></div>
    <section class="probe-toolbar"><details ${disclosure('manual:probes')}><summary>${t('viewQuestions')}</summary><pre class="question-preview" id="question-preview">${escape(questions)}</pre></details>${button('copy-questions','copyAll','soft')}</section>
    <section class="panel answer-panel"><div class="section-header"><h2>${t('modelAnswer')}</h2>${button('clear-answers','clear','text-button')}</div><textarea id="answers" class="answer-input" aria-label="${t('pasteStep')}" placeholder="${t('answerPlaceholder')}">${escape(draft)}</textarea>
    <div class="answer-actions"><span id="answer-coverage">${t('valid')} ${integrity?.valid ?? '—'} / ${ref()?.count || 0}</span><div class="actions">${button('check-answers','check','text-button')}${button('evaluate','evaluate','primary')}</div></div></section>
    <section class="status-panel result-panel" aria-live="polite" id="manual-status">${statusContent()}</section>`;
}
function statusContent() {
  const steps=root.querySelectorAll('.flow-strip>span');steps[0]?.classList.toggle('done',copiedQuestions);steps[1]?.classList.toggle('done',!!draft);steps[2]?.classList.toggle('done',!!report);
  let html=metricsContent(report,true);
  if(report?.status==='needs_calibration')html+=`<p class="inline-note">${t('manualReferenceUnavailable')}</p>`;
  if(integrity){
    html+=`<details class="integrity-details" ${disclosure('manual:integrity',integrity.blocked)}><summary>${t('valid')} ${integrity.valid} / ${ref()?.count || 0} · ${t('details')}</summary>${['missing','duplicates','invalid','outside'].map(k=>`${t(k)}: ${integrity![k].slice(0,30).join(', ') || '—'}${integrity![k].length>30?' …':''}`).join('<br>')}<br>${t('unnumbered')}: ${integrity.unnumbered}${integrity.ambiguous_lines?.length?` · ${t('lineNumbers')}: ${integrity.ambiguous_lines.join(', ')}`:''}${integrity.ignored?`<br>${t('ignoredProse')}: ${integrity.ignored}`:''}</details>`;
  }
  const coverage=document.getElementById('answer-coverage');if(coverage)coverage.textContent=`${t('valid')} ${integrity?.valid ?? '—'} / ${ref()?.count || 0}`;
  return html;
}
function savedConnections(id = 'saved-connection', current = '') {
  return `<button id="unlock-connections" class="text-button">${t('localLoadSaved')}</button><label>${t('saved')}<select id="${id}">${option('',t('newConnection'),current)}${connections.map(c => option(c.id,`${c.name} · ${c.protocol}`,current)).join('')}</select></label>`;
}
function input(id: string, label: string, type = 'text', val: unknown = '', extra = '') {
  return `<label>${t(label)}<input id="${id}" type="${type}" value="${escape(val)}" ${extra}></label>`;
}
function connectionEditor(data:Row) {
  return `<section class="panel"><h2>${t('connection')}</h2><div class="grid">
    <div class="full">${savedConnections('saved-connection',data.connection_id)}</div>
    ${input('connection-name','connectionName','text',data.name)}
    <label>${t('protocol')}<select id="protocol">${['openai-chat','openai-responses','anthropic-messages'].map(x=>option(x,x,data.protocol)).join('')}</select></label>
    <div class="full">${input('base-url','base','url',data.base_url || '', 'placeholder="https://api.example.com/v1"')}</div>
    ${input('api-key','key','password',data.api_key || '', 'autocomplete="off"')}${input('target-model','target','text',data.model || '')}
    </div><div class="form-gap">${button('save-connection','saveConnection')}</div><p class="inline-note">${t('connectionWarning')}</p></section>`;
}
function relayRoute(data:Row){
  return `<section class="status-panel route-notice" id="relay-route"><strong>${t('relayRoute')}</strong><p class="mono">${escape(state.proxy.address || '—')} → ${escape(data.base_url || '—')}</p><p>${t('requestedModel')}: ${escape(data.model || '—')}</p></section>`;
}
function taskControlsView() {
  const data=taskWorkspace().form,maintenance=tab==='maintenance';
  const mismatch=tab==='clients' && data.kind==='audit' && ref() && canonicalModel(data.model || '')!==canonicalModel(ref().model);
  return `<section class="panel"><h2>${t('cost')}</h2><div class="grid">
    <label class="full">${t(maintenance?'maintenanceKind':'kind')}<select id="task-kind">${(maintenance?['calibrate','generate']:['audit','checkConnection']).map(x=>option(x==='checkConnection'?'check':x,t(x),data.kind)).join('')}</select></label>
    ${input('request-limit','requestLimit','number',data.request_limit,'min="1" max="10000"')}${input('token-limit','tokenLimit','number',data.token_limit,'min="1" max="10000000"')}

    </div>${maintenance?`<div class="grid form-gap"><label>${t('referencePurpose')}<select id="reference-purpose">${['trusted-reference','baseline'].map(x=>option(x,t(x),data.purpose||'trusted-reference')).join('')}</select></label>${input('source-note','sourceNote','text',data.source_note || '')}${data.kind==='generate'?`<label>${t('contrast')}<select id="contrast-connection">${option('',t('none'),data.contrast_id||'')}${connections.map(c=>option(c.id,c.name,data.contrast_id||'')).join('')}</select></label>${input('generation-rounds','generationRounds','number',data.generation_rounds ?? 1,'min="1" max="3"')}${input('generation-quota','generationQuota','number',data.generation_quota ?? 20,'min="5" max="40"')}${input('layout-passes','layoutPasses','number',data.layout_passes ?? 0,'min="0" max="2"')}`:''}</div><p class="inline-note">${t('maintenanceNote')}</p><label class="check"><input type="checkbox" id="trusted-api">${t('trustedApi')}</label>`:''}
    ${mismatch?`<p class="warning">${t('referenceMismatchNote')}</p><label class="check"><input type="checkbox" id="reference-confirmed">${t('confirmComparisonReference')}</label>`:''}
    <div id="cost-estimate">${estimateContent()}</div>${button('estimate','estimate','outline wide')}
    <p class="inline-note">${t('budgetNote')}</p><div class="check-list form-gap"><label class="check"><input type="checkbox" id="cost-consent">${t('consent')}</label></div>
    <div class="form-gap">${button('start-task','start','primary wide')}</div></section>`;
}
function taskSection(){return `<section class="status-panel ${['local','api'].includes(tab)?'compact-status':''}">${['local','api'].includes(tab)?'':`<h2>${t('tasks')}</h2>`}<div id="tasks">${tasksContent()}</div></section>`;}
function preparationTask(){return state.tasks.find((task:Row)=>task.id===workspaces.api.form.preparation_id);}
function thinkingSummary(task?:Row){
  if(!task?.thinking_strategy)return t(task?.status==='running'?'verifying':'notVerified');
  const requested=task.requested_effort?t('effort_'+task.requested_effort):'';
  const evidence=t('thinkingEvidence_'+(task.thinking_evidence||'unknown'));
  return [requested,evidence].filter(Boolean).join(' · ');
}
function verificationContent(){
  const task=preparationTask();
  return `<div class="verification-status"><span>${t('connectivity')}</span><strong>${task?t(task.connection_result?.state==='usable'?'verified':task.status==='running'?'verifying':'verificationFailed'):t('notVerified')}</strong></div>
    <div class="verification-status"><span>Thinking</span><strong>${escape(thinkingSummary(task))}</strong></div>
    ${task && task.status!=='running' && task.status!=='complete'?`<p class="warning">${t(thinkingPause(task)?'thinking_limit':task.status)}</p>`:''}
    <button id="prepare-api" class="primary wide" ${task?.status==='running'?'disabled':''}>${t(task?'verifyAgain':'verifyConnection')}</button>`;
}
// Round the displayed ceiling upward so formatting never understates the cap.
function quoteMoney(n:unknown){
  if(typeof n!=='number'||!Number.isFinite(n))return t('priceUnknown');
  const places=n>0&&n<0.0001?8:6;
  const rounded=Number(n.toFixed(places));
  const value=rounded<n?rounded+10**(-places):rounded;
  return '$'+value.toFixed(places).replace(/(\.\d{4}\d*?)0+$/,'$1');
}
function auditCeiling(e:Row|null){
  if(e?.projected_audit_cost!=null)return quoteMoney(e.projected_audit_cost);
  return e?.projected_audit_tokens!=null?fmtNumber(e.projected_audit_tokens)+' tokens':t('priceUnknown');
}
function auditBalance(usage:Row|null){
  const p=usage?.audit_budget;
  if(!p)return '';
  const remaining=p.priced?quoteMoney(Math.max(0,p.limit_cost-p.used_cost)/1e12):fmtNumber(Math.max(0,p.limit_tokens-p.used_tokens))+' tokens';
  return '<br>'+t('auditBalance')+' · '+remaining;
}
function auditNote(e:Row|null){
  return e?.projected_audit_tokens!=null&&e.projected_audit_cost==null?t('tokenOnlyLimit'):t('sampleEstimateNote');
}
function apiCostContent(){
  const e=workspaces.api.estimate,prep=preparationTask(),money=quoteMoney;
  const u=prep?.usage;
  const spent=u?.estimated_cost ?? null;
  const ready=prep?.status==='complete' && !prep.consumed_by && e?.budget_sufficient && e.baseline_available;
  return `<div class="audit-cost"><span>${t('remainingAuditCost')}</span><strong class="${e?.projected_audit_cost==null?'cost-unknown':''}">${auditCeiling(e)}</strong>${priceNote(e)}<small>${e?auditNote(e):t('verifyFirst')}</small></div>
    <div class="audit-totals"><span>${t('preflightSpent')}</span><strong>${money(e?.preparation_cost ?? spent)}</strong><span>${t('totalEstimate')}</span><strong>${money(e?.preparation_cost!=null&&e?.projected_audit_cost!=null?e.preparation_cost+e.projected_audit_cost:null)}</strong></div>
    ${e&&!e.budget_sufficient?`<p class="warning">${t(e.pause_reason||'budget_exhausted')}</p>`:''}${e&&!e.baseline_available?`<p class="warning">${t('needs_calibration')}</p>`:''}
    <div class="audit-execution"><button id="start-task" class="primary wide" ${ready?'':'disabled'}>${t('executeAudit')}</button></div>`;
}
function apiSettingsDialog(data:Row){return `<dialog id="api-settings-dialog" class="compact-dialog" aria-labelledby="api-settings-title"><div class="compact-dialog-heading"><h2 id="api-settings-title">${t('apiCostSettings')}</h2><button id="api-settings-close" class="compact-close" aria-label="${t('close')}">×</button></div><p>${t('sampleEstimateNote')}</p><p>${t('preflightCap')}</p><p>${t('preflightOutput')}</p><div class="grid">${input('request-limit','requestLimit','number',data.request_limit,'min="1" max="10000"')}${input('token-limit','tokenLimit','number',data.token_limit,'min="1" max="10000000"')}</div>${priceNote(workspaces.api.estimate)}<p>${t('estimateOnly')}</p>${workspaces.api.estimate?`<p>${t('inputPrice')}: ${workspaces.api.estimate.summary.input_price ?? '—'}<br>${t('outputPrice')}: ${workspaces.api.estimate.summary.output_price ?? '—'}<br>${t('priceDate')}: ${fmtDate(workspaces.api.estimate.price_date)}</p>`:''}<div id="api-budget-details">${apiBudgetDetails()}</div></dialog>`;}
function apiBudgetDetails(){const e=workspaces.api.estimate;return e?`<p>${t('calls')}: ${e.minimum_requests ?? '—'} · ${t('projectedTokens')}: ${e.projected_audit_tokens==null?'—':fmtNumber(e.projected_audit_tokens)}</p><p>${t('remainingBudget')}: ${e.remaining_requests} / ${fmtNumber(e.remaining_tokens)} tokens</p>`:'';}
function apiView() {
  const data=taskWorkspace().form;
  return referenceBar()+`<div class="columns api-columns"><section class="panel connection-panel"><div class="section-header"><h2>${t('connection')}</h2>${button('save-connection','saveConnection','soft small')}</div><div class="grid">
    <div class="api-saved">${savedConnections('saved-connection',data.connection_id).replace(t('localLoadSaved'),t('apiLoadSaved'))}</div>${input('connection-name','connectionName','text',data.name || '')}
    <div class="full">${input('base-url','base','url',data.base_url || '', 'placeholder="https://api.example.com/v1"')}</div>
    ${input('api-key','key','password',data.api_key || '', 'autocomplete="off"')}${input('target-model','target','text',data.model || '')}
    <label class="full">${t('protocol')}<select id="protocol">${['openai-responses','openai-chat','anthropic-messages'].map(x=>option(x,x,data.protocol)).join('')}</select></label></div>
    <div id="connection-verification" class="connection-verification">${verificationContent()}</div></section>
    <section class="panel audit-panel"><div class="section-header"><h2>${t('auditExecution')}</h2><button id="api-settings" class="field-help-button" aria-label="${t('apiCostSettings')}" aria-haspopup="dialog">?</button></div><input type="hidden" id="task-kind" value="audit"><div class="api-basic-fields"><div><span>${t('localMethod')}</span><strong>${t('localApiMethod')}</strong></div><div><span>${t('localBilling')}</span><strong>${t('apiMeteredBilling')}</strong></div></div>
    <div id="cost-estimate" class="api-cost-estimate">${apiCostContent()}</div></section></div>`+apiSettingsDialog(data)+taskSection();
}
async function quoteApi(){
  if(tab!=='api')return;
  const prep=preparationTask();
  if(!prep || prep.status!=='complete' || prep.consumed_by)return;
  const revision=++quoteRevision,data={...captureApi(),kind:'audit'};
  try{
    const estimate=await api.call('estimate',data);
    if(revision!==quoteRevision || tab!=='api')return;
    workspaces.api.estimate=estimate;
    document.getElementById('cost-estimate')!.innerHTML=apiCostContent();document.getElementById('api-budget-details')!.innerHTML=apiBudgetDetails();bindApiStart();
  }catch{if(revision===quoteRevision){workspaces.api.estimate=null;document.getElementById('cost-estimate')!.innerHTML=apiCostContent();}}
}
function bindApiStart(){
  if(tab!=='api')return;
  on('start-task',async()=>{
    const data=captureApi(),e=taskWorkspace().estimate;
    if(!e || !e.budget_sufficient)throw new Error('consent_required');
    const task=await api.call('start',{...data,consent:true,confirmation:e.confirmation});taskWorkspace().estimate=null;showStartedTask(task,data.preparation_id);
  });
}
function maintenanceView(){
  const data=taskWorkspace().form;
  return `<div class="section-header">${button('back-library','backLibrary','text-button')}</div><section class="panel"><label>${t('maintenanceRoute')}<select id="maintenance-route">${option('direct',t('directConnection'),data.via_proxy?'relay':'direct')}${option('relay',t('currentClientConnection'),data.via_proxy?'relay':'direct')}</select></label><p class="inline-note">${t('maintenanceRouteNote')}</p></section>`+
    (data.kind==='calibrate'?referenceBar():'')+
    `<div class="columns">${data.via_proxy?relayRoute(data):connectionEditor(data)}${taskControlsView()}</div>${data.kind==='generate'?`<p class="inline-note">${t('generationNote')}</p>`:''}`+taskSection();
}
function taskSettingsContent(s: Row, full = false) {
  if(!full && !['generate','calibrate'].includes(s.kind))return '';
  const g=s.generation;
  return `${full?`<p class="mono inline-note">${escape(s.base_url)}<br>${escape(s.model)} · ${escape(s.protocol)}<br>${t('version')}: ${escape(s.reference?.slice(0,12))}<br>${t('requestLimit')}: ${s.request_limit} · ${t('tokenLimit')}: ${s.token_limit}${s.contrast?`<br>${t('contrast')}: ${escape(s.contrast.base_url)} · ${escape(s.contrast.model)} · ${escape(s.contrast.protocol)}`:''}<br>${t('inputPrice')}: ${s.input_price ?? t('unknown')}<br>${t('outputPrice')}: ${s.output_price ?? t('unknown')}</p>`:''}<p class="inline-note confirmed-settings">${t('method')}: ${escape(s.method || '—')}<br>${t('plannedStages')}: ${(s.stages || []).map((v:string)=>escape(t(v==='calibration'?'stageCalibration':v))).join(' → ')}${g?`<br>${t('generationRounds')}: ${g.rounds} · ${t('generationQuota')}: ${g.quota} · ${t('layoutPasses')}: ${g.layout_passes}`:''}${['generate','calibrate'].includes(s.kind)?`<br>${t('referencePurpose')}: ${escape(t(s.purpose))}<br>${t('sourceNote')}: ${escape(s.source_note || t('unknown'))}`:''}</p>`;
}
function estimateContent() {
  const estimate=taskWorkspace().estimate;
  if (!estimate) return '';
  const s=estimate.summary || {};
  return `<div class="budget"><div><span>${t('calls')}</span><strong>${estimate.minimum_requests ?? '—'}</strong></div><div><span>${t('ceiling')}</span><strong>${estimate.estimated_ceiling_usd === null ? t('priceUnknown') : '$' + estimate.estimated_ceiling_usd.toFixed(4)}</strong></div></div><p class="mono inline-note">${escape(s.base_url || '—')}<br>${t('requestedModel')}: ${escape(s.model || '—')} · ${escape(s.protocol || '—')} · ${t(s.kind==='check'?'connection_check':s.kind || 'audit')}<br>${s.kind==='audit'||s.kind==='calibrate'?`${t('comparisonReference')}: ${escape(s.reference_model || state.references.find((r:Row)=>r.id===s.reference)?.model || '—')} · ${escape(s.reference?.slice(0,12) || '—')}`:''}<br>${t('requestLimit')}: ${s.request_limit ?? 100} · ${t('tokenLimit')}: ${s.token_limit ?? DEFAULT_TOKEN_LIMIT}${s.contrast?`<br>${t('contrast')}: ${escape(s.contrast.base_url)}<br>${escape(s.contrast.model)} · ${escape(s.contrast.protocol)}`:''}</p>${taskSettingsContent(s)}${!estimate.baseline_available ? `<p class="warning">${t('needs_calibration')}</p>`:''}${priceNote(estimate)}<p class="muted inline-note">${t('estimateOnly')}</p>`;
}
function usageContent(usage: Row | null, key = '') {
  if (!usage) return '';
  const stages=Object.entries(usage.stages || {}) as [string,Row][];
  return `<p class="muted inline-note">${t('totalCalls')}: ${fmtNumber(usage.requests)} · ${t('reported')}: ${fmtNumber(usage.reported_tokens)} · ${t('reserved')}: ${fmtNumber(usage.reserved_tokens)}${usage.unknown_usage ? ' · '+t('usageUnknown') : ''}<br>${t('cost')}: ${usage.price_source!=='openrouter'||usage.estimated_cost == null ? t('priceUnknown') : 'USD '+usage.estimated_cost.toFixed(5)}${auditBalance(usage)}<br>${t('openrouterEstimate')}${usage.price_model?` · ${escape(usage.price_model)}${usage.price_basis==='reference-model'?` (${t('referencePriceFallback')})`:''}`:''}<br>${t('estimateOnly')}</p>`+
    (stages.length ? `<details class="usage-stages" ${disclosure(key || 'usage')}><summary>${t('stageUsage')}</summary><table><thead><tr><th>${t('stage')}</th><th>${t('totalCalls')}</th><th>${t('reported')}</th></tr></thead><tbody>${stages.map(([name,s])=>`<tr><td>${escape(t(name==='calibration'?'stageCalibration':name))}</td><td>${s.requests}</td><td>${s.reported_tokens}</td></tr>`).join('')}</tbody></table></details>`:'');
}
function connectionOutcome(item:Row){
  const result=item.connection_result;
  if(result?.state==='usable')return t('connectionUsable');
  if(result?.state==='failed')return `${t(result.previously_usable?'connectionLaterFailed':'connectionNotUsable')} · ${t(result.reason)}`;
  if(result?.state==='unverified')return t('connectionUnverified');
  if(result?.state==='not_checked')return t('connectionNotChecked');
  // Historical checks already required a valid reply. Never turn mere completion into a match.
  const r=item.report?state.reports.find((r:Row)=>r.id===item.report):item;
  if(['connection_failed','authentication_failed','protocol_incompatible','endpoint_not_found','endpoint_method_not_allowed','upstream_error','rate_limited'].includes(item.status))return `${t(r?.valid>0?'connectionLaterFailed':'connectionNotUsable')} · ${t(item.status)}`;
  if(item.kind==='check' && item.status==='complete' || r?.valid>0 && ['api','proxy'].includes(r.entry))return t('connectionUsable');
  return t('connectionNotRecorded');
}
function connectionOutcomeContent(item:Row){
  return `<p class="connection-outcome"><strong>${t('connectionAvailability')}: ${escape(connectionOutcome(item))}</strong> ${helpButton('connection-result',item.id)}</p>`;
}
function tasksContent() {
  if(tab==='local'||tab==='api')return compactLocalTasks();
  const tasks=state.tasks.filter((task:Row)=>{const origin=task.origin || task.confirmed_settings?.task_origin || (['generate','calibrate'].includes(task.kind)?'maintenance':task.connection?.via_proxy?'clients':'api');return origin===tab;});
  if (!tasks.length) return `<div class="empty">${t('noTasks')}</div>`;
  return tasks.slice(0,8).map((task: Row) => `<div class="task"><div class="task-top"><div>${t(task.preflight?'preflightLabel':task.kind==='check'?'connection_check':task.kind)} · ${t(task.status)}<small class="muted"> · ${fmtDate(task.created)}</small></div>${task.status === 'running' ? `<button data-cancel="${task.id}" class="small">${t('stop')}</button>` : ''}</div>${connectionOutcomeContent(task)}
    <progress max="${task.total || 1}" value="${task.done}"></progress><span class="muted">${task.done} / ${task.total || '—'} · ${escape(t(task.phase || task.kind))}</span>${usageContent(task.usage,'task:'+task.id+':usage')}${task.confirmed_settings?`<details class="task-settings" ${disclosure('task:'+task.id+':settings')}><summary>${t('taskSettings')}</summary>${taskSettingsContent(task.confirmed_settings,true)}</details>`:''}${task.connection?`<p class="inline-note">${t('requestedModel')}: ${escape(task.connection.declared_model)}${task.reference && task.kind!=='check'?`<br>${t('comparisonReference')}: ${escape(state.references.find((r:Row)=>r.id===task.reference)?.model || '—')} · ${escape(task.reference.slice(0,12))}`:''}</p>`:''}${task.report ? `${state.reports.find((r:Row)=>r.id===task.report)?.metrics?`<p class="result ${metricTone(state.reports.find((r:Row)=>r.id===task.report)?.metrics)}">${t('currentError')}: ${metricSummary(state.reports.find((r:Row)=>r.id===task.report))}</p>`:''}<button class="small" data-report-view="${task.report}">${t('details')}</button>`:''}</div>`).join('');
}
function localTaskMethod(task:Row){
  const s=task.confirmed_settings || {};
  return task.execution_profile==='codex-account-low-v1'||s.transport==='codex-account'?t('localNativeMethod'):task.connection?.via_proxy?t('localRelayMethod'):s.protocol||task.connection?.protocol?t('localApiMethod'):t('localUnknownMethod');
}
function thinkingPause(task:Row){
  return task.status==='thinking_limit'||(task.status==='response_truncated'&&task.thinking_evidence==='detected');
}
function localTaskTitle(task:Row){return escape(task.connection?.declared_model || task.confirmed_settings?.model || t(task.preflight?'preflightLabel':task.kind));}
function compactLocalTasks(){
  const all:Row[]=state.tasks.filter((x:Row)=>(x.origin || x.confirmed_settings?.task_origin || (x.connection?.via_proxy?'clients':'api'))===tab);
  const ids=new Set(all.map(x=>x.id));
  const tasks=all.filter(x=>(!x.resumed_by || !ids.has(x.resumed_by)) && (!x.preflight || !x.consumed_by || !ids.has(x.consumed_by)));
  if(!tasks.length)return `<div class="empty">${t('noTasks')}</div>`;
  const running=tasks.filter(x=>x.status==='running'),current=running.length?running:[tasks[0]],past=tasks.filter(x=>!current.includes(x));
  const actions=(x:Row)=>`${x.resumable?`<button class="small primary" data-task-resume="${escape(x.id)}">${t('resumeDetection')}</button>`:''}<button class="small" data-task-detail="${escape(x.id)}">${t('details')}</button>${x.status==='running'?`<button class="small" data-cancel="${escape(x.id)}">${t('stop')}</button>`:x.report?`<button class="small" data-report-view="${escape(x.report)}">${t('localViewResult')}</button>`:''}`;
  return `<div class="section-header"><h2>${t(running.length?'localActiveTasks':'localLatestTask')}</h2><button class="small" data-task-refresh="true">↻ ${t('refreshTask')}</button></div>${current.map(x=>`<article class="compact-task"><div class="compact-task-title"><b title="${localTaskTitle(x)}">${localTaskTitle(x)}</b><span>${localTaskMethod(x)}</span><time>${fmtDate(x.created)}</time></div><div class="compact-task-progress"><div><span class="${x.status==='complete'?'local-ready':''}" title="${escape(t(x.status))}">${escape(t(thinkingPause(x)?'thinking_limit':x.status==='running' && x.phase==='retry_wait'?'retry_wait':x.status))}</span><span>${x.done || 0} / ${x.total || '—'} ${t('localBatchUnit')}</span></div><progress aria-label="${t('tasks')}" value="${x.done || 0}" max="${x.total || 1}"></progress></div><div class="compact-task-usage" title="${escape(t(x.usage?.unknown_usage?'usageUnknown':'reported'))}"><span>${x.usage?fmtNumber(x.usage.requests):'—'} ${t('localRequestUnit')}</span><span>·</span><span>${x.usage?fmtNumber(x.usage.reported_tokens):'—'} tokens${x.usage?.unknown_usage?' *':''}</span></div><div class="compact-task-actions">${actions(x)}</div></article>`).join('')}${past.length?`<details class="compact-task-history" ${disclosure(tab+':task-history')}><summary>${t('localPastTasks')} · ${past.length}</summary><div class="compact-history-scroll">${past.map(x=>`<div class="compact-history-row"><b title="${localTaskTitle(x)}">${localTaskTitle(x)}</b><span>${localTaskMethod(x)}</span><time>${fmtDate(x.created)}</time><span title="${escape(t(x.status))}">${escape(t(x.status))}</span><button class="small" data-task-detail="${escape(x.id)}">${t('details')}</button></div>`).join('')}</div></details>`:''}`;
}
async function resumeDetection(id:string){
  const task=state.tasks.find((x:Row)=>x.id===id);if(!task?.resumable)return;
  // Current credentials are supplied through the existing connection path only.
  // The engine rejects changes to the original endpoint, model or reference.
  const settings=task.confirmed_settings || {};
  const form=settings.local_id?(localForms[settings.local_id] || {request_limit:100,token_limit:settings.transport==='codex-account'?CODEX_ACCOUNT_TOKEN_LIMIT:DEFAULT_TOKEN_LIMIT}):captureApi();
  const data:Row=settings.local_id?{...settings}: {...form,...settings};
  // A continuation may never acquire a larger limit from the current form.
  Object.assign(data,{kind:'audit',preflight:false,preparation_id:'',resume_from:id,consent:true,task_origin:task.origin,reference:task.reference});
  const estimate=await api.call('estimate',data);
  if(!estimate.budget_sufficient)throw new Error(estimate.pause_reason || 'budget_exhausted');
  const next=await api.call('start',{...data,confirmation:estimate.confirmation});
  if(settings.local_id){
    localSelected=settings.local_id;
    Object.assign(localForm(),{task_id:next.id,reference:task.reference,estimate:null});
  }
  (document.getElementById('task-info-dialog') as HTMLDialogElement)?.close();
  await refresh();render();
}
function openTaskDetails(id:string){
  const task=state.tasks.find((x:Row)=>x.id===id);if(!task)return;
  const dialog=document.getElementById('task-info-dialog') as HTMLDialogElement;
  const linked=state.tasks.filter((x:Row)=>x.consumed_by===task.id);
  dialog.dataset.liveTask=task.status==='running'?id:'';
  replaceContent(document.getElementById('task-info-body')!,()=>`<div class="local-state-line"><span>${t('localMethod')}</span><b>${localTaskMethod(task)}</b></div><p>${localTaskTitle(task)}<br>${fmtDate(task.created)} · ${escape(t(task.status))}</p>${thinkingPause(task)?`<p class="warning">${t('thinkingLimitNote')}</p>`:''}${connectionOutcomeContent(task)}<p>${task.done || 0} / ${task.total || '—'} · ${escape(t(task.phase || task.kind))}</p>${usageContent(task.usage,'local:task-detail:usage')}${timingContent(task)}${!task.preflight && task.confirmed_settings?.batch_size===100?`<p class="inline-note">${t('batch100Note')}</p>`:''}${task.confirmed_settings?.batch_size===10 && task.confirmed_settings?.concurrency?`<p class="inline-note">${t('domainBatchNote')} · ${task.confirmed_settings.concurrency} ${t('concurrentBatches')}</p>`:''}${task.thinking_strategy?`<p class="inline-note">Thinking · ${escape(thinkingSummary(task))}</p>`:''}${task.resume_from?`<p class="inline-note">${t('resumedUsageNote')}</p>`:''}${task.resumable?`<button class="primary" data-task-resume="${escape(task.id)}">${t('resumeDetection')}</button>`:''}${linked.length?`<p>${t('localCombinedNote')}</p><details ${disclosure('task:'+id+':stages')}><summary>${t('localStageRecords')}</summary>${linked.map((x:Row)=>`<p>${fmtDate(x.created)} · ${t(x.status)}</p>${usageContent(x.usage,'local:linked:'+x.id)}`).join('')}</details>`:''}<details ${disclosure('task:'+id+':settings')}><summary>${t('taskSettings')}</summary>${taskSettingsContent(task.confirmed_settings || {},true)}</details>${task.report?`<div class="local-actions"><button data-report-view="${task.report}" class="primary">${t('localViewResult')}</button></div>`:''}`);
  if(!dialog.open)dialog.showModal();
}
function clientSource(): Row {
  const client=state.clients.pending_client || takeoverClient;
  return state.clients.recovery_pending ? state.clients.original_connection || {} : state.clients.clients.find((c:Row)=>c.client===client) || {};
}
function clientStatusContent() {
  const p=state.proxy,c=state.clients;
  return `<p>${t('relayListener')}: <strong>${t(p.running?'started':'notStarted')}</strong></p><p>${t('clientConfiguration')}: <strong>${t(c.recovery_pending?(c.configuration_intact?'takenOver':'configurationChanged'):'noTakeover')}</strong></p><p>${t('upstreamStatus')}: <strong>${p.upstream_request?`${escape(typeof p.upstream_request.status==='number'?'HTTP '+p.upstream_request.status:t(p.upstream_request.status))} · ${t(p.upstream_request.state)}`:t('upstreamNotChecked')}</strong></p><p>${t('clientTraffic')}: <strong>${t(p.client_confirmed?'clientTrafficSeen':c.recovery_pending?'clientTrafficPending':'clientTrafficNotConnected')}</strong></p>${p.client_request?`<p>${t('lastClientModel')}: ${escape(p.client_request.model)}<br>${t('lastClientResult')}: ${escape(typeof p.client_request.status==='number'?p.client_request.status:t(p.client_request.status))} · ${t(p.client_request_success?'requestSucceeded':'requestNotSucceeded')}</p>`:''}${p.client_model_changed?`<p class="warning">${t('client_model_changed')}</p>`:''}<p class="inline-note">${t('clientStatusNote')}</p>`;
}
function updateClientStatus() {
  const box=document.getElementById('client-connection-state');if(box)box.innerHTML=clientStatusContent();
  const ready=state.clients.recovery_pending && state.clients.configuration_intact && !state.proxy.client_model_changed;
  for(const id of ['proxy-audit']){const el=document.getElementById(id) as HTMLButtonElement|null;if(el)el.disabled=!ready;}
  const audit=document.getElementById('proxy-audit');if(audit)audit.textContent=t(state.proxy.client_confirmed?'auditRelay':'auditPreparedUpstream');
}
// Local detection keeps only public connection metadata in the renderer.
let localSelected = '', localFilter = 'all';
const localForms: Record<string, Row> = {};
let localQuoteRunning = false, localSignature = '';
const localRows = ():Row[] => state.local_connections || [];
const localRow = ():Row|undefined => localRows().find(c=>c.id===localSelected);
function localForm():Row {
  const c=localRow();if(!c)return {};
  if(!localForms[c.id]){
    let reference='',savedModel:string|null=null;
    try{
      reference=localStorage.getItem('local-reference:'+c.id)||'';
      savedModel=localStorage.getItem('local-reference-model:'+c.id);
    }catch{}
    if((savedModel!==null && savedModel!==c.model) || !state.references.some((r:Row)=>r.id===reference))
      reference=suggestedReference(c.model || '')?.id || '';
    localForms[c.id]={reference,request_limit:100,token_limit:c.transport==='codex-account'?CODEX_ACCOUNT_TOKEN_LIMIT:DEFAULT_TOKEN_LIMIT,input_price:null,output_price:null,configuration_id:c.configuration_id,model:c.model,transport:c.transport};
  }
  const f=localForms[c.id];
  if(f.configuration_id!==c.configuration_id || f.model!==c.model || f.transport!==c.transport){
    if(f.model!==c.model)f.reference=suggestedReference(c.model || '')?.id || '';
    if(f.transport!==c.transport)f.token_limit=c.transport==='codex-account'?CODEX_ACCOUNT_TOKEN_LIMIT:DEFAULT_TOKEN_LIMIT;
    Object.assign(f,{configuration_id:c.configuration_id,model:c.model,transport:c.transport,preparation_id:'',task_id:'',estimate:null,error:'',editing:false});
  }
  return f;
}
function localPayload(preflight=false):Row {const c=localRow()!,f=localForm();return {local_id:c.id,configuration_id:c.configuration_id,reference:f.reference,request_limit:f.request_limit,token_limit:f.token_limit,input_price:localIsPlan(c)?null:f.input_price,output_price:localIsPlan(c)?null:f.output_price,preparation_id:f.preparation_id||'',task_origin:'local',kind:preflight?'check':'audit',preflight,reference_confirmed:true};}
function localTask():Row|undefined {const f=localForm();return state.tasks.find((x:Row)=>x.id===(f.task_id||f.preparation_id));}
function localProvider(c:Row):string {if(c.transport==='codex-account')return 'OpenAI · '+t('localAccount');try{const host=new URL(c.base_url).hostname;return host==='ark.cn-beijing.volces.com'?t('localArk'):host;}catch{return c.auth_kind==='account'?t('localAccount'):t('unknown');}}
const localClientName=(c:Row)=>({codex:'Codex',claude:'Claude Code',kimi:'Kimi CLI'} as Record<string,string>)[c.client] || c.client;
function localSource(c:Row){
  if(c.scope==='manual')return t('localManualSource');
  const file=String(c.path || '').replaceAll('\\','/').split('/').slice(-2).join('/');
  return file?escape(file):t(c.scope==='user'?'localDefaultSource':'localSelectedConfig');
}
function localConfigLabel(c:Row){return t(c.scope==='manual'?'localManualSource':c.scope==='user'&&c.ready?'localCurrentConfig':'localPendingConfig');}
function localCard(c:Row){return `<button data-local-select="${escape(c.id)}" class="local-row ${c.id===localSelected?'selected':''}" aria-pressed="${c.id===localSelected}"><div class="local-card-title"><strong>${escape(localClientName(c))} · ${escape(c.scope==='manual'?c.name:localProvider(c))}</strong><span class="local-config-badge">${localConfigLabel(c)}</span></div><small class="local-source" title="${escape(c.path)}">${t('localSourceLabel')}: ${localSource(c)}</small><div class="local-card-model"><span>${escape(c.model || t('unknown'))}</span><span class="local-status ${c.ready?'ready':''}">${t(c.ready?'localReady':'localAttention')}</span></div><small class="local-card-endpoint">${escape(c.base_url || t(c.reason))}</small></button>`;}
function localView(){
  if(!localRow())localSelected=(localRows().find(c=>c.ready)||localRows()[0])?.id||'';
  const current=localRows().filter(c=>c.scope==='user'),other=localRows().filter(c=>c.scope!=='user');
  return `<div class="local-grid"><section class="local-inventory"><div class="section-header"><h2>${t('localDiscovered')}</h2><div class="local-inventory-actions"><span class="muted">${current.length}</span><button id="local-refresh" class="local-icon-button" aria-label="${t('localRefresh')}" title="${t('localRefresh')}">↻</button><button id="local-add" class="local-icon-button" aria-label="${t('localAdd')}" title="${t('localAdd')}">＋</button></div></div><div class="local-connection-list">${current.length?current.map(localCard).join(''):`<div class="empty">${t('localNoConnections')}</div>`}${other.length?`<details class="local-other" ${disclosure('local:other')}><summary>${t('localOtherConfigs')} · ${other.length}</summary>${other.map(localCard).join('')}</details>`:''}</div><div class="local-add-footer"><span>${t('localNotFound')}</span><button id="local-add-link" class="text-button">${t('localClickAdd')}</button></div></section><section class="local-detail panel" id="local-detail" aria-live="polite">${localDetail()}</section></div>${showClientAccess?`<div class="local-client-link"><span>${t('localObservePrompt')}</span><button id="local-go-client" class="text-button">${t('clients')} →</button></div>`:''}${taskSection()}${localAddDialog()}`;
}
function localAddDialog(){return `<dialog id="local-add-dialog" class="compact-dialog" aria-labelledby="local-add-title"><div class="compact-dialog-heading"><h2 id="local-add-title">${t('localAdd')}</h2><button id="local-add-close" class="compact-close" aria-label="${t('close')}">×</button></div><form id="local-add-form"><div class="grid"><label>${t('connectionName')}<input id="local-add-name" required maxlength="80"></label><label>${t('clientChoose')}<select id="local-add-client"><option value="codex">Codex</option><option value="claude">Claude Code</option><option value="kimi">Kimi CLI</option></select></label><label class="full">${t('base')}<input id="local-add-url" type="url" required placeholder="https://api.example.com/v1"></label><label>${t('target')}<input id="local-add-model" required></label><label>API Key<input id="local-add-key" type="password" autocomplete="off" required></label><label class="full">${t('protocol')}<select id="local-add-protocol">${['openai-responses','openai-chat','anthropic-messages'].map(x=>option(x,x,'openai-responses')).join('')}</select></label></div><p>${t('localManualMemory')}</p><div class="compact-dialog-actions"><button type="button" id="local-directory">${t('localChooseDirectory')}</button><button type="submit" class="primary">${t('localAdd')}</button></div></form></dialog>`;}
function localIsPlan(c:Row):boolean {
  if(c.transport==='codex-account')return true;
  try{const u=new URL(c.base_url);return u.hostname==='ark.cn-beijing.volces.com' && /^\/api\/plan(?:\/|$)/.test(u.pathname);}catch{return false;}
}
function localMethodName(c:Row){return t(c.transport==='codex-account'?'localNativeMethod':c.via_proxy?'localRelayMethod':'localApiMethod');}
function localInfoDialog(){return `<dialog id="local-info-dialog" class="compact-dialog" aria-labelledby="local-info-title"><div class="compact-dialog-heading"><h2 id="local-info-title">${t('localHelpTitle')}</h2><button id="local-info-close" class="compact-close" aria-label="${t('close')}">×</button></div><div id="local-info-body"></div><div class="compact-dialog-actions">${button('local-info-done','localSettingsDone','primary')}</div></dialog>`;}
function openLocalInfo(){
  const c=localRow();if(!c)return;const f=localForm(),native=c.transport==='codex-account',task=localTask(),e=f.estimate,locked=task?.status==='running';
  const body=document.getElementById('local-info-body')!;
  body.innerHTML=`<h3>${t('localSetupReference')}</h3><p>${escape(state.references.find((r:Row)=>r.id===f.reference)?.model || t('chooseReference'))}<br>${t('localRefVersion')}: ${escape(f.reference || '—')}</p><p>${t('localReferenceHint')}</p><h3>${t('localFlowTitle')}</h3><p>${t('localFlowNote')}</p><p>${t(native?'codexAccountFlow':'localIsolated')}</p><h3>${t(native?'codexReasoningLabel':'thinking')}</h3><p>${native?t('codexReasoning'):escape(thinkingSummary(task))}</p>${native?'':'<p>'+t('effortPolicy')+'</p>'}<p>${t(native?'codexProfileNote':'continuousResultNote')}</p><h3>${t('localBilling')}</h3><p>${t('estimateOnly')}</p>${priceNote(e)}${e?`<p>${t('priceDate')}: ${fmtDate(e.price_date)}<br>${t('calls')}: ${e.minimum_requests ?? '—'}<br>${t('projectedTokens')}: ${e.projected_audit_tokens==null?'—':fmtNumber(e.projected_audit_tokens)}</p>`:''}${task?connectionOutcomeContent(task)+usageContent(task.usage,'local:info:usage'):''}<details class="local-budget" open><summary>${t('localBudget')}</summary><fieldset ${locked?'disabled':''}><div class="grid">${input('local-request-limit','requestLimit','number',f.request_limit,'min="1" max="10000"')}${input('local-token-limit','tokenLimit','number',f.token_limit,'min="1" max="10000000"')}</div></fieldset><p>${t('localBudgetNote')}</p><p>${t('sampleEstimateNote')}</p>${native?'':`<p>${t('preflightOutput')}</p>`}</details><details><summary>${t('localConfigSource')}</summary><p class="mono">${escape(c.path)}</p><p>${t('localConfigNote')}</p>${c.model_source==='single_available_model'?`<p>${t('localSingleModelNote')}</p>`:''}<p>${t('localMemoryOnly')}</p></details>`;
  for(const [id,key] of [['local-request-limit','request_limit'],['local-token-limit','token_limit'],['local-input-price','input_price'],['local-output-price','output_price']])document.getElementById(id)?.addEventListener('input',()=>{f[key]=value(id)===''?null:Number(value(id));f.estimate=null;f.error='';});
  (document.getElementById('local-info-dialog') as HTMLDialogElement).showModal();
}
function localConfigurationFallback(reason:string){
  return `<p class="warning">${t('localConfigurationFallback')}</p><details class="local-config-reason"><summary>${t('details')}</summary><p>${escape(t(reason))}</p></details><div class="local-actions"><button id="local-use-conversation" class="primary">${t('localUseConversation')}</button></div>`;
}
function localDetail(){
  const c=localRow();if(!c)return `<h2>${t('localDiscovered')}</h2><p class="empty">${t('localNoConnections')}</p>`;
  const native=c.transport==='codex-account',plan=localIsPlan(c),f=localForm(),task=localTask(),prep=state.tasks.find((x:Row)=>x.id===f.preparation_id),e=f.estimate;
  const running=task?.status==='running',prepared=prep?.status==='complete' && !prep.consumed_by && e;
  let html=`<div class="section-header compact-local-heading"><h2>${t('localDetectTitle')}</h2><div><small>${escape(localClientName(c))} · ${escape(localProvider(c))}</small><button id="local-info" class="field-help-button" aria-label="${t('localHelpOpen')}" aria-haspopup="dialog">?</button></div></div>`;
  html+=`<div class="local-selected-source"><span title="${escape(c.path)}">${t('localSourceLabel')}: ${localSource(c)}</span><span class="local-config-badge">${localConfigLabel(c)}</span></div>`;
  if(!c.ready)return html+localConfigurationFallback(c.reason);
  const result=task?.report && state.reports.find((r:Row)=>r.id===task.report);
  if(result&&task.status==='complete')return html+metricsContent(result)+`<div class="local-actions"><button data-report-view="${task.report}" class="primary">${t('localViewResult')}</button>${button('local-reset','localTestAgain','text-button')}</div>`;
  html+=`<div class="local-basic-fields"><div><span>${t('localMethod')}</span><strong>${localMethodName(c)}</strong></div><div><span>${t('localBilling')}</span><strong>${t(native?'localAccountBilling':plan?'localArkBilling':'localApiBilling')}</strong></div></div><label class="local-reference-label">${t('localSetupReference')}<select id="local-reference" ${running?'disabled':''}>${option('',t('chooseReference'),f.reference)}${latestReferences().map((r:Row)=>option(r.id,r.model,f.reference)).join('')}</select></label><p class="local-request-model">${t('requestedModel')}: ${escape(c.model)}${!native && task?.requested_effort?' · '+escape(t('effort_'+task.requested_effort)):''}</p><div class="local-cost-line"><span>${t('localExpense')}</span><strong>${prepared?auditCeiling(e):t('localEstimatePending')}</strong></div>${prepared&&e.projected_audit_cost==null?`<small>${auditNote(e)}</small>`:''}${prepared?`<div class="local-cost-line"><span>${t('preflightSpent')}</span><strong>${quoteMoney(e.preparation_cost)}</strong></div>`:''}${priceNote(e)}`;
  if(running)return html+`<div class="local-actions"><button class="primary" disabled>${t(task.preflight?'preflightLabel':'localRunPending')}</button></div>`;
  html+=`${task && !['complete','running'].includes(task.status)?`<p class="warning">${t(thinkingPause(task)?'thinking_limit':task.status)}</p>`:''}${f.error?(['client_configuration_changed','local_connection_missing','invalid_configuration','local_credentials_missing'].includes(f.error)?localConfigurationFallback(f.error):`<p class="warning">${t(f.error)}</p>`):''}`;
  if(prepared)return html+`${!e.budget_sufficient?`<p class="warning">${t(e.pause_reason||'budget_exhausted')}</p>`:''}${!e.baseline_available?`<p class="warning">${t('needs_calibration')}</p>`:''}<div class="local-actions"><button id="local-start-audit" class="primary" ${e.budget_sufficient&&e.baseline_available?'':'disabled'}>${t('executeAudit')}</button>${button('local-reset','localBackSetup','text-button')}</div>`;
  return html+`<div class="local-actions"><button id="local-preflight" class="primary" ${!f.reference?'disabled':''}>${t('localStart')}</button></div>`;
}
async function quoteLocal(){
  if(tab!=='local'||localQuoteRunning||!localRow()?.ready)return;
  const id=localSelected,f=localForm(),prep=state.tasks.find((x:Row)=>x.id===f.preparation_id);
  if(prep?.status!=='complete'||prep.consumed_by||f.estimate||f.error||f.editing)return;
  localQuoteRunning=true;const snapshot=JSON.stringify(localPayload());
  try{const e=await api.call('estimate',localPayload());if(tab==='local'&&id===localSelected&&localRow()?.ready&&snapshot===JSON.stringify(localPayload()))f.estimate=e;}
  catch(error){if(tab==='local'&&id===localSelected&&localRow()?.ready&&snapshot===JSON.stringify(localPayload()))f.error=(error instanceof Error?error.message:'').match(/([a-z]+(?:_[a-z]+)+)\s*$/)?.[1]||'operation_failed';}
  finally{localQuoteRunning=false;if(tab==='local')updateLocalDetail(true);}
}
function updateLocalDetail(force=false){if(tab!=='local')return;const signature=JSON.stringify([localSelected,localRow()?.configuration_id,localTask(),localForm().estimate,localForm().error]);if(force||signature!==localSignature){const target=document.getElementById('local-detail');if(target){replaceContent(target,localDetail);bindLocal();localSignature=signature;}}}
function bindLocal(){
  if(tab!=='local')return;
  const addDialog=document.getElementById('local-add-dialog') as HTMLDialogElement;
  for(const id of ['local-add','local-add-link']){const b=document.getElementById(id);if(b)b.onclick=()=>addDialog.showModal();}
  const close=document.getElementById('local-add-close');if(close)close.onclick=()=>addDialog.close();
  const form=document.getElementById('local-add-form');
  if(form)form.onsubmit=event=>{event.preventDefault();void action(async()=>{const row=await api.call('local_add_manual',{name:value('local-add-name'),client:value('local-add-client'),base_url:value('local-add-url'),model:value('local-add-model'),api_key:value('local-add-key'),protocol:value('local-add-protocol')});localSelected=row.id;disclosureStates.set('local:other',true);await refresh();render();});};
  const help=document.getElementById('local-info');if(help)help.onclick=openLocalInfo;
  root.querySelectorAll<HTMLButtonElement>('[data-local-filter]').forEach(b=>b.onclick=()=>{localFilter=b.dataset.localFilter!;render();});
  root.querySelectorAll<HTMLButtonElement>('[data-local-select]').forEach(b=>b.onclick=()=>{localSelected=b.dataset.localSelect!;render();document.getElementById('local-detail')?.scrollIntoView({block:'nearest'});});
  const reference=document.getElementById('local-reference');if(reference)reference.onchange=()=>{const f=localForm();f.reference=value('local-reference');f.preparation_id='';f.task_id='';f.estimate=null;f.error='';localStorage.setItem('local-reference:'+localSelected,f.reference);localStorage.setItem('local-reference-model:'+localSelected,f.model || '');render();};
  on('local-refresh',async()=>{await refresh();render();});
  on('local-directory',async()=>{await api.chooseLocalDirectory();await refresh();render();});
  on('local-go-client',async()=>{if(localRow()?.scope==='user'&&!state.clients.recovery_pending&&!state.proxy.running){takeoverClient=localRow()!.client;clientForm=null;clientConnection='';}await navigate('clients');});
  on('local-preflight',async()=>{const f=localForm();if(!f.reference)throw new Error('reference_required');const data=localPayload(true);const prep=state.tasks.find((x:Row)=>x.id===f.preparation_id);if(prep?.consumed_by)data.preparation_id='';const e=await api.call('estimate',data);const task=await api.call('start',{...data,consent:true,confirmation:e.confirmation});f.preparation_id=task.id;f.task_id='';f.estimate=null;f.error='';f.editing=false;showStartedTask(task,data.preparation_id);});
  on('local-start-audit',async()=>{const f=localForm(),e=f.estimate;if(!e)throw new Error('consent_required');const task=await api.call('start',{...localPayload(),consent:true,confirmation:e.confirmation});f.task_id=task.id;f.estimate=null;showStartedTask(task,f.preparation_id);});
  on('local-reset',async()=>{const f=localForm();Object.assign(f,{task_id:'',estimate:null,error:'',editing:true});const prep=state.tasks.find((x:Row)=>x.id===f.preparation_id);if(prep?.consumed_by)f.preparation_id='';render();});
}

function clientsView() {
  const proxy=state.proxy,client=state.clients.pending_client || takeoverClient,current=clientSource();
  if(!clientForm || clientForm.client!==client)clientForm={client,configuration_id:current.configuration_id,base_url:current.local_original?'':current.base_url || '',model:current.model || '',api_key:''};
  const selectedConnection=proxy.running?proxy.connection_id:clientConnection;
  const chosen=connections.find(c=>c.id===selectedConnection),upstream=chosen || clientForm;
  const pending=state.clients.recovery_pending,locked=pending || proxy.running;
  const account=localRows().find(c=>c.client===client&&c.scope==='user'&&c.auth_kind==='account');
  return `${pending&&!proxy.running?`<div class="warning">${t('pending')}</div>`:''}${account&&!pending?`<p class="warning">${t(account.ready?'codexClientRouteNote':account.reason)}</p>`:''}
  <section class="panel client-selection"><label>${t('clientChoose')}<select id="takeover-client" ${locked?'disabled':''}>${['codex','claude'].map(x=>option(x,x==='codex'?'Codex':'Claude Code',client)).join('')}</select></label><div><strong>${escape(current.model || t('unknown'))}</strong><small>${t(current.credential_available?'credentialFound':'credentialMissing')}</small></div>${button('refresh-clients','localRefresh','outline')}</section>
  <section class="panel"><div class="section-header"><h2>${t('path')}</h2><span class="local-status ${pending?'ready':''}">${t(pending?'takenOver':'noTakeover')}</span></div><div class="client-route-visual"><div><b>${client==='codex'?'Codex':'Claude Code'}</b><small>${escape(upstream.model || t('unknown'))}</small></div><i></i><div><b>ModelMonitor</b><small>${escape(proxy.address || t('notStarted'))}</small></div><i></i><div><b>${t('upstream')}</b><small>${escape(upstream.base_url || t('unknown'))}</small></div></div><div class="client-route-actions"><div><small>${t('originalConnection')}</small><p class="mono">${escape(current.base_url || t('unknown'))}</p></div><div class="actions">${button('takeover','startClientAccess','primary')}${button('restore','restore','outline')}${button('proxy-stop','proxyStop','text-button')}</div></div>
  <details class="client-overrides" ${disclosure('client:overrides',!!current.local_original)}><summary>${t('localChangeUpstream')}</summary><label>${t('saved')}<select id="proxy-connection" ${locked?'disabled':''}>${option('',t('reuseCurrent'),selectedConnection)}${connections.map(c=>option(c.id,`${c.name} · ${c.model}`,selectedConnection)).join('')}</select></label>${!chosen?`<div class="grid form-gap"><div class="full">${input('client-base-url','base','url',clientForm.base_url,locked?'disabled':'')}</div>${input('client-model','target','text',clientForm.model,locked?'disabled':'')}${input('client-key','key','password',clientForm.api_key,`${locked?'disabled':''} autocomplete="off" placeholder="${t(current.credential_available&&!current.local_original?'reuseStoredKey':'enterUpstreamKey')}"`)}</div>`:''}<p class="inline-note">${t('supplementNote')}</p></details>
  ${conflict?`<div class="warning">${t('conflicts')}</div>${button('preserve-restore','preserveRestore')}`:''}${lastRestore?.restored?`<p class="local-ready">${t('restoreSuccess')} · ${t('availability')}: ${t(lastRestore.availability?.state || 'not_checked')}</p>`:''}</section>
  <div class="columns client-bottom"><section class="panel"><h2>${t('clientAccessStatus')}</h2><div id="client-connection-state">${clientStatusContent()}</div><p id="proxy-count">${t('totalCalls')}: ${proxy.requests || 0}</p>${proxy.running?`<div class="actions form-gap">${button('proxy-audit',proxy.client_confirmed?'auditRelay':'auditPreparedUpstream','primary')}${button('proxy-check','checkProxy','outline')}</div>`:''}</section><section class="panel"><h2>${t('requestObservations')}</h2><div class="table-wrap"><table><thead><tr><th>${t('kind')}</th><th>${t('declaredModel')}</th><th>${t('status')}</th></tr></thead><tbody id="request-observation-rows">${observationRows()}</tbody></table></div></section></div>
  ${(proxy.running && taskWorkspace().form.open)?`<div id="client-detection"><h2>${t('clientDetection')}</h2>${referenceBar()}${relayRoute(taskWorkspace().form)}${taskControlsView()}</div>`:''}${taskSection()}`;
}

async function prepareClientRelay() {
  if(state.proxy.running)return;
  const current=clientSource();
  const prepared=await api.prepareClientConnection({client:takeoverClient,configuration_id:clientForm?.configuration_id || current.configuration_id,connection_id:clientConnection,...(clientForm || {})});
  preparedConfiguration=prepared.configuration_id;clientConnection=prepared.connection.id;
  await api.call('proxy_start',{connection_id:clientConnection});await refresh();
}

function observationRows(){return (state.proxy.observations || []).map((o:Row)=>`<tr><td>${t(o.kind)}</td><td>${escape(o.model)}</td><td>${escape(typeof o.status==='number'?o.status:t(o.status))}</td></tr>`).join('') || `<tr><td colspan="3">${t('clientTrafficPending')}</td></tr>`;}
function syncMessage(sync:Row){
  if(sync.status==='running')return sync.total ? `${t('syncWorking')} ${sync.done} / ${sync.total}` : t('syncChecking');
  if(sync.status==='failed')return t(sync.error);
  if(sync.status==='complete')return sync.added ? (lang==='en' && sync.added===1 ? 'Added 1 reference version' : t('syncUpdated').replace('{n}',fmtNumber(sync.added))) : t('syncCurrent');
  return sync.checked ? `${t('syncLast')} · ${fmtDate(sync.checked)}` : '';
}
function scheduleSyncCheck(){
  clearTimeout(syncPoll);
  if(state.reference_sync?.status!=='running')return;
  syncPoll=setTimeout(async()=>{
    try{
      const {references,reference_errors,...update}=await api.call('reference_sync_status',{include_catalog:true});
      state.reference_sync=update;
      if(update.status==='complete'){
        state.references=references;
        state.reference_errors=reference_errors;
        folderEdit=null;
      }
    }catch{
      state.reference_sync={...state.reference_sync,status:'failed',error:'operation_failed'};
    }
    if(tab==='references'){
      if(state.reference_sync.status!=='running')render();
      else {
        const status=document.getElementById('github-progress');
        if(status)status.textContent=syncMessage(state.reference_sync);
      }
    }
    scheduleSyncCheck();
  },450);
}
async function updateFromGithub(){
  const current=state.reference_sync;
  if(current?.status==='running')return;
  const source=(folderEdit??current.source).trim();
  state.reference_sync=await api.call('reference_sync',{source});
  folderEdit=null;
  render();
}
function referencesView() {
  const sync=state.reference_sync||{}, running=sync.status==='running';
  const source=sync.source||'';
  const shortSource=source.split('/').slice(3,5).join('/');
  return `<div class="section-header reference-toolbar">
    <input id="library-search" class="library-search" placeholder="${t('searchModels')}" aria-label="${t('model')}" value="${escape(librarySearch)}">
    <div class="actions">
      <button data-reference-refresh class="library-refresh" title="${t('refreshReferences')}" aria-label="${t('refreshReferences')}">↻</button>
      ${button('import-reference','import')}${button('generate-reference','rebuild')}
      <button id="github-update" class="primary" ${running?'disabled':''}><svg aria-hidden="true" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v12M7 10l5 5 5-5M4 15v5h16v-5"/></svg>${t(running?'syncWorking':'syncGithub')}</button>
    </div></div>
    <div class="library-count sync-summary"><span>${latestReferences().length} ${t('models')} · ${state.references.length} ${t('referenceVersions')}</span>
      <span id="github-progress" role="status" class="${sync.status==='failed'?'sync-error':''}">${escape(syncMessage(sync))}</span>
      <details class="sync-source" ${disclosure('github-source')}><summary title="${escape(source)}">${t('syncFolder')} · ${escape(shortSource)}</summary>
        <div class="sync-edit">
          <label>GitHub<input id="github-folder" type="url" autocomplete="off" spellcheck="false" maxlength="512" value="${escape(folderEdit??source)}" ${running?'disabled':''}></label>
          <button id="github-default" class="small" ${running?'disabled':''}>${t('syncDefault')}</button>
          <small>${t('syncFolderHint')}</small>
        </div>
      </details>
    </div>${state.reference_errors?.length?`<details class="warning"><summary>${t('referenceLoadErrors')} · ${state.reference_errors.length}</summary>${state.reference_errors.map((x:Row)=>`<p>${escape(x.file)} · ${t(x.reason)}</p>`).join('')}</details>`:''}<div id="reference-rows">${referenceRows(librarySearch)}</div>`;
}
function referenceRow(r:Row){return `<tr><td>${escape(r.model.split('/').at(-1))}<small>${escape(r.family)} · ${fmtDate(r.date)}</small></td><td class="mono">${r.version}</td><td>${t(r.source)}<details ${disclosure('reference:'+r.id)}><summary>${t('details')}</summary><p>${t('referencePurpose')}: ${escape(t(r.purpose))}<br>${t('source')}: ${escape(r.provenance)}<br>${t('provider')}: ${escape(r.provider)}<br>${t('sourceNote')}: ${escape(r.source_note || t('unknown'))}<br>${t('calibration')}: ${r.calibration_count} · ${t(r.baseline_available?'publishedSelfTest':'needs_calibration')}</p>${state.calibrations.filter((c:Row)=>c.reference===r.id).map((c:Row)=>`<p>${fmtDate(c.created)} · ${escape(c.environment.client||c.environment.protocol)} · ${escape(t(c.environment.layout))} · ${escape(c.source)}<br>${t('referencePurpose')}: ${escape(t(c.provenance?.purpose || (c.source.startsWith('published-')?'published-reference':'trusted-reference')))}<br>${t('sourceNote')}: ${escape(c.provenance?.source_note || t('unknown'))}</p>`).join('')}</details></td><td>${r.count}</td><td><div class="actions"><button class="small" data-use="${r.id}">${t('use')}</button><button class="small" data-ref-export="${r.id}">${t('export')}</button><button class="small" data-ref-calibrate="${r.id}">${t('calibrate')}</button></div></td></tr>`;}
function referenceRows(search: string) {
  const groups=new Map<string,Row[]>();
  for(const r of latestReferences().filter(r=>(r.model+' '+familyName(r)).toLowerCase().includes(search.toLowerCase()))){const family=familyName(r);groups.set(family,[...(groups.get(family)||[]),r]);}
  return [...groups].map(([family,rows])=>`<details class="family-group" ${search?'open':disclosure('family:'+family)}><summary><span class="family-emblem">${escape(family[0])}</span><strong>${escape(family)}</strong><span>${rows.length} ${t('models')}</span></summary><div class="table-wrap"><table><thead><tr><th>${t('model')}</th><th>${t('version')}</th><th>${t('source')}</th><th>${t('count')}</th><th></th></tr></thead><tbody>${rows.map(referenceRow).join('')}</tbody></table></div></details>`).join('') || `<div class="empty">${t('noModels')}</div>`;
}
function historyView() {
  const detail=state.reports.find((r:Row)=>r.id===viewedReport);
  return (detail ? reportDetails(detail):'')+(state.reports.length ? `<div class="table-wrap history-table"><table><thead><tr><th>${t('date')}</th><th>${t('model')}</th><th>${t('entry')}</th><th>${t('currentError')}</th><th>${t('cp99Label')}</th><th></th></tr></thead><tbody>${state.reports.map((r: Row) => `<tr><td>${fmtDate(r.created)}</td><td>${escape(r.model)}<small>${r.version} · ${r.valid}/${r.total}</small></td><td>${t(r.entry)}</td><td class="${metricTone(r.metrics)}">${metricSummary(r)}</td><td>${percent(r.metrics?.cp99_p0)}</td><td><div class="actions"><button class="small" data-report-view="${r.id}">${t('details')}</button><button class="small" data-report-export="${r.id}">${t('export')}</button><button class="small" data-reanalyze="${r.id}">${t('recheck')}</button></div></td></tr>`).join('')}</tbody></table></div>` : `<div class="empty">${t('noReports')}</div>`);
}
function reportDetails(r:Row) {
  const env=r.environment || {};
  const fields: [string,unknown][]=[['model',r.model],['version',r.version],['method',r.method],['date',fmtDate(r.created)],['entry',t(r.entry)],
    ['declaredModel',r.connection?.declared_model || t('unknown')],['endpointHost',r.connection?.endpoint_host || '—'],['calibration',r.calibration || t('none')],['referencePurpose',r.baseline_purpose?t(r.baseline_purpose):t('unknown')]];
  for (const key of ['client','reasoning','context','tools','layout','protocol','temperature','thinking']) {
    if(key==='thinking' && r.connection?.requested_effort){
      fields.push([key,thinkingSummary(r.connection)]);
      continue;
    }
    if(key==='temperature' && r.connection?.sampling_temperature===null)continue;
    if (env[key]!==undefined) fields.push([key,labelValue(env[key])]);
  }
  return `<section class="panel report-details" id="report-details" tabindex="-1"><div class="section-header"><h2>${t('reportDetails')}</h2><div class="actions">${button('copy-report-summary','copySummary')}${button('close-report','close')}</div></div>
    ${metricsContent(r)}
    <dl class="report-fields">${fields.map(([key,v])=>`<div><dt>${t(key)}</dt><dd>${escape(v)}</dd></div>`).join('')}</dl>
    <p>${t('valid')}: ${r.valid} / ${r.total}</p>${r.integrity ? `<p class="muted">${['missing','duplicates','invalid','outside'].map(key=>`${t(key)}: ${r.integrity[key]?.length || 0}`).join(' · ')}</p>`:''}
    ${['api','proxy'].includes(r.entry)?connectionOutcomeContent(r):''}${r.limitation?`<p class="inline-note">${t(r.environment?.layout==='mixed-batch-100-v1'?'batch100Note':r.environment?.input_profile==='paste-v2'?'manualComparisonNote':'publishedBaselineNote')}</p>`:''}${usageContent(r.usage,'report:'+r.id+':usage')}${state.tasks.find((x:Row)=>x.report===r.id)?timingContent(state.tasks.find((x:Row)=>x.report===r.id)):''}<p class="inline-note">${t('offlineNote')}</p></section>`;
}
function render() {
  closeFieldHelp();
  rememberDisclosures();
  document.querySelector('.toast')?.remove();
  document.documentElement.lang = lang === 'zh' ? 'zh-CN' : 'en';
  const paths = ['M5 4h14a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H9l-5 3V6a2 2 0 0 1 1-2M8 10h1m3 0h1m3 0h1',
    'm8 5-6 7 6 7m8-14 6 7-6 7m-3-16-3 18',
    'M3 4h18v13H3zM8 21h8m-4-4v4',
    'M3 6c0-5 18-5 18 0s-18 5-18 0m0 0v12c0 5 18 5 18 0V6M3 12c0 5 18 5 18 0',
    'M14.7 6.3a5 5 0 0 0-6.4 6.4L3 18l3 3 5.3-5.3a5 5 0 0 0 6.4-6.4L15 12l-3-3z',
    'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18m0 3v6l4 2','M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18M9 9a3 3 0 0 1 6 0c0 2-3 2-3 4m0 3h.01'];
  const icons = paths.map(d=>`<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="${d}"/></svg>`);
  const navIcons = [icons[2],icons[0],icons[1],icons[2],icons[3],icons[5]];
  const themeIcon=(night:boolean)=>night?'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M20.8 13.5A9 9 0 0 1 10.5 3.2 9 9 0 1 0 20.8 13.5Z"/></svg>':'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5"/></svg>';
  root.innerHTML = `<div class="shell"><aside class="sidebar"><div class="brand"><span class="brand-mark" aria-hidden="true"><i></i><i></i><i></i></span><span class="brand-name">ModelMonitor</span></div><nav class="nav" aria-label="${t('navigation')}">${['local','manual','api','clients','references','history'].map((x,i)=>!showClientAccess && x==='clients'?'':`<button data-tab="${x}" title="${t(x==='local'?'localConnections':x)}" aria-label="${t(x==='local'?'localConnections':x)}" class="${(tab===x || tab==='maintenance'&&x==='references')?'active':''}" aria-current="${(tab===x || tab==='maintenance'&&x==='references')?'page':'false'}"><span class="nav-icon" aria-hidden="true">${navIcons[i]}</span><span class="nav-label">${t(x==='local'?'localConnections':x)}</span></button>`).join('')}</nav><div class="sidebar-bottom"><button data-tab="settings" class="settings-nav ${tab==='settings'?'active':''}" aria-current="${tab==='settings'?'page':'false'}">${settingsIcon}<span>${t('settings')}</span></button><span class="local-indicator"><i></i><span>${t('localWorkspace')}</span></span><div class="workspace-identity"><span class="workspace-avatar">M</span><div><b>${t('personalWorkspace')}</b><small>ModelMonitor Desktop</small></div></div></div></aside>
    <header class="app-top"><div class="breadcrumb"><span>${t('workspace')}</span><span aria-hidden="true">/</span><b>${t(tab==='maintenance'?'references':tab==='local'?'localConnections':tab)}</b></div><div class="top-utilities"><div class="appearance-switch" role="group" aria-label="${t('appearance')}">${(['day','night'] as const).map(mode=>`<button data-appearance="${mode}" aria-pressed="${appearance===mode}" aria-label="${t(mode)}" title="${t(mode)}"><span aria-hidden="true">${themeIcon(mode==='night')}</span><span>${t(mode)}</span></button>`).join('')}</div><button data-tab="help" class="utility" aria-label="${t('help')}" title="${t('help')}">?</button><button id="language-toggle" class="utility" aria-label="${lang==='zh'?'Switch to English':'切换到中文'}">${lang==='zh'?'EN':'中'}</button></div></header>
    <main class="main"><div class="page-heading"><h1>${t(tab==='local'?'localConnections':tab)}</h1><div class="page-heading-actions"><button id="page-guide-open" class="outline small" aria-haspopup="dialog">${t('pageGuide')}</button>${tab==='api'?button('api-new','apiNew','outline'):''}${tab==='manual'?`<div class="manual-toolbar"><label>${t('manualTask')}<select id="manual-session">${(state.manual_sessions || []).filter((s:Row)=>s.reference===selected).map((s:Row)=>option(s.id,s.name || fmtDate(s.created),manualSession)).join('')}</select></label>${button('new-manual-session','newManualTask','outline')}</div>`:''}</div></div>${({local:localView,manual:manualView,api:apiView,clients:clientsView,references:referencesView,maintenance:maintenanceView,history:historyView,help:helpView,settings:()=>settingsView(settingsMeta,lang,appearance)} as Record<string,()=>string>)[tab]()}</main>${pageGuideDialog()}<footer class="app-footer">${t('localWorkspace')}</footer></div><aside id="field-help-panel" popover="auto" role="dialog" aria-labelledby="field-help-title"><div class="field-help-heading"><h2 id="field-help-title"></h2><button type="button" id="close-field-help" aria-label="${t('closeHelp')}">×</button></div><div id="field-help-body"></div></aside>`;
  if (['maintenance'].includes(tab) && taskWorkspace().form.connection_id) [...(taskWorkspace().form.via_proxy?['saved-connection']:[]),'base-url','api-key','target-model','protocol'].forEach(id => {
    const control=document.getElementById(id) as HTMLInputElement|null;if(control)control.disabled = true;
  });
  root.insertAdjacentHTML('beforeend',`<aside id="use-reference-dialog" popover="auto" role="dialog" aria-label="${t('useReferenceTitle')}" class="mode-picker"><h2>${t('useReferenceTitle')}</h2><p>${escape(state.references.find((r:Row)=>r.id===useReference)?.model || '')}</p><div class="actions"><button data-use-mode="manual">${t('manual')}</button><button data-use-mode="api">${t('api')}</button><button popovertarget="use-reference-dialog" popovertargetaction="hide">${t('close')}</button></div></aside>`);
  root.insertAdjacentHTML('beforeend',`${localInfoDialog()}<dialog id="task-info-dialog" class="compact-dialog" aria-labelledby="task-info-title"><div class="compact-dialog-heading"><h2 id="task-info-title">${t('localTaskDetails')}</h2><button id="task-info-close" class="compact-close" aria-label="${t('close')}">×</button></div><div id="task-info-body"></div></dialog>`);
  attachFieldHelp();
  bind();
  bindLocal();
  if(tab==='settings')bindSettings({lang,meta:settingsMeta,api,action,notify:toast,translate:t,language:async next=>{lang=next;localStorage.setItem('language',lang);await api.call('ui_language',{language:lang});render();}});
  (document.getElementById('local-info-dialog') as HTMLDialogElement).onclose=()=>{updateLocalDetail(true);void quoteLocal();};
  if(state.reference_sync?.status==='running')scheduleSyncCheck();
  if(tab==='local')void quoteLocal();
  if(tab==='api' && !taskWorkspace().estimate)void quoteApi();
  if(tab==='clients'){
    updateClientStatus();
    (document.getElementById('takeover') as HTMLButtonElement).disabled=state.clients.recovery_pending || clientSource().supported===false || !!clientSource().error || localRows().some(c=>c.client===takeoverClient&&c.scope==='user'&&c.auth_kind==='account');
    (document.getElementById('restore') as HTMLButtonElement).disabled=!state.clients.recovery_pending;
    (document.getElementById('proxy-stop') as HTMLButtonElement).disabled=!state.proxy.running || state.clients.recovery_pending;

  }
}
function captureApi() {
  if (!workspaces[tab] || !document.getElementById('task-kind')) return taskWorkspace().form;
  const data=taskWorkspace().form;
  if(tab!=='clients' && !data.via_proxy)Object.assign(data,{connection_id:value('saved-connection'),name:value('connection-name'),base_url:value('base-url'),api_key:value('api-key'),model:value('target-model'),protocol:value('protocol')});
  Object.assign(data,{kind:value('task-kind'),request_limit:Number(value('request-limit')),token_limit:Number(value('token-limit')),
    input_price:value('input-price')===''?null:Number(value('input-price')),output_price:value('output-price')===''?null:Number(value('output-price')),
    reference:value('task-kind')==='generate'?null:selected,via_proxy:tab==='clients' || (tab==='maintenance' && data.via_proxy===true),task_origin:tab,
    reference_confirmed:checked('reference-confirmed'),calibration:null,consent:checked('cost-consent')});
  if(tab==='maintenance')Object.assign(data,{contrast_id:data.kind==='generate'?(value('contrast-connection')||null):null,trusted:checked('trusted-api'),purpose:value('reference-purpose'),source_note:value('source-note'),generation_rounds:Number(value('generation-rounds')||1),generation_quota:Number(value('generation-quota')||20),layout_passes:Number(value('layout-passes')||0)});
  return taskWorkspace().form;
}
function invalidateManual() {
  manualRevision++;
  manualEdited = true;
  report = null;
  integrity = null;
  const status = document.getElementById('manual-status');
  if (status) status.innerHTML = statusContent();
}
async function saveDraft() {
  clearTimeout(draftTimer);
  if (tab === 'manual' && selected) { draft = value('answers'); await api.call('draft_save',{reference:selected,session:manualSession,text:draft}); }
}
function on(id: string, fn: () => Promise<void>) {
  const element=document.getElementById(id);
  if(element)element.onclick=()=>void action(fn);
}
function bindPrepare(){
  on('prepare-api',async()=>{
    const data:Row={...captureApi(),kind:'check',preflight:true};
    if(preparationTask()?.consumed_by)data.preparation_id='';
    const estimate=await api.call('estimate',data);
    const task=await api.call('start',{...data,consent:true,confirmation:estimate.confirmation});
    workspaces.api.form.preparation_id=task.id;workspaces.api.estimate=null;quoteRevision++;
    showStartedTask(task,data.preparation_id);
  });
}
function bindApiAddress(id:string, protocolId:string){
  const field=document.getElementById(id) as HTMLInputElement|null;
  if(!field)return;
  const hint=document.createElement('small');
  hint.id=id+'-hint';hint.className='api-address-hint';hint.setAttribute('role','status');
  field.setAttribute('aria-describedby',hint.id);
  field.after(hint);
  const update=()=>{
    field.removeAttribute('aria-invalid');
    // A domain alone can be valid. Never rewrite the input or try a second URL.
    const bare=/^https?:\/\/[^/?#\s]+\/?$/i.test(field.value);
    hint.hidden=!bare;hint.textContent=bare?t('apiRootHint'):'';
  };
  field.addEventListener('input',update);
  document.getElementById(protocolId)?.addEventListener('change',update);
  update();
}
function bind() {
  bindApiAddress('base-url','protocol');
  bindApiAddress('local-add-url','local-add-protocol');
  root.querySelectorAll<HTMLButtonElement>('[data-appearance]').forEach(control => {
    control.onclick = () => {
      applyAppearance(control.dataset.appearance === 'day' ? 'day' : 'night');
      localStorage.setItem('appearance', appearance);
    };
  });
  root.querySelectorAll<HTMLElement>('[data-tab]').forEach(el => el.onclick = () => void action(async () => {
    await navigate(el.dataset.tab!);
  }));
  on('language-toggle',async () => { await saveDraft();captureApi();lang=lang==='zh'?'en':'zh';localStorage.setItem('language',lang);await api.call('ui_language',{language:lang});render(); });
  ['reference-model','reference-version'].forEach(id => document.getElementById(id)?.addEventListener('change',() => void action(async () => {
    if(workspaces[tab])taskWorkspace().touched=true;
    await saveDraft();captureApi();
    selected = id==='reference-model' ? latestReferences().find((r: Row) => r.model===value(id))!.id : value(id);
    if(tab==='api'){taskWorkspace().form.preparation_id='';quoteRevision++;}
    await loadReference();render();
  })));
  document.getElementById('answers')?.addEventListener('input', () => { draft=value('answers');invalidateManual();clearTimeout(draftTimer);const data={reference:selected,session:manualSession,text:draft};draftTimer=setTimeout(()=>void api.call('draft_save',data).catch(()=>{}),500); });
  on('new-manual-session',async()=>{await saveDraft();const s=await api.call('manual_session_create',{reference:selected});localStorage.setItem('manual-session:'+selected,s.id);await refresh();await loadReference();render();});
  document.getElementById('manual-session')?.addEventListener('change',()=>void action(async()=>{const id=value('manual-session');await saveDraft();localStorage.setItem('manual-session:'+selected,id);await loadReference();render();}));
  on('copy-questions',async () => { await saveDraft();await api.copy(questions);copiedQuestions=true;render();toast(t('copied')); });
  on('clear-answers',async()=>{draft='';(document.getElementById('answers') as HTMLTextAreaElement).value='';invalidateManual();await saveDraft();});
  on('back-library',async()=>navigate('references'));
  on('check-answers',async () => {
    const revision=manualRevision, reference=selected, text=value('answers');
    await saveDraft();const checked=await api.call('manual',{reference,text,check_only:true});
    if (revision!==manualRevision || reference!==selected) return;
    integrity=checked;report=null;manualEdited=false;document.getElementById('manual-status')!.innerHTML=statusContent();
  });
  on('evaluate',async () => {
    const revision=manualRevision, reference=selected, text=value('answers');
    await saveDraft();const checked=await api.call('manual',{reference,text,check_only:true});
    if (revision!==manualRevision || reference!==selected) return;
    const result=await api.call('manual',{reference,text,input_profile:'paste-v2',session:manualSession});
    if (revision!==manualRevision || reference!==selected) return;
    integrity=checked;report=result;manualEdited=false;
    document.getElementById('manual-status')!.innerHTML=statusContent();await refresh();
  });
  document.getElementById('saved-connection')?.addEventListener('change',() => { const c=connections.find(c=>c.id===value('saved-connection'));captureApi();taskWorkspace().form={...taskWorkspace().form,...(c||{name:'',base_url:'',model:'',protocol:'openai-chat'}),connection_id:c?.id||'',api_key:'',preparation_id:''};taskWorkspace().estimate=null;render(); });
  document.getElementById('task-kind')?.addEventListener('change',()=>{captureApi();taskWorkspace().estimate=null;render();});
  document.getElementById('maintenance-route')?.addEventListener('change',()=>void action(async()=>{
    const via=value('maintenance-route')==='relay';captureApi();
    const w=workspaces.maintenance;
    if(via){
      const c=connections.find(c=>c.id===state.proxy.connection_id);
      if(!state.proxy.running || !state.clients.recovery_pending || !c){render();throw new Error('client_not_taken_over');}
      if(!w.form.via_proxy)w.form.direct=Object.fromEntries(['connection_id','name','base_url','api_key','model','protocol'].map(key=>[key,w.form[key]]));
      w.form={...w.form,...c,connection_id:c.id,via_proxy:true};
    }else{
      const direct=w.form.direct || {protocol:'openai-chat',base_url:'',model:'',api_key:'',connection_id:''};
      w.form={...w.form,...direct,kind:w.form.kind,via_proxy:false,direct:undefined};
    }
    w.estimate=null;render();
  }));
  root.querySelectorAll('#base-url,#api-key,#target-model,#protocol,#request-limit,#token-limit,#input-price,#output-price,#api-calibration,#contrast-connection,#reference-purpose,#source-note,#generation-rounds,#generation-quota,#layout-passes,#reference-confirmed,#trusted-api').forEach(el=>el.addEventListener('input',()=>{
    if(['base-url','api-key','protocol'].includes(el.id)){
      const saved=document.getElementById('saved-connection') as HTMLSelectElement|null;
      if(saved?.value){saved.value='';delete taskWorkspace().form.auth_scheme;}
    }
    captureApi();taskWorkspace().estimate=null;quoteRevision++;
    if(tab==='api'){
      if(['base-url','api-key','target-model','protocol'].includes(el.id)){taskWorkspace().form.preparation_id='';document.getElementById('connection-verification')!.innerHTML=verificationContent();bindPrepare();}
      document.getElementById('cost-estimate')!.innerHTML=apiCostContent();clearTimeout(quoteTimer);quoteTimer=setTimeout(()=>void quoteApi(),300);
    }else{document.getElementById('cost-estimate')!.innerHTML='';(document.getElementById('cost-consent') as HTMLInputElement).checked=false;}
  }));
  on('save-connection',async () => {const data=captureApi(),oldId=data.connection_id;connections=await api.saveConnection(data);taskWorkspace().form.api_key='';taskWorkspace().form.connection_id=oldId || connections[connections.length-1].id;render();toast(t('savedOk'));});
  on('unlock-connections',async()=>{if(!confirm(t('localUnlockNotice')))return;connections=await api.unlockConnections();render();});
  on('api-new',async()=>{captureApi();workspaces.api.form={...workspaces.api.form,preparation_id:''};workspaces.api.estimate=null;quoteRevision++;render();});
  on('api-settings',async()=>{document.getElementById('api-budget-details')!.innerHTML=apiBudgetDetails();(document.getElementById('api-settings-dialog') as HTMLDialogElement).showModal();});
  on('api-settings-close',async()=>{(document.getElementById('api-settings-dialog') as HTMLDialogElement).close();});
  bindPrepare();bindApiStart();
  on('estimate',async () => {
    const data=captureApi(), suggestion=suggestedReference(data.model || '');
    if(tab==='api' && data.kind==='audit' && !taskWorkspace().touched && !data.calibration && suggestion && suggestion.id!==selected){
      selected=suggestion.id;await loadReference();data.reference=selected;taskWorkspace().form=data;
      taskWorkspace().estimate=await api.call('estimate',data);render();toast(t('referenceAutoSelected'));
    }else{taskWorkspace().estimate=await api.call('estimate',data);document.getElementById('cost-estimate')!.innerHTML=estimateContent();}
  });
    if(tab!=='api')on('start-task',async () => { const data=captureApi();const estimate=taskWorkspace().estimate;if(!estimate)throw new Error('consent_required');await api.call('start',{...data,confirmation:estimate.confirmation});await refresh();updateTasks(); });
  on('github-update',updateFromGithub);
  document.getElementById('github-folder')?.addEventListener('input',()=>{folderEdit=value('github-folder');});
  on('github-default',async()=>{
    folderEdit=state.reference_sync.default_source;
    (document.getElementById('github-folder') as HTMLInputElement).value=state.reference_sync.default_source;
  });
  on('import-reference',async () => { const result=await api.importFile();if(result){await refresh();render();toast(t('savedOk'));} });
  on('generate-reference',async () => { await navigate('maintenance');taskWorkspace().form.kind='generate';taskWorkspace().estimate=null;render(); });
  document.getElementById('library-search')?.addEventListener('input',()=>{rememberDisclosures(document.getElementById('reference-rows')!);librarySearch=value('library-search');replaceContent(document.getElementById('reference-rows')!,()=>referenceRows(librarySearch));});

  on('proxy-stop',async () => { await api.call('proxy_stop');preparedConfiguration='';await refresh();render(); });
  on('takeover',async () => {
    const current=clientSource(),chosen=connections.find(c=>c.id===(state.proxy.running?state.proxy.connection_id:clientConnection)) || clientForm || {};
    if(!confirm(`${t('confirmTakeover')}\n\n${t('originalConnection')}: ${current.base_url || t('unknown')} · ${current.model || t('unknown')}\n${t('testUpstream')}: ${chosen.base_url || t('unknown')} · ${chosen.model || t('unknown')}`))return;
    const started=!state.proxy.running;
    try{await prepareClientRelay();await api.call('takeover',{client:takeoverClient,configuration_id:preparedConfiguration || current.configuration_id,consent:true});lastRestore=null;conflict=false;}
    catch(error){if(started){await api.call('proxy_stop').catch(()=>{});await refresh();render();}throw error;}
    await refresh();render();
  });
  on('restore',async () => {takeoverClient=state.clients.pending_client || takeoverClient; const result=await api.call('restore');lastRestore=result;conflict=!result.restored;if(result.restored){clientForm=null;preparedConfiguration='';}await refresh();render();toast(t(result.restored?'restoreSuccess':'conflicts'),!result.restored); });
  on('preserve-restore',async () => {if(!confirm(t('preserveConfirm')))return;await api.call('restore_preserve');conflict=false;await refresh();render();toast(t('restoreSuccess'));});
  on('close-report',async()=>{viewedReport='';render();});
  on('refresh-clients',async()=>{if(!state.clients.recovery_pending)clientForm=null;await refresh();render();});
  document.getElementById('takeover-client')?.addEventListener('change',()=>{takeoverClient=value('takeover-client');clientForm=null;clientConnection='';preparedConfiguration='';lastRestore=null;conflict=false;render();});
  document.getElementById('proxy-connection')?.addEventListener('change',()=>{clientConnection=value('proxy-connection');preparedConfiguration='';render();});
  for(const [id,key] of [['client-base-url','base_url'],['client-model','model'],['client-key','api_key']])document.getElementById(id)?.addEventListener('input',()=>{if(clientForm)clientForm[key]=value(id);preparedConfiguration='';const path=document.getElementById('client-test-path');if(path)path.textContent=`${takeoverClient==='codex'?'Codex':'Claude Code'} → ModelMonitor → ${clientForm?.base_url || t('unknown')}`;const model=document.getElementById('client-test-model');if(model)model.textContent=`${t('testModel')}: ${clientForm?.model || t('unknown')}`;});
  on('proxy-check',()=>openRelayTask('check'));
  on('proxy-audit',()=>openRelayTask('audit'));
  root.querySelectorAll<HTMLElement>('[data-help-go]').forEach(el=>el.onclick=()=>void action(async()=>{
    await navigate(el.dataset.helpGo!);
  }));
  on('copy-report-summary',async()=>{const r=state.reports.find((r:Row)=>r.id===viewedReport);if(!r)return;await api.copy(`${t('model')}: ${r.model}\n${t('version')}: ${r.version}\n${t('currentError')}: ${percent(r.metrics?.error_rate)}\n${t('cp99Label')}: ${percent(r.metrics?.cp99_p0)}\n${t('date')}: ${fmtDate(r.created)}\n${t('valid')}: ${r.valid}/${r.total}\n${t('continuousResultNote')}`);toast(t('summaryCopied'));});
}
// Delegation continues working when library search and task polling replace rows.
root.addEventListener('click', event => {
  const el=(event.target as HTMLElement).closest<HTMLButtonElement>('button');if(!el)return;
  if(el.id==='local-use-conversation'){void action(async()=>{await navigate('manual');});return;}
  if(el.id==='page-guide-open'){(document.getElementById('page-guide-dialog') as HTMLDialogElement).showModal();return;}
  if(el.id==='page-guide-close'){(document.getElementById('page-guide-dialog') as HTMLDialogElement).close();return;}
  if(el.dataset.logExport){void action(async()=>{await api.exportFile('task_log',{id:el.dataset.logExport});});return;}
  if(el.hasAttribute('data-reference-refresh')){void action(async()=>{await saveDraft();if(workspaces[tab])captureApi();await refresh();render();toast(t('referencesRefreshed'));});return;}
  if(el.dataset.taskResume){void action(()=>resumeDetection(el.dataset.taskResume!));return;}
  if(el.dataset.taskRefresh){void action(async()=>{await refresh();updateTasks();if(tab==='local')updateLocalDetail(true);});return;}
  if(el.dataset.taskDetail){openTaskDetails(el.dataset.taskDetail);return;}
  if(el.id==='task-info-close'){(document.getElementById('task-info-dialog') as HTMLDialogElement).close();return;}
  if(el.id==='local-info-close'||el.id==='local-info-done'){(document.getElementById('local-info-dialog') as HTMLDialogElement).close();return;}
  if(el.dataset.fieldHelp){event.preventDefault();event.stopPropagation();openFieldHelp(el);return;}
  if(el.id==='close-field-help'){event.preventDefault();closeFieldHelp(true);return;}
  if(el.dataset.cancel)void action(async()=>{await api.call('cancel',{id:el.dataset.cancel});await refresh();updateTasks();if(tab==='local')updateLocalDetail(true);});
  if(el.dataset.use)void action(async()=>{useReference=el.dataset.use!;render();document.getElementById('use-reference-dialog')?.showPopover();});
  if(el.dataset.useMode)void action(async()=>{const id=useReference;useReference='';await navigate(el.dataset.useMode!,id);});
  if(el.dataset.refExport)void action(async()=>{await api.exportFile('reference',{reference:el.dataset.refExport});});
  if(el.dataset.refCalibrate)void action(async()=>{await navigate('maintenance',el.dataset.refCalibrate!);taskWorkspace().form.kind='calibrate';taskWorkspace().estimate=null;render();});
  if(el.dataset.reportExport)void action(async()=>{await api.exportFile('report',{id:el.dataset.reportExport});});
  if(el.dataset.reportView)void action(async()=>{await saveDraft();captureApi();viewedReport=el.dataset.reportView!;await navigate('history');document.getElementById('report-details')?.focus();});
  if(el.dataset.reanalyze)void action(async()=>{await api.call('reanalyze',{id:el.dataset.reanalyze});await refresh();render();});
  if(el.dataset.discover)void action(async()=>{connections=await api.discoverConnection(el.dataset.discover!);await refresh();render();toast(t('savedOk'));});
});
window.addEventListener('resize',positionFieldHelp);
window.addEventListener('scroll',positionFieldHelp);
root.innerHTML='<p class="loading">ModelMonitor · Loading local engine…</p>';
void action(async()=>{await api.call('ui_language',{language:lang});await refresh();await loadReference();render();});
let nextPoll=0;
setInterval(async()=>{
  if(busy || polling || performance.now()<nextPoll)return;
  const active=state.tasks.filter((t:Row)=>t.status==='running');
  const proxyView=tab==='clients' && state.proxy.running;
  if(!active.length && !proxyView)return;
  polling=true;
  const snapshot=state;
  try{
    if(proxyView)await refresh();
    else{
      const updates:Row[]=await api.call('task_progress',{ids:active.map((t:Row)=>t.id)});
      if(busy || state!==snapshot)return;
      const finished=updates.filter(row=>row.status!=='running');
      if(finished.some(row=>row.origin==='clients' || ['generate','calibrate'].includes(row.kind)))await refresh();
      else{
        const reports:Row[]=await Promise.all(finished.filter(row=>row.report).map(row=>api.call('report_export',{id:row.report})));
        if(busy || state!==snapshot)return;
        if(reports.length){
          const ids=new Set(reports.map(row=>row.id));
          state.reports=[...reports,...state.reports.filter((row:Row)=>!ids.has(row.id))];
        }
        const byId=new Map(updates.map(row=>[row.id,row]));
        state.tasks=state.tasks.map((row:Row)=>byId.get(row.id) || row);
      }
    }
    updateTasks();
    if(tab==='local'){updateLocalDetail();await quoteLocal();}
    if(tab==='api'){
      const box=document.getElementById('connection-verification');
      if(box){box.innerHTML=verificationContent();bindPrepare();}
      if(!workspaces.api.estimate)await quoteApi();
    }
    const observations=document.getElementById('request-observation-rows');if(observations)observations.innerHTML=observationRows();if(tab==='clients')updateClientStatus();const count=document.getElementById('proxy-count');if(count)count.textContent=`${t('totalCalls')}: ${state.proxy.requests || 0}`;}
  catch{/* Poll errors do not overwrite user input. Explicit actions report errors. */}
  finally{
    nextPoll=performance.now()+(active.some((row:Row)=>row.preflight)?0:proxyView?1250:450);
    polling=false;
  }
},200);

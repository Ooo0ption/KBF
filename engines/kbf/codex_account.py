"""Native Codex account execution. No token extraction, credential copies, or global edits."""
import functools
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path
from codex_oauth_relay import CodexOAuthRelay, OFFICIAL_BASE

def _install_dirs():
    """Known user installers, without sourcing shell startup files or reading secrets."""
    home=Path.home()
    dirs=[]
    def add(value):
        if value:
            path=Path(os.path.expanduser(value))
            if path.is_dir() and str(path) not in dirs:dirs.append(str(path))
    for value in (os.environ.get('NVM_BIN'),os.environ.get('FNM_MULTISHELL_PATH'),
                  '/opt/homebrew/bin','/usr/local/bin',home/'.local/bin',home/'bin',
                  home/'.npm-global/bin',home/'.npm-packages/bin',home/'.npm/bin',
                  Path(os.environ.get('VOLTA_HOME') or home/'.volta')/'bin',
                  Path(os.environ.get('ASDF_DATA_DIR') or home/'.asdf')/'shims',
                  home/'.asdf/bin',home/'.local/share/mise/shims',home/'.local/share/mise/bin',
                  os.environ.get('PNPM_HOME'),home/'Library/pnpm',home/'.local/share/pnpm'):
        add(value)
    # npm prefix is the only npmrc setting consumed; tokens are never returned or logged.
    npmrc=home/'.npmrc'
    try:
        if npmrc.is_file() and npmrc.stat().st_size<=65536:
            for line in npmrc.read_text('utf-8').splitlines():
                match=re.match(r'^\s*prefix\s*=\s*(.*?)\s*$',line)
                if match:
                    value=match.group(1).strip('"\'').replace('${HOME}',str(home))
                    if value and '$' not in value and Path(value).expanduser().is_absolute():add(Path(value).expanduser()/'bin')
    except (OSError,UnicodeError,RuntimeError):pass
    patterns=['.nvm/versions/node/*/bin','.local/share/fnm/node-versions/*/installation/bin',
              '.fnm/node-versions/*/installation/bin','Library/Application Support/fnm/node-versions/*/installation/bin',
              '.local/share/mise/installs/node/*/bin','.asdf/installs/nodejs/*/bin']
    for pattern in patterns:
        try:
            matches=sorted(home.glob(pattern),key=lambda p:tuple(int(x) for x in re.findall(r'\d+',str(p.relative_to(home)))),reverse=True)
            for path in matches[:32]:add(path)
        except OSError:pass
    return dirs


def runtime_env(cli):
    """Finder PATH may omit both a version-manager launcher and its matching Node."""
    env=dict(os.environ)
    dirs=[]
    # Prefer the runtime next to this launcher over a different Node on PATH.
    candidates=[str(Path(cli).parent),str(Path(cli).resolve().parent)]
    for parent in list(Path(cli).resolve().parents)[:8]:
        if (parent/'bin/node').is_file():candidates.append(str(parent/'bin'));break
    candidates += [p for p in env.get('PATH','').split(os.pathsep) if p]
    candidates += _install_dirs()+['/usr/bin','/bin']
    for directory in candidates:
        if directory not in dirs and Path(directory).is_dir():dirs.append(directory)
    env['PATH']=os.pathsep.join(dirs)
    return env

@functools.lru_cache(maxsize=64)
def _version(path, mtime, search_path):
    try:
        result=subprocess.run([path,'--version'],capture_output=True,text=True,timeout=5,env={**os.environ,'PATH':search_path})
        match=re.search(r'codex-cli (\d+)\.(\d+)\.(\d+)',result.stdout)
        return match.group(0) if result.returncode==0 and match else None
    except (OSError,UnicodeError,subprocess.SubprocessError): return None


def installed_cli():
    candidates=[shutil.which('codex')]+[str(Path(d)/'codex') for d in _install_dirs()]
    candidates += ['/Applications/Codex.app/Contents/Resources/codex',str(Path.home()/'Applications/Codex.app/Contents/Resources/codex')]
    seen=set();outdated=None
    for path in candidates:
        if not path or path in seen:continue
        seen.add(path)
        try:
            if not Path(path).is_file() or not os.access(path,os.X_OK) or path.endswith(('.cmd','.bat')):continue
            version=_version(path,Path(path).stat().st_mtime_ns,runtime_env(path)['PATH'])
            if version:
                number=tuple(int(x) for x in re.findall(r'\d+',version))
                if number >= (0,172,0):return path,version
                outdated=version
            else:_version.cache_clear()  # Refresh after a missing runtime is installed.
        except OSError:continue
    # A known old version is different from a missing/unlaunchable executable.
    return None,outdated


def account_fingerprint(home):
    data=json.loads((Path(home)/'auth.json').read_text())
    tokens=data.get('tokens') or {}
    if data.get('auth_mode')!='chatgpt' or not tokens.get('access_token'):
        raise ValueError('local_login_unavailable')
    # Bind confirmation to the account, while allowing Codex to rotate its tokens.
    account=tokens.get('account_id')
    if not account:
        account=tokens.get('id_token') or tokens['access_token']
    return hashlib.sha256(str(account).encode()).hexdigest()

def toml(value):
    if isinstance(value,dict):return '{'+','.join(k+'='+toml(v) for k,v in value.items())+'}'
    return json.dumps(value)

def launch_options(relay, folder, system):
    instructions = folder/'instructions.txt'
    instructions.write_text(system+'\nAnswer the numbered questions directly. Do not use tools, files, or web search.')
    return {
        'model_provider': 'modelmonitor_account',
        'model_providers.modelmonitor_account': {
            'name': 'ModelMonitor account test', 'base_url': relay.base_url,
            'wire_api': 'responses', 'requires_openai_auth': True,
            'supports_websockets': False, 'request_max_retries': 0, 'stream_max_retries': 0,
        },
        'model_reasoning_effort': 'low', 'model_instructions_file': str(instructions),
        'project_doc_max_bytes': 0, 'features.shell_tool': False, 'features.view_image': False,
        'features.shell_snapshot': False, 'features.apps': False, 'features.plugins': False,
        'features.multi_agent': False, 'web_search': 'disabled', 'approval_policy': 'never',
        'cli_auth_credentials_store': 'file', 'history.persistence': 'none',
        'analytics.enabled': False, 'feedback.enabled': False,
        'log_dir': str(folder/'logs'), 'sqlite_home': str(folder/'sqlite'),
    }


def child_env(cli, home, mock_upstream=None):
    env = {k:v for k,v in runtime_env(cli).items()
           if not k.startswith(('OPENAI_', 'ANTHROPIC_', 'CODEX_', 'CLAUDE_', '_PYI_'))
           and k not in ('NODE_OPTIONS', 'RUST_LOG', 'ELECTRON_RUN_AS_NODE')}
    env['CODEX_HOME'] = str(home)
    if getattr(__import__('sys'), 'frozen', False) and 'DYLD_LIBRARY_PATH_ORIG' in env:
        env['DYLD_LIBRARY_PATH'] = env['DYLD_LIBRARY_PATH_ORIG']
    if mock_upstream:
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            env[key] = env[key.lower()] = 'http://127.0.0.1:1'
        env['NO_PROXY'] = env['no_proxy'] = '127.0.0.1,localhost'
    return env


def execute_batch(home, model, text, system, usage, progress, *, mock_upstream=None,
                  probe_count=10, pool=None, configuration_id=None, batch=None):
    from task_control import TaskStop
    started=time.perf_counter();log=getattr(usage,'diagnostics',None)
    cli,version=installed_cli()
    if not cli:raise ValueError('codex_cli_outdated' if version else 'codex_cli_required')
    if pool is not None:
        result = pool.try_batch(cli, version, home, configuration_id, model, mock_upstream,
                                system, text, usage, progress, probe_count, batch)
        if result is not None:
            return result
        if usage.cancel.is_set():
            raise TaskStop('cancelled')
        if log:log.emit('native_worker_fallback',phase=usage.stage,batch=batch)
    stopped=[]
    request_stage=usage.stage
    admission=None
    settled=False
    def admit(body):
        nonlocal admission
        try:
            usage.stage=request_stage
            admission=usage.admit({'native_request':body.decode('utf-8',errors='replace'),'max_output_tokens':max(2000,80*probe_count)})
            progress(request_stage)
            return True
        except TaskStop as exc:
            stopped.append(str(exc));return False
    relay=CodexOAuthRelay(request_limit=1,mock_upstream=mock_upstream,admit=admit)
    proc=None
    scratch=None
    try:
        scratch=tempfile.TemporaryDirectory(prefix='modelmonitor-codex-')
        tmp=scratch.name
        if True:
            folder=Path(tmp);work=folder/'work';work.mkdir()
            overrides=launch_options(relay, folder, system)
            command=[cli,'exec','--ignore-user-config','--ignore-rules','--ephemeral','--skip-git-repo-check','--sandbox','read-only','--json','-C',str(work),'-m',model]
            for k,v in overrides.items():command+=['-c',k+'='+toml(v)]
            command+=['-']
            env=child_env(cli, home, mock_upstream)
            proc=subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,env=env,cwd=work,start_new_session=os.name!='nt')
            deadline=time.monotonic()+(300 if probe_count>10 else 150);first=True
            while True:
                if usage.cancel.is_set():raise TaskStop('cancelled')
                if stopped:raise TaskStop(stopped[0])
                if time.monotonic()>deadline:raise ValueError('connection_failed')
                try:
                    stdout,_=proc.communicate(input=text if first else None,timeout=.15);break
                except subprocess.TimeoutExpired:first=False
            if stopped:raise TaskStop(stopped[0])
            if usage.cancel.is_set():raise TaskStop('cancelled')
            answers=[];reported=None;tools_used=False
            for line in stdout.splitlines():
                try:event=json.loads(line)
                except ValueError:continue
                if event.get('type')=='turn.completed':reported=event.get('usage')
                if event.get('type') in ('item.started','item.completed'):
                    kind=event.get('item',{}).get('type')
                    # Codex emits non-fatal notices as error items; they are not tool calls.
                    if kind not in ('agent_message','reasoning','error'):tools_used=True
                    if event['type']=='item.completed' and kind=='agent_message':answers.append(event['item'].get('text',''))
            posts=[e for e in relay.events if e['method']=='POST']
            if posts and admission is not None:
                usage.record({'usage':reported or {}},admission=admission)
                settled=True
                if log:log.emit('native_usage_settled',phase=request_stage,request=admission.request,complete=bool(reported))
            if tools_used:raise ValueError('codex_tools_used')
            if any(e['status'] in (401,403) for e in relay.events):raise ValueError('authentication_failed')
            if any(e['status']==429 for e in relay.events):raise ValueError('rate_limited')
            if any(e['status'] in (400,404,422) for e in posts):raise ValueError('protocol_incompatible')
            if proc.returncode or not answers or len(posts)!=1 or posts[0]['status']!=200 or not posts[0].get('complete'):
                raise ValueError('upstream_error')
            return '\n'.join(answers),{'cli_version':version,'model_requests':len(posts),'catalog_requests':sum(e['method']=='GET' for e in relay.events),'status':posts[0]['status']}
    finally:
        if log:
            for event in relay.events:
                log.emit('native_http_end',phase=usage.stage,method=event['method'],status=event['status'],error_type=event.get('error_type'),elapsed_ms=round(event.get('elapsed_seconds',0)*1000,2),first_byte_ms=round(event['first_byte_seconds']*1000,2) if 'first_byte_seconds' in event else None,complete=event.get('complete',False))
            log.emit('native_session_end',phase=usage.stage,cli_ms=round((time.perf_counter()-started)*1000,2))
        if proc and proc.poll() is None:
            if os.name=='nt':proc.kill()
            else:
                try:os.killpg(proc.pid,signal.SIGKILL)
                except ProcessLookupError:pass
            proc.communicate()
        if admission is not None and not settled:
            usage.mark_unknown()
        if usage.pending_reserve:
            usage.mark_unknown();usage.pending_reserve=0
        relay.close()
        if scratch:scratch.cleanup()

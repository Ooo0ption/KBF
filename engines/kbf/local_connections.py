"""Read-only local connection discovery. Secrets never leave the engine."""
import hashlib
import os
import uuid
from threading import RLock
import tomlkit
from pathlib import Path
from urllib.parse import urlsplit
from connections import Recovery, claude_code_endpoint, endpoint_url, config_text, validate_base
from codex_account import installed_cli, account_fingerprint
from codex_oauth_relay import OFFICIAL_BASE

class LocalConnections:
    def __init__(self, recovery):
        self.recovery = recovery
        self.sources = {}
        self.manual = {}
        self.lock=RLock()
        self.refresh_sources()

    def refresh_sources(self):
        # Re-evaluate default paths before both scan and execution. Keep
        # explicit additions separate from the single default per client.
        home=Path(self.recovery.home)
        override=None if self.recovery.explicit_home else os.environ.get('KIMI_CODE_HOME')
        modern=Path(os.path.expanduser(override))/'config.toml' if override else home/'.kimi-code/config.toml'
        kimi=modern if override or modern.exists() else home/'.kimi/config.toml'
        selected=[item for item in self.sources.values() if item[2]=='selected']
        self.sources={}
        for client,path in self.recovery.paths().items():self.add(client,path,'user')
        self.add('kimi',kimi,'user')
        for item in selected:self.add(*item)

    def add_manual(self, data):
        client = data.get('client')
        if client not in ('codex','claude','kimi'): raise ValueError('unsupported_client')
        conn = {k:config_text(data.get(k)) for k in ('name','base_url','model','protocol','api_key')}
        if not all(conn.values()): raise ValueError('connection_required')
        endpoint_url(conn['base_url'], conn['protocol'])
        conn['name']=conn['name'][:80]
        conn['auth_scheme']='x-api-key' if conn['protocol']=='anthropic-messages' else 'bearer'
        identifier='manual-'+uuid.uuid4().hex
        self.manual[identifier]={**conn,'id':identifier,'client':client,'scope':'manual','path':'',
            'configuration_id':uuid.uuid4().hex,'auth_kind':'api_key','ready':True,'reason':'local_ready'}
        return self.describe(identifier)

    def kimi_connection(self, path):
        raw=path.read_text('utf-8')
        cfg=tomlkit.parse(raw)
        alias=config_text(cfg.get('default_model'))
        model=cfg.get('models',{}).get(alias,{}) if alias else {}
        name=config_text(model.get('provider'))
        provider=cfg.get('providers',{}).get(name,{}) if name else {}
        protocol={'kimi':'openai-chat','openai':'openai-chat','openai_legacy':'openai-chat','openai_responses':'openai-responses','anthropic':'anthropic-messages'}.get(provider.get('type'),'')
        conn={'name':'Kimi CLI','base_url':config_text(provider.get('base_url')),'model':config_text(model.get('model')),
              'api_key':config_text(provider.get('api_key')),'protocol':protocol,
              'auth_scheme':'x-api-key' if protocol=='anthropic-messages' else 'bearer'}
        # Do not guess OAuth, helper credentials or custom-header authentication.
        unsupported=bool(provider.get('custom_headers') or provider.get('env') or provider.get('oauth') or not protocol)
        return conn,hashlib.sha256(raw.encode()).hexdigest(),unsupported

    def add(self, client, path, scope):
        # Follow a switched symlink at read time, not just at startup. Keep
        # auth.json relative to the configured Codex home.
        path = Path(os.path.abspath(Path(path).expanduser()))
        identifier = hashlib.sha256((client + '\0' + str(path)).encode()).hexdigest()[:24]
        if identifier not in self.sources or self.sources[identifier][2]!='user':
            self.sources[identifier] = (client, path, scope)

    def add_directory(self, directory):
        root = Path(directory).expanduser().resolve()
        if not root.is_dir():
            raise ValueError('invalid_configuration')
        with self.lock:
            for client,folder,filename in [('claude','.claude','settings.json'),('codex','.codex','config.toml'),('kimi','.kimi-code','config.toml'),('kimi','.kimi','config.toml')]:
                path=root/folder/filename
                if path.is_file():self.add(client,path,'selected')
            if (root/'settings.json').is_file():self.add('claude',root/'settings.json','selected')
            path=root/'config.toml'
            if path.is_file():
                client={'.codex':'codex','.kimi':'kimi','.kimi-code':'kimi'}.get(root.name)
                if not client:
                    try:
                        data=tomlkit.parse(path.read_text('utf-8'))
                        if 'default_model' in data or ('providers' in data and 'models' in data):client='kimi'
                        elif any(k in data for k in ('model','model_provider','model_providers')):client='codex'
                    except (OSError,ValueError,RecursionError,tomlkit.exceptions.TOMLKitError):pass
                if client:self.add(client,path,'selected')
            return self.scan()

    def reader(self, identifier):
        if identifier not in self.sources: raise ValueError('local_connection_missing')
        client,path,_ = self.sources[identifier]
        parent=self.recovery
        class SourceReader(Recovery):
            def paths(self):
                return {**parent.paths(),client:path}
        return client,SourceReader(parent.file.parent,parent.home,codec=parent.codec)

    def describe(self, identifier, *, private=None):
        if identifier in self.manual:
            return {k:v for k,v in self.manual[identifier].items() if k!='api_key'}
        client,path,scope=self.sources[identifier]
        row={'id':identifier,'client':client,'path':str(path),'scope':scope,'ready':False}
        try:
            if not path.is_file():
                if scope!='user' or client=='kimi':return None
                metadata=path.with_name('auth.json') if client=='codex' else (
                    Path(self.recovery.home)/'.claude.json' if path.parent==Path(self.recovery.home)/'.claude' else path.parent/'.claude.json')
                if not metadata.is_file():return None
                row['path']=str(metadata)
            if client=='kimi':
                conn,fingerprint,unsupported=self.kimi_connection(path)
                if conn['base_url']:validate_base(conn['base_url'])
                row.update({k:v for k,v in conn.items() if k!='api_key'})
                row.update(configuration_id=fingerprint,auth_kind='api_key')
                if urlsplit(conn['base_url']).hostname in ('localhost','127.0.0.1','::1'):
                    row['reason']='local_proxy_pending';return row
                if not conn['model']:
                    row['reason']='local_model_missing';return row
                if unsupported or not conn['api_key']:
                    row['reason']='localKimiUnsupported';return row
                if not conn['base_url']:
                    row['reason']='local_credentials_missing';return row
                endpoint_url(conn['base_url'],conn['protocol'])
                if private is not None:private.update(conn)
                row.update(ready=True,reason='local_ready');return row
            client,reader=self.reader(identifier)
            _,raw,conn,fingerprint=reader.snapshot(client)
            row.update({k:conn.get(k,'') for k in ('base_url','model','protocol','auth_scheme','model_source')})
            row['configuration_id']=fingerprint
            row['auth_kind']='api_key'
            if client=='codex':
                provider=raw.get('model_provider','openai')
                cfg=raw.get('model_providers',{}).get(provider,{})
                if cfg.get('wire_api','responses')!='responses':
                    row['reason']='unsupported_protocol';return row
                if raw.get('profile') or any(cfg.get(k) for k in ('http_headers','env_http_headers','query_params','auth')) or (
                        provider=='openai' and (raw.get('openai_base_url') or raw.get('chatgpt_base_url') or cfg.get('base_url'))):
                    row['reason']='codex_route_unsupported';return row
                if not conn['api_key'] and (provider=='openai' or cfg.get('requires_openai_auth')):
                    row['auth_kind']='account'
                    row['base_url']=OFFICIAL_BASE
                    row['transport']='codex-account'
                    if provider!='openai':
                        row['reason']='codex_route_unsupported';return row
                    if not path.with_name('auth.json').is_file():
                        row['reason']='local_login_unavailable';return row
                    try:account=account_fingerprint(path.parent)
                    except ValueError:
                        row['reason']='local_login_unavailable';return row
                    row['configuration_id']=hashlib.sha256((row['configuration_id']+account).encode()).hexdigest()
                    if not row['model']:
                        row['reason']='local_model_missing';return row
                    cli,version=installed_cli()
                    row['cli_version']=version
                    row['ready']=bool(cli)
                    row['reason']='local_ready' if cli else 'codex_cli_outdated' if version else 'codex_cli_required'
                    return row
            if urlsplit(conn['base_url']).hostname in ('localhost','127.0.0.1','::1'):
                row['reason']='local_proxy_pending';return row
            if client=='claude':
                env=raw.get('env',{})
                managed=any(str(env.get(flag,'')).lower() in ('1','true','yes') for flag in (
                    'CLAUDE_CODE_USE_BEDROCK','CLAUDE_CODE_USE_VERTEX','CLAUDE_CODE_USE_FOUNDRY'))
                if managed or env.get('ANTHROPIC_CUSTOM_HEADERS'):
                    row['reason']='local_route_unconfirmed';return row
            if client=='claude' and not conn['api_key']:
                if raw.get('apiKeyHelper'):
                    row['reason']='local_helper_pending'
                elif urlsplit(conn['base_url']).hostname=='api.anthropic.com':
                    # Do not read subscription tokens or the OS keychain, or claim a login is verified.
                    row.update(reason='claude_account_unsupported',auth_kind='account_or_managed',manual_available=True)
                else:row['reason']='local_credentials_missing'
                return row
            if not conn['model']:
                row['reason']='local_model_missing';return row
            if not all(conn.get(k) for k in ('base_url','api_key')):
                row['reason']='local_credentials_missing';return row
            endpoint_url(conn['base_url'],conn['protocol'])
            if private is not None:private.update(conn)
            row.update(ready=True,reason='local_ready')
        except (ValueError,OSError,TypeError,AttributeError,OverflowError,RuntimeError,tomlkit.exceptions.TOMLKitError):
            row.update(ready=False,reason='invalid_configuration',base_url='',model='')
        return row

    def scan(self):
        with self.lock:
            self.refresh_sources()
            return [row for identifier in [*self.sources,*self.manual] if (row:=self.describe(identifier)) is not None]

    def resolve(self, data):
        with self.lock:
            self.refresh_sources()
            return self._resolve(data)

    def _resolve(self, data):
        identifier=data.get('local_id')
        conn={}
        row=self.describe(identifier,private=conn) if identifier in self.sources or identifier in self.manual else None
        if not row: raise ValueError('local_connection_missing')
        if not row['ready']: raise ValueError(row['reason'])
        if not data.get('configuration_id') or row['configuration_id'] != data['configuration_id']:
            raise ValueError('client_configuration_changed')
        if identifier in self.manual:
            conn={k:self.manual[identifier][k] for k in ('name','base_url','model','protocol','api_key','auth_scheme')}
            return {**{k:v for k,v in data.items() if k not in ('transport','_codex_home')},**conn,'task_origin':'local','via_proxy':False}
        if row['client']=='kimi':
            conn['base_url'] = endpoint_url(conn['base_url'], conn['protocol'])
            return {**{k:v for k,v in data.items() if k not in ('transport','_codex_home')},**conn,'task_origin':'local','via_proxy':False}
        if row.get('transport')=='codex-account':
            return {**data,'transport':'codex-account','_codex_home':str(self.sources[identifier][1].parent),
                    'api_key':'','base_url':OFFICIAL_BASE,'model':row['model'],'protocol':'openai-responses',
                    'auth_scheme':'native','task_origin':'local','via_proxy':False,'input_price':None,'output_price':None}
        if self.recovery.journal():raise ValueError('recovery_pending')
        if row['client'] == 'claude':
            conn['base_url'] = claude_code_endpoint(conn['base_url'])
        return {**{k:v for k,v in data.items() if k not in ('transport','_codex_home')},**conn,'task_origin':'local','via_proxy':False}

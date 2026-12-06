"""Read-only local connection discovery. Secrets never leave the engine."""
import hashlib
import json
import os
import uuid
import tomlkit
from pathlib import Path
from urllib.parse import urlsplit
from connections import Recovery, endpoint_url
from codex_account import installed_cli, account_fingerprint
from codex_oauth_relay import OFFICIAL_BASE

class LocalConnections:
    def __init__(self, recovery):
        self.recovery = recovery
        self.sources = {}
        self.manual = {}
        for client, path in recovery.paths().items():
            self.add(client, path, 'user')
        self.refresh_kimi_source()

    def refresh_kimi_source(self):
        # Only one default config; never enumerate alternate providers as active links.
        home = Path(self.recovery.home)
        override = os.environ.get('KIMI_CODE_HOME') if home == Path.home() else None
        modern = Path(override).expanduser() / 'config.toml' if override else home / '.kimi-code/config.toml'
        legacy = home / '.kimi/config.toml'
        chosen = modern if override or modern.exists() else legacy
        self.sources = {k:v for k,v in self.sources.items() if not (v[0]=='kimi' and v[2]=='user')}
        self.add('kimi', chosen, 'user')

    def add_manual(self, data):
        client = data.get('client')
        if client not in ('codex','claude','kimi'): raise ValueError('unsupported_client')
        conn = {k:str(data.get(k,'')).strip() for k in ('name','base_url','model','protocol','api_key')}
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
        model=cfg.get('models',{}).get(cfg.get('default_model',''),{})
        provider=cfg.get('providers',{}).get(model.get('provider',''),{})
        protocol={'kimi':'openai-chat','openai':'openai-chat','openai_legacy':'openai-chat','openai_responses':'openai-responses','anthropic':'anthropic-messages'}.get(provider.get('type'),'')
        conn={'name':'Kimi CLI','base_url':str(provider.get('base_url','')),'model':str(model.get('model','')),
              'api_key':str(provider.get('api_key','')),'protocol':protocol,
              'auth_scheme':'x-api-key' if protocol=='anthropic-messages' else 'bearer'}
        # Do not guess OAuth, helper credentials or custom-header authentication.
        unsupported=bool(provider.get('custom_headers') or provider.get('env') or not protocol)
        return conn,hashlib.sha256(raw.encode()).hexdigest(),unsupported

    def add(self, client, path, scope):
        path = Path(path).expanduser().resolve()
        identifier = hashlib.sha256((client + '\0' + str(path)).encode()).hexdigest()[:24]
        if identifier not in self.sources or self.sources[identifier][2]!='user':
            self.sources[identifier] = (client, path, scope)

    def add_directory(self, directory):
        root = Path(directory).expanduser().resolve()
        if not root.is_dir():
            raise ValueError('invalid_configuration')
        for client, folder, filename in [('claude','.claude','settings.json'),('codex','.codex','config.toml'),('kimi','.kimi-code','config.toml'),('kimi','.kimi','config.toml')]:
            candidates=[root/folder/filename]
            if root.name==folder or filename=='settings.json': candidates.append(root/filename)
            elif (root/filename).is_file():
                try:
                    data=tomlkit.parse((root/filename).read_text('utf-8'))
                    if (client=='kimi')==('default_model' in data and 'models' in data): candidates.append(root/filename)
                except (ValueError,tomlkit.exceptions.ParseError): pass
            for path in candidates:
                if path.is_file(): self.add(client,path,'selected')
        return self.scan()

    def reader(self, identifier):
        if identifier not in self.sources: raise ValueError('local_connection_missing')
        client,path,_ = self.sources[identifier]
        parent=self.recovery
        class SourceReader(Recovery):
            def paths(self):
                return {**parent.paths(),client:path}
        return client,SourceReader(parent.file.parent,parent.home,codec=parent.codec)

    def describe(self, identifier):
        if identifier in self.manual:
            return {k:v for k,v in self.manual[identifier].items() if k!='api_key'}
        client,path,scope=self.sources[identifier]
        row={'id':identifier,'client':client,'path':str(path),'scope':scope,'ready':False}
        try:
            if not path.is_file():
                # Official Claude login can exist without an explicit settings.json.
                metadata=Path(self.recovery.home)/'.claude.json'
                if client!='claude' or scope!='user' or not metadata.is_file():return None
                row['path']=str(metadata)
            if client=='kimi':
                conn,fingerprint,unsupported=self.kimi_connection(path)
                row.update({k:v for k,v in conn.items() if k!='api_key'})
                row.update(configuration_id=fingerprint,auth_kind='api_key')
                if unsupported or not conn['api_key']:
                    row['reason']='localKimiUnsupported';return row
                if urlsplit(conn['base_url']).hostname in ('localhost','127.0.0.1','::1'):
                    row['reason']='local_proxy_pending';return row
                if not conn['model']:
                    row['reason']='local_credentials_missing';return row
                endpoint_url(conn['base_url'],conn['protocol'])
                row.update(ready=True,reason='local_ready');return row
            client,reader=self.reader(identifier)
            _,raw=reader.load(client)
            conn=reader.connection(client)
            row.update({k:conn.get(k,'') for k in ('base_url','model','protocol','auth_scheme','model_source')})
            row['configuration_id']=reader.configuration_id(client)
            row['auth_kind']='api_key'
            if client=='codex':
                provider=raw.get('model_provider','openai')
                cfg=raw.get('model_providers',{}).get(provider,{})
                if cfg.get('wire_api','responses')!='responses':
                    row['reason']='unsupported_protocol';return row
                auth=path.with_name('auth.json')
                material=json.loads(auth.read_text()) if auth.exists() else {}
                if not conn['api_key'] and (provider=='openai' or cfg.get('requires_openai_auth')):
                    row['auth_kind']='account'
                    row['base_url']=OFFICIAL_BASE
                    row['transport']='codex-account'
                    if provider!='openai' or raw.get('openai_base_url') or raw.get('chatgpt_base_url'):
                        row['reason']='codex_route_unsupported';return row
                    if material.get('auth_mode')!='chatgpt' or not material.get('tokens',{}).get('access_token'):
                        row['reason']='local_login_unavailable';return row
                    row['configuration_id']=hashlib.sha256((row['configuration_id']+account_fingerprint(path.parent)).encode()).hexdigest()
                    cli,version=installed_cli()
                    row['cli_version']=version
                    row['ready']=bool(cli and row['model'])
                    row['reason']='local_ready' if row['ready'] else ('codex_cli_outdated' if version else 'codex_cli_required') if not cli else 'local_credentials_missing'
                    return row
            if client=='claude' and not conn['api_key']:
                if raw.get('apiKeyHelper'):
                    row['reason']='local_helper_pending'
                elif urlsplit(conn['base_url']).hostname=='api.anthropic.com':
                    # Do not read subscription tokens or the OS keychain, or claim a login is verified.
                    row.update(reason='claude_account_unsupported',auth_kind='account_or_managed',manual_available=True)
                else:row['reason']='local_credentials_missing'
                return row
            if urlsplit(conn['base_url']).hostname in ('localhost','127.0.0.1','::1'):
                row['reason']='local_proxy_pending';return row
            if not all(conn.get(k) for k in ('base_url','model','api_key')):
                row['reason']='local_credentials_missing';return row
            endpoint_url(conn['base_url'],conn['protocol'])
            row.update(ready=True,reason='local_ready')
        except (ValueError,OSError,TypeError,AttributeError,tomlkit.exceptions.ParseError):
            row.update(ready=False,reason='invalid_configuration',base_url='',model='')
        return row

    def scan(self):
        self.refresh_kimi_source()
        return [row for identifier in [*self.sources,*self.manual] if (row:=self.describe(identifier)) is not None]

    def resolve(self, data):
        identifier=data.get('local_id')
        row=self.describe(identifier) if identifier in self.sources or identifier in self.manual else None
        if not row: raise ValueError('local_connection_missing')
        if not row['ready']: raise ValueError(row['reason'])
        if not data.get('configuration_id') or row['configuration_id'] != data['configuration_id']:
            raise ValueError('client_configuration_changed')
        if identifier in self.manual:
            conn={k:self.manual[identifier][k] for k in ('name','base_url','model','protocol','api_key','auth_scheme')}
            return {**{k:v for k,v in data.items() if k not in ('transport','_codex_home')},**conn,'task_origin':'local','via_proxy':False}
        if row['client']=='kimi':
            conn,fingerprint,unsupported=self.kimi_connection(self.sources[identifier][1])
            if fingerprint!=row['configuration_id'] or unsupported: raise ValueError('client_configuration_changed')
            # Kimi provider base_url is an SDK base, which may end in /v3 or
            # another provider path. Preserve it instead of inserting /v1.
            suffix={'openai-chat':'/chat/completions','openai-responses':'/responses','anthropic-messages':'/messages'}[conn['protocol']]
            conn['base_url']=conn['base_url'].rstrip('/')
            if not conn['base_url'].endswith(suffix):conn['base_url']+=suffix
            endpoint_url(conn['base_url'],conn['protocol'])
            return {**{k:v for k,v in data.items() if k not in ('transport','_codex_home')},**conn,'task_origin':'local','via_proxy':False}
        client,reader=self.reader(identifier)
        if row.get('transport')=='codex-account':
            return {**data,'transport':'codex-account','_codex_home':str(self.sources[identifier][1].parent),
                    'api_key':'','base_url':OFFICIAL_BASE,'model':row['model'],'protocol':'openai-responses',
                    'auth_scheme':'native','task_origin':'local','via_proxy':False,'input_price':None,'output_price':None}
        conn=reader.prepare(client,configuration_id=row['configuration_id'])
        if reader.configuration_id(client)!=row['configuration_id']:
            raise ValueError('client_configuration_changed')
        return {**{k:v for k,v in data.items() if k not in ('transport','_codex_home')},**conn,'task_origin':'local','via_proxy':False}

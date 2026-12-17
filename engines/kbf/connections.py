"""Loopback API relay and field-level configuration takeover/recovery."""
import copy
import hashlib
import ctypes
import json
import os
import re
import secrets
import threading
import time
import socket
import math
from collections import deque
from datetime import datetime, timezone
from collections.abc import Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import requests
from transport_pool import SessionPool, transport_key
import tomlkit
from urllib3.exceptions import HTTPError as UpstreamStreamError


def config_text(value):
    """Config fields must be literals. Never use an unresolved variable as a key."""
    if value is None:return ''
    if not isinstance(value,str):raise ValueError('invalid_configuration')
    value=value.strip()
    if value.startswith(('$','env:','{{')):return ''
    return value


def validate_base(base):
    if not isinstance(base,str) or any(c.isspace() for c in base) or '\\' in base:
        raise ValueError('invalid_endpoint')
    try:
        parsed = urlsplit(base)
        port = parsed.port
    except ValueError as exc:
        raise ValueError('invalid_endpoint') from exc
    if (parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or '?' in base or '#' in base or port == 0):
        raise ValueError('invalid_endpoint')
    return parsed


def endpoint_url(base, protocol):
    parsed = validate_base(base)
    if parsed.scheme == 'http' and parsed.hostname not in ('localhost', '127.0.0.1', '::1'):
        raise ValueError('https_required')
    suffix = {'openai-chat': '/chat/completions', 'openai-responses': '/responses',
              'anthropic-messages': '/messages'}.get(protocol)
    if suffix is None:
        raise ValueError('unsupported_protocol')
    base = base.rstrip('/')
    # A pasted Base URL owns its version and prefix. Only supply the operation.
    path = parsed.path.rstrip('/')
    if path.endswith(suffix):
        return base
    if path.endswith(('/chat/completions', '/responses', '/messages')):
        raise ValueError('protocol_path_mismatch')
    return base + suffix


def claude_code_endpoint(base):
    """Claude Code's ANTHROPIC_BASE_URL is an SDK root, unlike a manual API URL."""
    url = endpoint_url(base, 'anthropic-messages')
    path = urlsplit(base).path.rstrip('/')
    if path.endswith('/messages') or re.search(r'/v[0-9][\w.-]*$', path):
        return url
    return base.rstrip('/') + '/v1/messages'


class Relay:
    def __init__(self, config):
        self.config = config
        self.token = secrets.token_urlsafe(32)
        self.sessions = SessionPool()
        self.client_token = config['api_key'] if config.get('preserve_client_auth') else self.token
        self.count = 0
        self.last_status = None
        self.events = deque(maxlen=100)
        self.last_ordinary = None
        self.lock = threading.RLock()
        self.started = time.monotonic()
        relay = self
        destination = endpoint_url(config['base_url'], config['protocol'])

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *_):
                pass

            def do_POST(self):
                if not any(self.headers.get('Authorization') == 'Bearer ' + token or self.headers.get('x-api-key') == token for token in (relay.token, relay.client_token)):
                    self.send_error(401)
                    return
                # Forward the original JSON bytes. Never persist ordinary prompts or responses.
                path = self.path.split('?')[0]
                allowed = {'openai-responses':('/v1/responses','/v1/responses/compact'),
                           'openai-chat':('/v1/chat/completions',),'anthropic-messages':('/v1/messages','/v1/messages/count_tokens')}[config['protocol']]
                if path not in allowed:
                    self.send_error(404)
                    return
                try:
                    response_started=False
                    length = int(self.headers.get('Content-Length', 0))
                    if not 0 < length <= 32_000_000:
                        self.send_error(413)
                        return
                    body = self.rfile.read(length)
                    payload=json.loads(body)
                    if not isinstance(payload,dict):raise ValueError('invalid_input')
                    event={'id':secrets.token_hex(6),'created':datetime.now(timezone.utc).isoformat(),
                        'path':path,'model':str(payload.get('model','unknown'))[:160],
                        'kind':'probe' if self.headers.get('X-ModelMonitor-Probe')=='1' else 'ordinary',
                        'status':'running','state':'running','parameters':{k:payload[k] for k in ('stream','temperature','max_tokens','max_output_tokens') if type(payload.get(k)) in (int,float,bool) and math.isfinite(payload[k])}}
                    with relay.lock:
                        relay.count+=1
                        relay.events.append(event)
                        if event['kind'] == 'ordinary' and path in ('/v1/responses', '/v1/messages', '/v1/chat/completions'):
                            relay.last_ordinary = event
                    headers = {k: v for k, v in self.headers.items()
                               if k.lower() in ('content-type', 'anthropic-version', 'anthropic-beta', 'openai-beta', 'accept', 'user-agent', 'x-app')}
                    if config['protocol'] == 'anthropic-messages':
                        if config.get('auth_scheme') == 'bearer':
                            headers['Authorization'] = 'Bearer ' + config['api_key']
                        else:
                            headers['x-api-key'] = config['api_key']
                        headers.setdefault('anthropic-version', '2023-06-01')
                    else:
                        headers['Authorization'] = 'Bearer ' + config['api_key']
                    extra = '/compact' if path.endswith('/compact') else '/count_tokens' if path.endswith('/count_tokens') else ''
                    query = '?' + self.path.split('?', 1)[1] if '?' in self.path else ''
                    key = transport_key(config['protocol'], destination, headers)
                    with relay.sessions.borrow(key) as (session, reused), \
                            session.post(destination + extra + query, headers=headers, data=body, stream=True,
                                       timeout=(10, 120), allow_redirects=False) as response:
                        relay.last_status = response.status_code
                        event['status']=response.status_code
                        event['state']='forwarding'
                        self.send_response(response.status_code)
                        self.send_header('Content-Type', response.headers.get('Content-Type', 'application/json'))
                        self.send_header('Connection', 'close')
                        self.end_headers()
                        response_started=True
                        # read1 returns currently available data without waiting to fill
                        # a buffer or reach EOF (also for non-chunked SSE responses).
                        while True:
                            chunk = response.raw.read1(64 * 1024, decode_content=True)
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            self.wfile.flush()
                        event['state']='complete'
                except (requests.RequestException, UpstreamStreamError, OSError, ValueError):
                    if 'event' in locals():event.update(status='connection_failed',state='connection_failed')
                    try:
                        if not response_started:self.send_error(502)
                    except OSError:pass
                    self.close_connection = True
                self.close_connection = True

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_port
        self.base = f'http://127.0.0.1:{self.port}'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.sessions.close()

    def observations(self):
        with self.lock:
            return [dict(e) for e in reversed(self.events)]


def dpapi(data, decrypt=False):
    if os.name != 'nt':
        raise ValueError('windows_required')

    class Blob(ctypes.Structure):
        _fields_ = [('size', ctypes.c_ulong), ('data', ctypes.POINTER(ctypes.c_ubyte))]

    buf = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
    output = Blob()
    crypt = ctypes.windll.crypt32
    if decrypt:
        ok = crypt.CryptUnprotectData(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(output))
    else:
        ok = crypt.CryptProtectData(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(output))
    if not ok:
        raise ValueError('credential_storage_unavailable')
    try:
        return ctypes.string_at(output.data, output.size)
    finally:
        ctypes.windll.kernel32.LocalFree(output.data)


def read_path(data, path):
    for key in path:
        if not isinstance(data, Mapping) or key not in data:
            return {'exists': False}
        data = data[key]
    return {'exists': True, 'value': copy.deepcopy(data)}


def write_path(data, path, value):
    for key in path[:-1]:
        if key not in data:
            data[key] = {}
        data = data[key]
    if value['exists']:
        data[path[-1]] = copy.deepcopy(value['value'])
    else:
        data.pop(path[-1], None)


class Recovery:
    def __init__(self, root, home=None, codec=dpapi):
        self.file = Path(root) / 'recovery.enc'
        self.home = Path(home or Path.home())
        self.explicit_home = home is not None
        self.route_file = Path(root) / 'recovery-route.json'
        self.codec = codec

    def paths(self):
        def folder(override, default):
            value=None if self.explicit_home else os.environ.get(override)
            return Path(os.path.expanduser(value)) if value else self.home/default
        return {'codex':folder('CODEX_HOME','.codex')/'config.toml',
                'claude':folder('CLAUDE_CONFIG_DIR','.claude')/'settings.json'}

    def snapshot(self, client):
        # Parse and fingerprint the same bytes. This also avoids inspecting
        # unrelated clients while estimating or starting a local task.
        path=self.paths()[client]
        text=path.read_text('utf-8') if path.exists() else ''
        data=tomlkit.parse(text) if client=='codex' else json.loads(text or '{}')
        connection=self._connection(client,data)
        fingerprint=hashlib.sha256((text+'\0'+connection['api_key']).encode()).hexdigest()
        return path,data,connection,fingerprint

    def load(self, client):
        path = self.paths()[client]
        text = path.read_text('utf-8') if path.exists() else ''
        return path, (tomlkit.parse(text) if client == 'codex' else json.loads(text or '{}'))

    def save(self, path, data, client):
        path.parent.mkdir(parents=True, exist_ok=True)
        text = tomlkit.dumps(data) if client == 'codex' else json.dumps(data, ensure_ascii=False, indent=2)
        temp = path.with_name(path.name + '.modelmonitor-tmp')
        with temp.open('w', encoding='utf-8', newline='') as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)

    def journal(self):
        if self.route_file.exists():
            record=json.loads(self.route_file.read_text('utf-8'))
            # Non-secret recovery can only own the upstream address, never authentication.
            if record.get('client') != 'claude' or len(record.get('changes',[])) != 1 or record['changes'][0]['path'] != ['env','ANTHROPIC_BASE_URL']:
                raise ValueError('invalid_configuration')
            return record
        return json.loads(self.codec(self.file.read_bytes(), True)) if self.file.exists() else None

    def inspect(self):
        rows = []
        for client in self.paths():
            try:
                path, data, connection, fingerprint = self.snapshot(client)
                base, key, protocol = (connection[k] for k in ('base_url', 'api_key', 'protocol'))
                local = urlsplit(base).hostname in ('localhost', '127.0.0.1', '::1')
                missing = [k for k in ('base_url','model','api_key') if not connection[k]]
                if local:
                    missing = list(dict.fromkeys(['base_url','api_key',*missing]))
                config = data.get('model_providers', {}).get(data.get('model_provider','openai'), {}) if client=='codex' else {}
                # Never send discovered credentials to the renderer.
                rows.append({'client': client, 'exists': path.exists(), 'base_url': base,
                             'model': connection['model'], 'protocol': protocol, 'credential_available': bool(key),
                             'local_original':local, 'missing':missing, 'configuration_id':fingerprint,
                             'supported':config.get('wire_api','responses')=='responses'})
            except (ValueError, OSError, TypeError, AttributeError, OverflowError, RecursionError, tomlkit.exceptions.TOMLKitError):
                rows.append({'client': client, 'error': 'invalid_configuration'})
        journal = self.journal()
        intact = False
        if journal:
            try:
                _, current = self.load(journal['client'])
                intact = all(read_path(current,c['path'])==c['after'] for c in journal['changes'])
            except (ValueError, OSError, TypeError, AttributeError, RecursionError, tomlkit.exceptions.TOMLKitError):
                pass
        return {'clients': rows, 'recovery_pending': bool(journal),
                'pending_client': journal['client'] if journal else None,
                'original_connection':journal.get('original_connection') if journal else None,
                'configuration_intact':intact}

    @staticmethod
    def availability(base):
        parsed=urlsplit(base or '')
        if not parsed.hostname:
            return {'state':'unknown','model_request_sent':False}
        if parsed.hostname not in ('localhost','127.0.0.1','::1'):
            return {'state':'not_checked','model_request_sent':False}
        try:
            with socket.create_connection((parsed.hostname,parsed.port or (443 if parsed.scheme=='https' else 80)),timeout=.5):
                return {'state':'reachable','model_request_sent':False}
        except OSError:
            return {'state':'unreachable','model_request_sent':False}

    def connection(self, client):
        """Private configuration reader. Credentials never enter public inspection."""
        if client not in self.paths():
            raise ValueError('unsupported_client')
        return self.snapshot(client)[2]

    def _connection(self, client, data):
        auth_scheme = 'bearer'
        model_source = None
        if client == 'codex':
            provider = data.get('model_provider', 'openai')
            config = data.get('model_providers', {}).get(provider, {})
            base = config.get('base_url',data.get('openai_base_url','https://api.openai.com/v1') if provider=='openai' else '')
            key = config.get('experimental_bearer_token') or os.environ.get(config.get('env_key', ''), '')
            auth_file = self.paths()['codex'].with_name('auth.json')
            if not key and provider=='openai' and base=='https://api.openai.com/v1' and auth_file.exists():
                key = json.loads(auth_file.read_text('utf-8')).get('OPENAI_API_KEY', '')
            model = data.get('model', '')
            protocol = 'openai-responses'
        elif client == 'claude':
            env = data.get('env', {})
            base = env.get('ANTHROPIC_BASE_URL', 'https://api.anthropic.com')
            bearer=config_text(env.get('ANTHROPIC_AUTH_TOKEN'))
            key = bearer or env.get('ANTHROPIC_API_KEY', '')
            auth_scheme = 'bearer' if bearer else 'x-api-key'
            model = config_text(env.get('ANTHROPIC_MODEL')) or config_text(data.get('model'))
            # A sole allowed model is unambiguous for this test. Multiple allowed
            # models do not establish which model the client currently uses.
            available = data.get('availableModels')
            if not model and isinstance(available, list) and len(available) == 1 and isinstance(available[0], str) and available[0].strip():
                model = available[0].strip()
                model_source = 'single_available_model'
            # Resolve explicit Claude aliases without guessing the upstream model.
            model = env.get('ANTHROPIC_DEFAULT_' + str(model).upper() + '_MODEL', model)
            protocol = 'anthropic-messages'
        else:
            raise ValueError('unsupported_client')
        base,model,key=map(config_text,(base,model,key))
        if base:validate_base(base)
        return {'name': client, 'base_url': base, 'model': model, 'protocol': protocol, 'api_key': key, 'auth_scheme': auth_scheme, **({'model_source': model_source} if model_source else {})}

    def configuration_id(self, client):
        return self.snapshot(client)[3]

    def prepare(self, client, overrides=None, configuration_id=None):
        if self.journal():
            raise ValueError('recovery_pending')
        if client not in self.paths():
            raise ValueError('unsupported_client')
        if configuration_id and configuration_id != self.configuration_id(client):
            raise ValueError('client_configuration_changed')
        original = self.connection(client)
        public = next(c for c in self.inspect()['clients'] if c['client']==client)
        if public.get('supported') is False:
            raise ValueError('unsupported_protocol')
        overrides = overrides or {}
        connection = dict(original)
        for k in ('base_url','model','api_key','protocol','auth_scheme'):
            if overrides.get(k):
                connection[k] = str(overrides[k]).strip()
        if connection['auth_scheme'] not in ('bearer', 'x-api-key'):
            raise ValueError('invalid_input')
        # A selected saved connection without auth metadata uses the legacy API-key default.
        if overrides.get('protocol') and not overrides.get('auth_scheme'):
            connection['auth_scheme'] = 'x-api-key' if connection['protocol'] == 'anthropic-messages' else 'bearer'
        # An old key is never silently sent to a newly entered upstream address,
        # and a local relay's placeholder key is never treated as an upstream key.
        if not overrides.get('api_key') and (public.get('local_original') or
                connection['base_url'].rstrip('/') != original['base_url'].rstrip('/')):
            connection['api_key'] = ''
        if not connection['api_key'] or not connection['model'] or not connection['base_url']:
            raise ValueError('connection_required')
        if connection['protocol'] != {'codex':'openai-responses','claude':'anthropic-messages'}[client]:
            raise ValueError('unsupported_protocol')
        endpoint_url(connection['base_url'], connection['protocol'])
        connection['preserve_client_auth'] = (client == 'claude' and bool(original.get('api_key'))
            and all(connection.get(k)==original.get(k) for k in ('base_url','model','api_key','protocol','auth_scheme')))
        if client == 'claude' and not overrides.get('protocol'):
            # A selected saved API connection already has its own URL semantics.
            connection['base_url'] = claude_code_endpoint(connection['base_url'])
        return connection

    def discover(self, client):
        """Legacy complete-config reuse. Local relays need explicit supplementation."""
        original = self.connection(client)
        if urlsplit(original['base_url']).hostname in ('localhost','127.0.0.1','::1'):
            raise ValueError('connection_required')
        return self.prepare(client)

    def takeover(self, client, relay, configuration_id=None):
        if self.journal():
            raise ValueError('recovery_pending')
        if client not in self.paths():
            raise ValueError('unsupported_client')
        if relay.config['protocol'] != {'codex':'openai-responses','claude':'anthropic-messages'}[client]:
            raise ValueError('unsupported_protocol')
        if configuration_id and configuration_id != self.configuration_id(client):
            raise ValueError('client_configuration_changed')
        path, data = self.load(client)
        original=next(c for c in self.inspect()['clients'] if c['client']==client)
        if client == 'codex':
            fields = [(('model_provider',), 'modelmonitor'),
                      (('model_providers', 'modelmonitor'), {'name': 'ModelMonitor',
                       'base_url': relay.base + '/v1', 'wire_api': 'responses',
                       'experimental_bearer_token': relay.token, 'supports_websockets': False,
                       'requires_openai_auth': False})]
            if relay.config.get('model'):
                fields.append((('model',),relay.config['model']))
        else:
            fields = [(('env', 'ANTHROPIC_BASE_URL'), relay.base),
                      (('env', 'ANTHROPIC_AUTH_TOKEN'), relay.token),
                      (('env', 'ANTHROPIC_API_KEY'), relay.token)]
            if relay.config.get('model'):
                fields.append((('env','ANTHROPIC_MODEL'),relay.config['model']))
        if client == 'claude' and relay.config.get('preserve_client_auth'):
            current=self.connection(client)
            if any(current.get(k)!=relay.config.get(k) for k in ('model','api_key','protocol','auth_scheme')):
                raise ValueError('client_configuration_changed')
            fields = [(('env', 'ANTHROPIC_BASE_URL'), relay.base)]
        changes = [{'path': list(keys), 'before': read_path(data, keys), 'after': {'exists': True, 'value': value}}
                   for keys, value in fields]
        journal = {'client': client, 'changes': changes,'original_connection':original,
                   'started':datetime.now(timezone.utc).isoformat()}
        # Durable encrypted journal MUST precede the first configuration write.
        route_only = client == 'claude' and relay.config.get('preserve_client_auth')
        encrypted = json.dumps(journal).encode() if route_only else self.codec(json.dumps(journal).encode())
        journal_file = self.route_file if route_only else self.file
        with os.fdopen(os.open(journal_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'wb') as stream:
            stream.write(encrypted)
            stream.flush()
            os.fsync(stream.fileno())
        for change in changes:
            write_path(data, change['path'], change['after'])
        self.save(path, data, client)
        return {'configured': True, 'client': client}

    def restore(self, preserve_external=False):
        journal = self.journal()
        if not journal:
            return {'restored': True, 'connection_verified': False}
        client = journal['client']
        path, data = self.load(client)
        conflicts = [c['path'] for c in journal['changes']
                     if read_path(data, c['path']) not in (c['after'], c['before'])]
        if conflicts and not preserve_external:
            return {'restored': False, 'conflicts': conflicts, 'connection_verified': False}
        for change in reversed(journal['changes']):
            if change['path'] not in conflicts:
                write_path(data, change['path'], change['before'])
        self.save(path, data, client)
        (self.route_file if self.route_file.exists() else self.file).unlink()
        inspection=next(c for c in self.inspect()['clients'] if c['client']==client)
        return {'restored': True, 'connection_verified': False, 'external_changes_preserved': bool(conflicts),
                'availability':self.availability(inspection.get('base_url'))}

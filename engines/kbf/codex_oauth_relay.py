"""Turn-gated Codex official-auth relay for isolated account tests.

Credentials stay on incoming requests. Destination is fixed to the official service.
No CC Switch coordination, WebSocket support, or automatic credential storage.
"""
import json
import secrets
import threading
import time
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from transport_pool import SessionPool, transport_key

OFFICIAL_BASE = 'https://chatgpt.com/backend-api/codex'
MAX_BODY = 16 * 1024 * 1024
HOP_HEADERS = {'host', 'connection', 'proxy-connection', 'keep-alive', 'transfer-encoding',
               'te', 'trailer', 'upgrade', 'content-length', 'proxy-authorization', 'cookie',
               'x-api-key', 'accept-encoding', 'x-mm-turn'}

class CodexOAuthRelay:
    def __init__(self, *, request_limit=1, mock_upstream=None, admit=None, persistent=False):
        if mock_upstream:
            parsed = urlsplit(mock_upstream)
            if parsed.scheme != 'http' or parsed.hostname != '127.0.0.1' or parsed.username or parsed.query or parsed.fragment:
                raise ValueError('Only a loopback mock is allowed')
        self.upstream = mock_upstream or OFFICIAL_BASE
        self.request_limit = request_limit
        self.persistent = persistent
        self.turn = None
        self.admit = admit
        self.sessions = SessionPool()
        self.catalog_lock = threading.Lock()
        self.catalog = None
        self.events = []
        self.posts = 0
        self.post_finished = threading.Event()
        self.lock = threading.Lock()
        self.prefix = '/' + secrets.token_urlsafe(24)
        relay = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'
            def setup(self):
                super().setup()
                self.connection.settimeout(120)
            def log_message(self, *_): pass
            def deny(self, status):
                self.send_response(status)
                self.send_header('Content-Length', '0')
                self.send_header('Connection', 'close')
                self.end_headers()
                self.close_connection = True
            def do_GET(self): self.forward()
            def do_POST(self): self.forward()
            def forward(self):
                parsed = urlsplit(self.path)
                route = parsed.path.removeprefix(relay.prefix)
                if parsed.path != relay.prefix + route or route not in ('/responses', '/models'):
                    return self.deny(404)
                if self.headers.get('Upgrade'):
                    return self.deny(426)
                if (self.command, route) not in (('POST', '/responses'), ('GET', '/models')):
                    return self.deny(405)
                auth = self.headers.get('Authorization', '')
                if not auth.startswith('Bearer ') or len(auth.split()) != 2 or 'PROXY_MANAGED' in auth:
                    return self.deny(401)
                if self.headers.get('Transfer-Encoding'):
                    return self.deny(411)
                try:
                    length = int(self.headers.get('Content-Length', '0'))
                except ValueError:
                    return self.deny(400)
                if length < 0 or length > MAX_BODY or (self.command == 'POST' and length == 0):
                    return self.deny(413)
                with relay.lock:
                    if self.command == 'POST':
                        if relay.persistent and (not relay.turn or self.headers.get('x-mm-turn') != relay.turn):
                            return self.deny(403)
                        turn = relay.turn
                        finished = relay.post_finished
                        if relay.posts >= relay.request_limit:
                            return self.deny(429)
                        relay.posts += 1
                    elif len(relay.events) >= 8:
                        return self.deny(429)
                    event = {'method': self.command, 'path': route, 'status': 'started',
                             'bearer_present': True, 'account_header_present': bool(self.headers.get('chatgpt-account-id')),
                             'request_bytes': length, 'response_bytes': 0}
                    relay.events.append(event)
                started = time.monotonic()
                response_started = False
                try:
                    body = self.rfile.read(length) if length else None
                    if length and len(body) != length: raise ValueError('truncated body')
                    if self.command == 'POST':
                        # Recheck after reading the body; a cancelled turn may have ended.
                        with relay.lock:
                            if relay.persistent and (not turn or turn != relay.turn):
                                event['status'] = 'expired'
                                return self.deny(403)
                            if relay.admit and not relay.admit(body):
                                event['status']='budget_or_cancelled'
                                return self.deny(429)
                    hop = HOP_HEADERS | {x.strip().lower() for x in self.headers.get('Connection', '').split(',')}
                    headers = {k: v for k, v in self.headers.items() if k.lower() not in hop}
                    headers['Accept-Encoding'] = 'identity'
                    url = relay.upstream + route + ('?' + parsed.query if parsed.query else '')
                    catalog = relay.persistent and self.command == 'GET'
                    # Serialize duplicate startup catalog lookups, never model traffic.
                    key = transport_key('codex', relay.upstream, headers)
                    with relay.catalog_lock if catalog else nullcontext():
                        if catalog and relay.catalog:
                            cached_key, expires, mime, content = relay.catalog
                            if (key, url) == cached_key and time.monotonic() < expires:
                                event.update(status=200, content_type=mime, catalog_cache_hit=True)
                                self.send_response(200)
                                self.send_header('Content-Type', mime)
                                self.send_header('Content-Length', str(len(content)))
                                self.end_headers()
                                response_started = True
                                self.wfile.write(content)
                                event.update(complete=True, response_bytes=len(content))
                                return
                        with relay.sessions.borrow(key) as (session, reused), \
                                session.request(self.command, url, headers=headers, data=body,
                                                stream=True, timeout=(15, 90), allow_redirects=False) as response:
                            event['session_reused'] = reused
                            event['status'] = response.status_code
                            mime = response.headers.get('Content-Type', 'application/json')
                            event['content_type'] = mime.split(';')[0]
                            self.send_response(response.status_code)
                            self.send_header('Content-Type', mime)
                            self.send_header('Connection', 'close')
                            self.end_headers()
                            response_started = True
                            content = bytearray() if catalog and response.status_code == 200 else None
                            while chunk := response.raw.read1(65536, decode_content=True):
                                if not event['response_bytes']: event['first_byte_seconds'] = round(time.monotonic()-started, 3)
                                self.wfile.write(chunk)
                                self.wfile.flush()
                                event['response_bytes'] += len(chunk)
                                if content is not None:
                                    if event['response_bytes'] <= 4 * 1024 * 1024:
                                        content.extend(chunk)
                                    else:
                                        content = None
                            event['complete'] = True
                            if content:
                                try:
                                    data = json.loads(content)
                                except (ValueError, RecursionError):
                                    data = None
                                if isinstance(data, dict) and isinstance(data.get('models'), list):
                                    relay.catalog = ((key, url), time.monotonic()+300, mime, bytes(content))
                except Exception as exc:
                    # Exception messages can include request URLs; never persist them.
                    event['error_type'] = type(exc).__name__
                    if not response_started: self.deny(502)
                finally:
                    event['elapsed_seconds'] = round(time.monotonic()-started, 3)
                    if self.command == 'POST':
                        finished.set()
                    self.close_connection = True
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.base_url = f'http://127.0.0.1:{self.server.server_port}' + self.prefix
        threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval':0.05}, daemon=True).start()
    def begin_turn(self, nonce, admit):
        with self.lock:
            if not self.persistent or self.turn or not nonce:
                raise RuntimeError('invalid_turn')
            self.turn, self.admit, self.posts = nonce, admit, 0
            self.post_finished = threading.Event()

    def end_turn(self):
        with self.lock:
            self.turn, self.admit = None, None
            events, self.events = self.events, []
            return events

    def close(self):
        self.end_turn()
        self.sessions.close()
        self.server.shutdown()
        self.server.server_close()

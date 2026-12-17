"""One private Codex process, with a new ephemeral thread and POST gate per batch."""
import json
import os
import queue
import secrets
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from codex_account import child_env, launch_options, toml
from codex_oauth_relay import CodexOAuthRelay
from task_control import TaskStop


class UnsupportedWorker(Exception):
    """The CLI cannot start an isolated thread. No model request was admitted."""


class NativeWorker:
    def __init__(self, cli, version, home, model, mock_upstream, system):
        self.version, self.model = version, model
        self.relay = self.proc = None
        self.inbox = queue.Queue(maxsize=256)
        self.dead = threading.Event()
        self.serial = 0
        self.scratch = tempfile.TemporaryDirectory(prefix='modelmonitor-codex-')
        try:
            folder = Path(self.scratch.name)
            self.work = folder/'work'
            self.work.mkdir()
            # app-server does not offer exec's --ignore-user-config. Isolate settings,
            # instructions and plugins, leaving auth management with the installed CLI.
            private = folder/'home'/'.codex'
            private.mkdir(parents=True)
            self.login = private/'auth.json'
            self.login.symlink_to(Path(home).absolute()/'auth.json')
            self.relay = CodexOAuthRelay(persistent=True, mock_upstream=mock_upstream)
            options = launch_options(self.relay, folder, system)
            # Allow only our model and catalog routes; optional app services do not
            # belong to a measurement and can otherwise delay each fresh thread.
            options.update(chatgpt_base_url=self.relay.base_url, check_for_update_on_startup=False)
            self.provider = options['model_providers.modelmonitor_account']
            self.instructions = (folder/'instructions.txt').read_text()
            command = [cli, 'app-server', '--listen', 'stdio://']
            for k, v in options.items():
                command += ['-c', k+'='+toml(v)]
            env = child_env(cli, private, mock_upstream)
            env.update(HOME=str(private.parent), USERPROFILE=str(private.parent),
                       XDG_CONFIG_HOME=str(private.parent/'.config'))
            self.proc = subprocess.Popen(command, cwd=self.work, env=env, stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                         start_new_session=os.name != 'nt')
            threading.Thread(target=self._reader, daemon=True).start()
        except BaseException:
            self.close()
            raise

    def _reader(self):
        # Ignore streaming deltas; only completed messages are used for scoring.
        wanted = {'turn/completed', 'thread/tokenUsage/updated', 'item/started', 'item/completed'}
        try:
            for line in self.proc.stdout:
                msg = json.loads(line)
                if 'id' in msg or msg.get('method') in wanted:
                    self.inbox.put_nowait(msg)
        except (OSError, ValueError, TypeError, AttributeError, queue.Full):
            pass
        finally:
            self.dead.set()

    def _send(self, message):
        self.proc.stdin.write(json.dumps(message, ensure_ascii=False).encode() + b'\n')
        self.proc.stdin.flush()

    def _next(self, deadline, cancel):
        while True:
            if cancel.is_set():
                raise TaskStop('cancelled')
            if time.monotonic() >= deadline or self.dead.is_set() and self.inbox.empty():
                raise ValueError('connection_failed')
            try:
                msg = self.inbox.get(timeout=.1)
            except queue.Empty:
                continue
            if 'method' in msg and 'id' in msg:
                # No permission, user-input, integration or credential requests.
                self._send({'id': msg['id'], 'error': {'code': -32601, 'message': 'Unavailable'}})
                raise ValueError('codex_tools_used')
            return msg

    def _call(self, method, params, cancel, timeout=10, pending=None):
        self.serial += 1
        self._send({'id': self.serial, 'method': method, 'params': params})
        deadline = time.monotonic() + timeout
        while True:
            msg = self._next(deadline, cancel)
            if msg.get('id') == self.serial:
                if not isinstance(msg.get('result'), dict):
                    raise ValueError('protocol_incompatible')
                return msg['result']
            if pending is not None:
                if len(pending) >= 128:
                    raise ValueError('protocol_incompatible')
                pending.append(msg)

    def _thread(self, nonce, cancel):
        if not self.serial:
            self._call('initialize', {'clientInfo': {'name': 'modelmonitor', 'version': '0.0.6'}}, cancel)
            self._send({'method': 'initialized', 'params': {}})
        info = self._call('thread/start', {
            'model': self.model, 'modelProvider': 'modelmonitor_account', 'ephemeral': True,
            'approvalPolicy': 'never', 'sandbox': 'read-only', 'cwd': str(self.work),
            'baseInstructions': self.instructions,
            'config': {'model_providers.modelmonitor_account':
                       dict(self.provider, http_headers={'x-mm-turn': nonce})},
        }, cancel, timeout=30)
        thread = info.get('thread') or {}
        if (not thread.get('id') or thread.get('ephemeral') is not True or thread.get('path')
                or info.get('modelProvider') != 'modelmonitor_account' or info.get('model') != self.model):
            raise UnsupportedWorker()
        return thread['id']

    def _answer(self, tid, text, usage, reported, probe_count):
        pending = []
        result = self._call('turn/start', {'threadId': tid, 'effort': 'low',
                            'input': [{'type': 'text', 'text': text}]}, usage.cancel, pending=pending)
        turn = result['turn']['id']
        answers = []
        deadline = time.monotonic() + (300 if probe_count > 10 else 150)
        while True:
            msg = pending.pop(0) if pending else self._next(deadline, usage.cancel)
            method, params = msg.get('method'), msg.get('params', {})
            if params.get('threadId') != tid:
                continue
            if method == 'turn/completed':
                if params['turn']['id'] != turn:
                    continue
                if params['turn']['status'] != 'completed' or not answers:
                    raise ValueError('upstream_error')
                return '\n'.join(answers)
            if params.get('turnId') != turn:
                continue
            if method == 'thread/tokenUsage/updated':
                last = params['tokenUsage']['last']
                reported.update(input_tokens=last['inputTokens'], output_tokens=last['outputTokens'],
                                total_tokens=last['totalTokens'])
            elif method in ('item/started', 'item/completed'):
                item = params['item']
                if item['type'] not in ('agentMessage', 'userMessage', 'reasoning', 'error'):
                    raise ValueError('codex_tools_used')
                if method == 'item/completed' and item['type'] == 'agentMessage':
                    answers.append(item['text'])

    def run(self, text, usage, progress, count, batch, reused):
        log = getattr(usage, 'diagnostics', None)
        stage = usage.stage
        started = time.perf_counter()
        nonce = secrets.token_urlsafe(24)
        admission = stopped = None
        reported = {}

        def admit(body):
            nonlocal admission, stopped
            try:
                usage.stage = stage
                admission = usage.admit({'native_request': body.decode('utf-8', errors='replace'),
                                         'max_output_tokens': max(2000, 80*count)})
                if log:
                    log.emit('native_model_start', phase=stage, batch=batch, request=admission.request,
                             setup_ms=round((time.perf_counter()-started)*1000, 2), worker_reused=reused)
                progress(stage)
                return True
            except TaskStop as exc:
                stopped = exc
                return False

        try:
            try:
                tid = self._thread(nonce, usage.cancel)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                if str(exc) == 'codex_tools_used':
                    raise
                raise UnsupportedWorker() from exc
            # A legacy CLI may reject thread/start. Only open the gate after it
            # confirmed a fresh, ephemeral thread on the expected provider.
            self.relay.begin_turn(nonce, admit)
            try:
                answer = self._answer(tid, text, usage, reported, count)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                if stopped:
                    raise stopped
                if str(exc) == 'codex_tools_used':
                    raise
                if not admission and str(exc) == 'protocol_incompatible' and not self.relay.posts:
                    raise UnsupportedWorker() from exc
                self._check_http()
                if admission is not None:
                    # A completed POST must not be replayed when only IPC parsing failed.
                    raise TaskStop('upstream_error') from exc
                raise ValueError('connection_failed') from exc
            if stopped:
                raise stopped
            self._check_http()
            if not admission:
                raise ValueError('upstream_error')
            try:
                self._call('thread/unsubscribe', {'threadId': tid}, usage.cancel, timeout=2)
            except (OSError, ValueError):
                self.dead.set()  # Keep this answer. Replace the worker before the next batch.
            return answer, {'cli_version': self.version, 'model_requests': 1, 'status': 200,
                            'worker_reused': reused,
                            'catalog_requests': sum(e['method']=='GET' and not e.get('catalog_cache_hit')
                                                    for e in self.relay.events)}
        finally:
            events = self.relay.end_turn()
            if admission is not None:
                usage.record({'usage': reported}, admission=admission)
                if log:
                    log.emit('native_usage_settled', phase=stage, batch=batch, request=admission.request,
                             complete=bool(reported))
            if log:
                for e in events:
                    log.emit('native_catalog_hit' if e.get('catalog_cache_hit') else 'native_http_end',
                             phase=stage, batch=batch, method=e['method'], status=e['status'],
                             session_reused=e.get('session_reused'), complete=e.get('complete', False),
                             error_type=e.get('error_type'), elapsed_ms=round(e.get('elapsed_seconds',0)*1000,2),
                             first_byte_ms=round(e['first_byte_seconds']*1000,2) if 'first_byte_seconds' in e else None)
                log.emit('native_session_end', phase=stage, batch=batch, worker_reused=reused,
                         cli_ms=round((time.perf_counter()-started)*1000, 2))

    def _check_http(self):
        events = self.relay.events
        if any(e['status'] in (401, 403) for e in events):
            raise ValueError('authentication_failed')
        if any(e['status']==429 for e in events):
            raise ValueError('rate_limited')
        posts = [e for e in events if e['method']=='POST']
        if any(e['status'] in (400, 404, 422) for e in posts):
            raise ValueError('protocol_incompatible')
        if len(posts) != 1 or posts[0]['status'] != 200:
            raise ValueError('upstream_error')
        if not posts[0].get('complete'):
            # The CLI can publish turn/completed before the relay reaches SSE EOF.
            # Never send a second prompt to recover a late transport close.
            self.relay.post_finished.wait(timeout=1)
            if not posts[0].get('complete'):
                raise TaskStop('connection_failed')

    def close(self):
        self.dead.set()
        if self.proc:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            try:
                self.proc.wait(timeout=.65)
            except subprocess.TimeoutExpired:
                try:
                    if os.name == 'nt':
                        self.proc.kill()
                    else:
                        os.killpg(self.proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                self.proc.wait()
            self.proc.stdout.close()
        if self.relay:
            self.relay.close()
        self.scratch.cleanup()


class NativePool:
    """One serial worker per engine. The only cross-task lease is a successful preflight."""
    def __init__(self, ttl=120):
        self.lock = threading.Lock()
        self.ttl = ttl
        self.timer = self.worker = self.key = self.legacy = None
        self.closed = False

    def _discard(self):
        if self.timer:
            self.timer.cancel()
            self.timer = None
        if self.worker:
            worker, self.worker, self.key = self.worker, None, None
            try:
                worker.close()
            except OSError:
                # A cleanup error must not replace a settled answer or hold the task lock.
                pass

    def _expire(self):
        with self.lock:
            if threading.current_thread() is self.timer:
                self._discard()

    def finish(self, keep=False):
        with self.lock:
            if keep and self.worker and not self.worker.dead.is_set():
                if self.timer:
                    self.timer.cancel()
                self.timer = threading.Timer(self.ttl, self._expire)
                self.timer.daemon = True
                self.timer.start()
            else:
                self._discard()

    def close(self):
        with self.lock:
            self.closed = True
            self._discard()

    def try_batch(self, cli, version, home, configuration_id, model, mock_upstream,
                  system, text, usage, progress, count, batch):
        with self.lock:
            if self.closed or usage.cancel.is_set():
                raise TaskStop('cancelled')
            if self.timer:
                self.timer.cancel()
                self.timer = None
            # A rotated login needs a fresh process even for the same account.
            try:
                auth = (Path(home)/'auth.json').stat()
            except OSError as exc:
                self._discard()
                raise ValueError('local_login_unavailable') from exc
            key = (cli, version, home, configuration_id, auth.st_ino, auth.st_mtime_ns,
                   model, mock_upstream, system)
            if self.worker and (key != self.key or self.worker.dead.is_set()
                                or not self.worker.login.is_symlink()):
                self._discard()
            if self.legacy == (cli, version):
                return None
            reused = self.worker is not None
            try:
                if not reused:
                    try:
                        self.worker = NativeWorker(cli, version, home, model, mock_upstream, system)
                    except OSError as exc:
                        raise UnsupportedWorker() from exc
                    self.key = key
                return self.worker.run(text, usage, progress, count, batch, reused)
            except UnsupportedWorker:
                self._discard()
                self.legacy = (cli, version)
                return None
            except BaseException:
                self._discard()
                raise

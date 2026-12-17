"""No real logins or paid requests. Exercise reuse at the socket and worker boundaries."""
import json
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent/'engines/kbf'))
from codex_oauth_relay import CodexOAuthRelay
from codex_worker import NativePool, NativeWorker, UnsupportedWorker
from connections import Relay
from service import TaskStop, Usage
from transport_pool import SessionPool, transport_key


class LeaseTests(unittest.TestCase):
    def setUp(self):
        self.pool = SessionPool()
        self.addCleanup(self.pool.close)

    def test_isolated_lease_and_cookies(self):
        def key(token='first', path='fixture', scope='openai'):
            return transport_key(scope, path, {'Authorization': 'Bearer '+token})
        with self.pool.borrow(key()) as (one, warm):
            self.assertFalse(warm)
            one.cookies.set('session', 'private')
            with self.pool.borrow(key()) as (other, warm):
                self.assertFalse(warm)
                self.assertIsNot(one, other)
        with self.pool.borrow(key()) as (two, warm):
            self.assertTrue(warm)
            self.assertIs(one, two)
            self.assertFalse(two.cookies)
        for changed in (key('second'), key(path='new'), key(scope='anthropic')):
            with self.pool.borrow(changed) as (three, warm):
                self.assertFalse(warm)
                self.assertIsNot(three, one)
        self.assertLessEqual(len(self.pool.idle), 2)

    def test_disconnect_is_evicted_and_late_return_cannot_revive_pool(self):
        with self.assertRaises(requests.ConnectionError):
            with self.pool.borrow('route') as (one, _):
                raise requests.ConnectionError('synthetic')
        with self.pool.borrow('route') as (two, warm):
            self.assertIsNot(one, two)
            self.assertFalse(warm)
            self.pool.close()
        self.assertFalse(self.pool.idle)
        with self.assertRaises(requests.ConnectionError):
            with self.pool.borrow('route'):
                self.fail('closed pool')

    def test_timeout(self):
        self.pool.ttl = .03
        with self.pool.borrow('route'):
            pass
        end = time.monotonic()+1
        while self.pool.idle and time.monotonic()<end:
            time.sleep(.01)
        self.assertEqual(self.pool.idle, [])


class Loopback(unittest.TestCase):
    def setUp(self):
        self.requests = []
        seen = self.requests

        class Server(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *_):
                pass

            def handle_request(self):
                self.rfile.read(int(self.headers.get('Content-Length', 0)))
                seen.append((self.path, self.client_address, self.headers))
                if self.command=='GET':
                    time.sleep(.03)
                data = b'{"models":[]}' if self.command=='GET' else b'{"status":"ok"}'
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.send_header('Set-Cookie', 'private=test')
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = handle_request

        server = ThreadingHTTPServer(('127.0.0.1', 0), Server)
        threading.Thread(target=server.serve_forever, args=(.03,), daemon=True).start()
        self.url = f'http://127.0.0.1:{server.server_port}'
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def native(self):
        relay = CodexOAuthRelay(persistent=True, mock_upstream=self.url)
        self.addCleanup(relay.close)
        return relay

    def test_stale_nonce_duplicate_and_cookie_protection(self):
        relay = self.native()
        admitted = []
        def post(turn):
            return requests.post(relay.base_url+'/responses', json={'test': 1}, timeout=3,
                                 headers={'Authorization':'Bearer synthetic','X-MM-Turn':turn}).status_code
        self.assertEqual(post('one'), 403)
        for turn in ('one', 'two'):
            relay.begin_turn(turn, lambda body: not admitted.append(body))
            if turn=='two':
                self.assertEqual(post('one'), 403)
            self.assertEqual(post(turn), 200)
            self.assertEqual(post(turn), 429)
            relay.end_turn()
            self.assertEqual(post(turn), 403)
        self.assertEqual(len(admitted), 2)
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.requests[0][1], self.requests[1][1])
        for _, _, headers in self.requests:
            self.assertNotIn('x-mm-turn', headers)
            self.assertNotIn('Cookie', headers)

    def test_catalog_coalescing_scoped_by_auth_and_query(self):
        relay = self.native()
        def get(key, version='1'):
            return requests.get(relay.base_url+'/models?v='+version, timeout=3,
                                headers={'Authorization':'Bearer '+key}).json()
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(get, ['test','test'])), [{'models':[]}] * 2)
        self.assertEqual(len(self.requests), 1)
        get('rotated')
        get('rotated', '2')
        self.assertEqual(len(self.requests), 3)
        self.assertNotIn('rotated', json.dumps(relay.events))

    def test_relay_reuses_upstream_socket_without_forwarding_cookies(self):
        relay = Relay(dict(base_url=self.url, protocol='anthropic-messages', api_key='fixture'))
        self.addCleanup(relay.close)
        for _ in range(2):
            r = requests.post(relay.base+'/v1/messages', json={'model':'stub'}, timeout=4,
                              headers={'x-api-key':relay.token})
            self.assertEqual(r.status_code, 200)
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.requests[0][1], self.requests[1][1])
        self.assertNotIn('Cookie', self.requests[1][2])


class WorkerLifecycle(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.auth = self.home/'auth.json'
        self.auth.write_text('{}')
        self.pool = NativePool(ttl=.06)
        self.addCleanup(self.pool.close)
        self.usage = Usage({})
        self.instances = []

        class Worker:
            def __init__(worker, *a):
                self.instances.append(worker)
                worker.dead = threading.Event()
                worker.login = SimpleNamespace(is_symlink=lambda: True)
            def close(worker):
                worker.dead.set()
            def run(worker, *args):
                return args[-1]

        mocked = patch('codex_worker.NativeWorker', Worker)
        mocked.start()
        self.addCleanup(mocked.stop)

    def run_batch(self, cfg='a', model='m'):
        return self.pool.try_batch('cli', 'fixture', self.home, cfg, model, None, 'system', 'prompt',
                                   self.usage, lambda *_: None, 10, 1)

    def test_preflight_handoff_exit_identity_and_login_rotation(self):
        self.assertFalse(self.run_batch())
        self.pool.finish(keep=True)
        self.assertTrue(self.run_batch())
        self.assertFalse(self.run_batch(cfg='b'))
        self.assertFalse(self.run_batch(cfg='b', model='other'))
        self.auth.write_text('{"rotated":true}')
        self.assertFalse(self.run_batch(cfg='b', model='other'))
        self.instances[-1].dead.set()
        self.assertFalse(self.run_batch(cfg='b', model='other'))
        self.pool.finish()
        self.assertTrue(all(w.dead.is_set() for w in self.instances))

    def test_idle_reap_and_cancel_before_start(self):
        self.run_batch()
        self.pool.finish(keep=True)
        self.assertTrue(self.instances[0].dead.wait(1))
        self.usage.cancel.set()
        with self.assertRaisesRegex(TaskStop, 'cancelled'):
            self.run_batch()
        self.assertEqual(len(self.instances), 1)

    def test_fallback_only_if_no_model_was_admitted(self):
        self.run_batch()
        with patch.object(self.instances[0], 'run', side_effect=ValueError('upstream_error')):
            with self.assertRaisesRegex(ValueError, 'upstream_error'):
                self.run_batch()
        self.assertTrue(self.instances[0].dead.is_set())
        self.assertFalse(self.run_batch())
        with patch.object(self.instances[1], 'run', side_effect=UnsupportedWorker()):
            self.assertIsNone(self.run_batch())
        self.assertIsNone(self.run_batch())
        self.assertEqual(len(self.instances), 2)


class TurnIsolation(unittest.TestCase):
    def test_ipc_failure_after_success_is_settled_once_and_never_falls_back(self):
        worker = NativeWorker.__new__(NativeWorker)
        usage = Usage({})
        events = [{'method':'POST','status':200,'complete':True}]
        worker.relay = SimpleNamespace(events=events, posts=1, begin_turn=lambda _,admit:admit(b'{}'),
                                       end_turn=lambda:events)
        worker._thread = lambda *_:'thread'
        def fail(tid,text,usage,reported,probe_count):
            reported.update(input_tokens=8,output_tokens=3)
            raise ValueError('connection_failed')
        worker._answer = fail
        with self.assertRaisesRegex(TaskStop,'upstream_error'):
            worker.run('q',usage,lambda *_:None,10,1,False)
        self.assertEqual((usage.requests,usage.reported,usage.estimated),(1,11,11))

    def test_worker_stream_cancel_and_tool_rejection(self):
        worker = NativeWorker.__new__(NativeWorker)
        usage = Usage({})
        usage.cancel.set()
        with self.assertRaisesRegex(TaskStop,'cancelled'):
            worker._next(time.monotonic()+1,usage.cancel)
        usage.cancel.clear()
        worker._call = lambda *a,**kwargs:{'turn':{'id':'turn'}}
        worker._next = lambda *_:dict(method='item/started',params=dict(threadId='tid',turnId='turn',item={'type':'commandExecution'}))
        with self.assertRaisesRegex(ValueError,'codex_tools_used'):
            worker._answer('tid','fixture',usage,{},10)

    def test_filters_stale_events_and_only_counts_new_usage(self):
        worker = NativeWorker.__new__(NativeWorker)
        worker._call = lambda *args, **kw: {'turn':{'id':'current'}}
        def msg(method, thread='new', turn_id='current', **extra):
            return {'method':method, 'params':dict(threadId=thread, turnId=turn_id, **extra)}
        item = {'type':'agentMessage', 'text':'stale'}
        events = iter([msg('item/completed', thread='old', item=item),
                       msg('item/completed', turn_id='old', item=item),
                       msg('turn/completed', turn={'id':'old','status':'completed'}),
                       msg('item/completed', item=dict(item,text='fresh')),
                       msg('thread/tokenUsage/updated', tokenUsage={'last':dict(inputTokens=3, outputTokens=2, totalTokens=5)}),
                       msg('turn/completed', turn={'id':'current','status':'completed'})])
        worker._next = lambda *_: next(events)
        reported = {}
        self.assertEqual(worker._answer('new','fixture',Usage({}),reported,10), 'fresh')
        self.assertEqual(reported['total_tokens'], 5)


if __name__ == '__main__':
    unittest.main()

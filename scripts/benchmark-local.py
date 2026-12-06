"""Loopback benchmarks with a separate relay process; no paid requests."""
import concurrent.futures
import ctypes
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'engines/kbf'))
import requests
from connections import Relay
from core import Store, environment

BODY = b'data: first\n\n' + b'x' * (2 * 1024 * 1024)


def process_resources(pid):
    """Query one process, not the benchmark client or mock upstream."""
    if sys.platform != 'win32':
        return None
    class Counters(ctypes.Structure):
        _fields_ = [('cb', ctypes.c_ulong), ('faults', ctypes.c_ulong)] + [
            (n, ctypes.c_size_t) for n in ('peak_ws', 'working_set', 'peak_page', 'page',
                                          'peak_nonpaged', 'nonpaged', 'pagefile', 'peak_pagefile')]
    kernel = ctypes.windll.kernel32
    kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel.GetProcessTimes.argtypes = [ctypes.c_void_p] + [ctypes.POINTER(ctypes.c_ulonglong)] * 4
    psapi = ctypes.windll.psapi
    psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(Counters), ctypes.c_ulong]
    handle = kernel.OpenProcess(0x1000 | 0x10, False, pid)
    if not handle:
        raise RuntimeError('Cannot measure relay process resources')
    try:
        c = Counters(); c.cb = ctypes.sizeof(c)
        times = [ctypes.c_ulonglong() for _ in range(4)]
        if not psapi.GetProcessMemoryInfo(handle, ctypes.byref(c), c.cb) or not kernel.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]):
            raise RuntimeError('Cannot read relay process resources')
        return {'cpu_seconds': (times[2].value + times[3].value) / 10_000_000,
                'rss_bytes': c.working_set, 'peak_rss_bytes': c.peak_ws}
    finally:
        kernel.CloseHandle(handle)


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    def log_message(self, *args):
        pass
    def do_POST(self):
        self.rfile.read(int(self.headers['Content-Length']))
        self.send_response(200); self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Content-Length', str(len(BODY))); self.end_headers()
        self.wfile.write(BODY[:13]); self.wfile.flush(); time.sleep(.002)
        self.wfile.write(BODY[13:]); self.wfile.flush()


def one_request(url, headers):
    start = time.perf_counter()
    with requests.post(url, headers=headers, json={'model': 'synthetic', 'stream': True}, stream=True, timeout=15) as response:
        response.raise_for_status()
        prefix = next(response.iter_content(1))
        first = (time.perf_counter() - start) * 1000
        data = response.raw.read()
        assert len(prefix) + len(data) == len(BODY)
    return first, time.perf_counter() - start


def measure(url, headers, rounds=30, workers=1, seconds=None):
    first, latencies = [], []
    start = time.perf_counter()
    def consume(pair):
        first.append(pair[0]); latencies.append(pair[1])
    if seconds is not None:
        while time.perf_counter() - start < seconds:
            consume(one_request(url, headers))
    elif workers == 1:
        for _ in range(rounds):
            consume(one_request(url, headers))
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
            for pair in executor.map(lambda _: one_request(url, headers), range(rounds)):
                consume(pair)
    elapsed = time.perf_counter() - start
    return {'requests': len(first), 'workers': workers, 'wall_seconds': elapsed,
            'first_byte_median_ms': statistics.median(first),
            'first_byte_p95_ms': sorted(first)[int(.95 * (len(first) - 1))],
            'throughput_mib_s': len(first) * len(BODY) / 1024**2 / elapsed}


def relay_worker():
    relay = Relay(json.loads(sys.stdin.readline()))
    try:
        print(json.dumps({'base': relay.base, 'token': relay.token, 'pid': os.getpid()}), flush=True)
        sys.stdin.readline()
    finally:
        relay.close()


def main():
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{server.server_port}'
    worker = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), '--relay-worker'],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8')
    try:
        worker.stdin.write(json.dumps({'base_url': base, 'protocol': 'openai-chat', 'api_key': 'synthetic'}) + '\n'); worker.stdin.flush()
        info = json.loads(worker.stdout.readline())
        url = info['base'] + '/v1/chat/completions'
        headers = {'Authorization': 'Bearer ' + info['token']}
        one_request(url, headers)  # warm up imports and HTTP state before measuring
        results = {}
        for label, options in [('sequential', {'rounds': 30}), ('concurrent', {'rounds': 40, 'workers': 4}),
                               ('sustained', {'seconds': 5})]:
            direct = measure(base + '/v1/chat/completions', {}, **options)
            before = process_resources(info['pid'])
            relay = measure(url, headers, **options)
            after = process_resources(info['pid'])
            resources = None if before is None else {'before': before, 'after': after,
                'cpu_seconds': after['cpu_seconds'] - before['cpu_seconds'],
                'rss_change_bytes': after['rss_bytes'] - before['rss_bytes']}
            results[label] = {'direct': direct, 'relay': relay, 'relay_process': resources,
                'increment': {k: relay[k] - direct[k] for k in ('first_byte_median_ms', 'first_byte_p95_ms')}}
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(tmp, ROOT / 'resources/references'); rid = next(iter(store.refs)); ref = store.reference(rid)
            values = [p.get('cloze_consensus', p.get('value')) for p in ref['probes']]
            store.resolve_calibration(rid, environment('api'))
            before = sum(p.stat().st_size for p in Path(tmp).rglob('*') if p.is_file())
            for _ in range(30):
                store.evaluate(rid, values, environment('api'))
            growth = sum(p.stat().st_size for p in Path(tmp).rglob('*') if p.is_file()) - before
            store.db.close()
        result = {'platform': platform.platform(), 'python': platform.python_version(), 'payload_bytes': len(BODY),
            'resource_scope': 'separate relay process; excludes mock upstream and benchmark client', 'scenarios': results,
            'storage': {'reports': 30, 'growth_bytes': growth, 'average_bytes_per_report': growth / 30},
            'limits': ['Loopback synthetic SSE, not a WAN or production capacity guarantee.',
                       'Five-second sustained test is a short stability check, not long-term endurance testing.',
                       'Direct and relay runs are sequential; scheduler noise and negative increments are retained.',
                       'RSS is sampled before/after each scenario; peak RSS is the process lifetime peak.',
                       'Per-process resource measurement is implemented for Windows; other systems report null.']}
        output = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / 'build/qa/local-performance-isolated.json'
        output.parent.mkdir(parents=True, exist_ok=True); output.write_text(json.dumps(result, indent=2), 'utf-8')
        print(json.dumps(result, indent=2))
    finally:
        if worker.poll() is None:
            worker.stdin.write('stop\n'); worker.stdin.flush()
            try:
                worker.wait(timeout=10)
            except subprocess.TimeoutExpired:
                worker.kill(); worker.wait(timeout=5)
        server.shutdown(); server.server_close()


if __name__ == '__main__':
    relay_worker() if len(sys.argv) > 1 and sys.argv[1] == '--relay-worker' else main()

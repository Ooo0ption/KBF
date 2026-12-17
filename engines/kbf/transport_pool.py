"""Bounded, exclusive HTTP session leases. Never keep request headers or cookies."""
import hashlib
import threading
import time
from contextlib import contextmanager

import requests


def transport_key(scope, endpoint, headers):
    # The digest is local to the process and never appears in logs or task data.
    auth = sorted((k.lower(), str(v)) for k, v in headers.items()
                  if k.lower() in ('authorization', 'x-api-key', 'chatgpt-account-id',
                                   'openai-organization', 'openai-project'))
    return hashlib.sha256(repr((scope, endpoint, auth)).encode()).digest()


class SessionPool:
    def __init__(self, capacity=2, ttl=120):
        self.capacity, self.ttl = capacity, ttl
        self.lock = threading.Lock()
        self.idle = []
        self.timer = None
        self.closed = False

    def _expire(self):
        with self.lock:
            self.timer = None
            self._prune()
            self._schedule()

    def _prune(self):
        now = time.monotonic()
        while self.idle and (len(self.idle) > self.capacity or self.idle[0][0] <= now):
            self.idle.pop(0)[2].close()

    def _schedule(self):
        if self.idle and not self.timer:
            self.timer = threading.Timer(max(0, self.idle[0][0] - time.monotonic()), self._expire)
            self.timer.daemon = True
            self.timer.start()

    @contextmanager
    def borrow(self, key):
        with self.lock:
            if self.closed:
                raise requests.ConnectionError('transport_closed')
            self._prune()
            i = next((i for i in reversed(range(len(self.idle))) if self.idle[i][1] == key), None)
            session = self.idle.pop(i)[2] if i is not None else requests.Session()
        healthy = False
        try:
            yield session, i is not None
            if hasattr(session, 'cookies'):
                session.cookies.clear()
            healthy = True
        finally:
            with self.lock:
                if self.closed or not healthy:
                    session.close()
                else:
                    self.idle.append((time.monotonic() + self.ttl, key, session))
                    self._prune()
                    self._schedule()

    def close(self):
        with self.lock:
            self.closed = True
            if self.timer:
                self.timer.cancel()
            for _, _, session in self.idle:
                session.close()
            self.idle.clear()

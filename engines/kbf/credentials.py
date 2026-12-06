"""macOS recovery encryption delegated to Electron's Keychain-backed safeStorage."""
import base64
import json
import socket
import threading


class ParentCredentials:
    def __init__(self, fd):
        self.socket = socket.socket(fileno=fd)
        self.socket.settimeout(30)
        self.stream = self.socket.makefile('rwb')
        self.lock = threading.Lock()

    def __call__(self, data, decrypt=False):
        # A dedicated inherited socket avoids mixing secrets with control messages.
        with self.lock:
            try:
                request = {'data': base64.b64encode(data).decode('ascii'), 'decrypt': decrypt}
                self.stream.write(json.dumps(request).encode('utf-8') + b'\n')
                self.stream.flush()
                line = self.stream.readline(8_000_001)
                if len(line) > 8_000_000 or not line.endswith(b'\n'):
                    raise ValueError()
                response = json.loads(line)
                if 'error' in response:
                    raise ValueError()
                return base64.b64decode(response['data'], validate=True)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise ValueError('credential_storage_unavailable') from exc

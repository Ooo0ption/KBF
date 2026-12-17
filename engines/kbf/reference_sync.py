"""User-initiated, read-only synchronization of public GitHub probe folders."""
from __future__ import annotations

import json
import re
import threading
import time
from urllib.parse import quote

import requests

from core import Store, digest, git_blob_id, now

DEFAULT_FOLDER = 'https://github.com/Ooo0ption/KBF/tree/main/probes'
MAX_FILE = 32_000_000
MAX_UPDATE = 64_000_000
MAX_DIRECTORY = 4_000_000


class SyncError(ValueError):
    """Only these fixed status codes may cross the renderer boundary."""


def parse_folder(value):
    if not isinstance(value, str) or len(value) > 512:
        raise SyncError('github_folder_invalid')
    value = value.strip().rstrip('/')
    if value.lower() in ('https://github.com/ooo0ption/kbf', 'https://github.com/ooo0ption/kbf.git'):
        value = DEFAULT_FOLDER
    # No credentials, query strings, redirects, arbitrary network hosts or local paths.
    if not value.startswith('https://github.com/'):
        raise SyncError('github_folder_invalid')
    parts = value[len('https://github.com/'):].split('/')
    if (len(parts) < 4 or parts[2] != 'tree' or
            any(not re.fullmatch(r'[A-Za-z0-9_.-]+', piece) or piece in ('.', '..') for piece in parts)):
        raise SyncError('github_folder_invalid')
    owner, repo, _, branch, *folder = parts
    return value, f'{owner}/{repo}', branch, '/'.join(folder)


def read_public(session, url, limit, deadline):
    if time.monotonic() >= deadline:
        raise SyncError('github_network_error')
    with session.get(url, stream=True, timeout=(5, 12), allow_redirects=False) as response:
        status = response.status_code
        if status in (401, 404):
            raise SyncError('github_not_public')
        if status == 429 or (status == 403 and response.headers.get('X-RateLimit-Remaining') == '0'):
            raise SyncError('github_rate_limit')
        if status == 403:
            raise SyncError('github_not_public')
        if status != 200:
            raise SyncError('github_network_error')
        raw = bytearray()
        for chunk in response.iter_content(65536):
            if time.monotonic() >= deadline:
                raise SyncError('github_network_error')
            if len(raw) + len(chunk) > limit:
                raise SyncError('github_size_limit')
            raw.extend(chunk)
        return bytes(raw)


def directory_files(raw, folder, *, collections=False):
    listing = json.loads(raw)
    if collections:
        # A single tree snapshot includes future monthly collections. Never
        # import generated experiments, project settings or other JSON files.
        if not isinstance(listing, dict) or listing.get('truncated') is not False:
            raise SyncError('github_size_limit')
        listing = listing.get('tree')
    if not isinstance(listing, list):
        raise SyncError('github_folder_invalid')
    if not collections and len(listing) >= 1000:
        # The GitHub Contents API can truncate at this boundary.
        raise SyncError('github_size_limit')
    paths, files = set(), []
    for row in listing:
        if not isinstance(row, dict):
            raise SyncError('github_invalid_file')
        path = row.get('path')
        if collections:
            if (row.get('type') != 'blob' or row.get('mode') not in ('100644', '100755')
                    or not isinstance(path, str) or not re.fullmatch(
                        r'probes/reference(?:_[0-9]{6})?/[^/]+[.]json', path, re.I)):
                continue
            name = path.rsplit('/', 1)[-1]
        else:
            name = row.get('name')
            if row.get('type') != 'file' or not isinstance(name, str) or not name.lower().endswith('.json'):
                continue
            if path != (f'{folder}/{name}' if folder else name):
                raise SyncError('github_invalid_file')
        blob, size = row.get('sha'), row.get('size')
        if (not name or path in paths or '/' in name or '\\' in name or len(name) > 255
                or any(ord(c) < 32 for c in name)
                or not isinstance(blob, str) or not re.fullmatch('[0-9a-f]{40}', blob)
                or type(size) is not int or size <= 0):
            raise SyncError('github_invalid_file')
        if size > MAX_FILE:
            raise SyncError('github_size_limit')
        paths.add(path)
        files.append((path, blob, size))
    if not files:
        raise SyncError('github_empty')
    return files


def decode_reference(raw):
    ref = json.loads(raw.decode('utf-8-sig'))
    Store.validate_reference(ref)
    if (not isinstance(ref.get('target_results', {}), dict) or
            any(not isinstance(ref.get(k) or {}, dict) for k in ('provider_map', 'provider_pinning')) or
            any(not p['name'].strip() or '\n' in p['name'] or '\r' in p['name'] for p in ref['probes'])):
        raise SyncError('github_invalid_file')
    # Existing local imports also use this canonical ID. Disallow NaN/Infinity
    # in optional metadata, even if it would never reach the answer parser.
    return digest(ref), ref


class ReferenceSync:
    def __init__(self, store):
        self.store = store
        self.lock = threading.Lock()
        self.closed = threading.Event()
        last = store.github_cache
        self.state = dict(status='idle', source=last.get('source', DEFAULT_FOLDER),
                          default_source=DEFAULT_FOLDER, checked=last.get('checked'))

    def snapshot(self):
        with self.lock:
            return dict(self.state)

    def start(self, source):
        folder = parse_folder(source)
        with self.lock:
            if self.state['status'] == 'running':
                return dict(self.state)
            self.state = dict(status='running', source=folder[0], default_source=DEFAULT_FOLDER,
                              checked=self.state.get('checked') if self.state['source'] == folder[0] else None,
                              done=0, total=0)
            threading.Thread(target=self._run, args=(folder,), daemon=True, name='github-references').start()
            return dict(self.state)

    def _progress(self, **fields):
        with self.lock:
            self.state.update(fields)

    def _run(self, folder):
        try:
            with requests.Session() as session:
                session.trust_env = False  # No .netrc credentials or ambient auth.
                session.headers.update({'User-Agent': 'ModelMonitor-References', 'Accept': 'application/vnd.github+json'})
                result = self._download(session, *folder)
            self._progress(status='complete', **result)
        except SyncError as exc:
            self._progress(status='failed', error=str(exc))
        except requests.RequestException:
            self._progress(status='failed', error='github_network_error')
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError, UnicodeError):
            self._progress(status='failed', error='github_invalid_file')
        except Exception:
            self._progress(status='failed', error='github_store_error')

    def _download(self, session, source, repo, branch, folder):
        deadline = time.monotonic() + 120
        collections = repo.lower() == 'ooo0ption/kbf' and folder == 'probes'
        base = f'https://api.github.com/repos/{repo}'
        if collections:
            url = f'{base}/git/trees/{branch}?recursive=1'
        else:
            url = f'{base}/contents' + ('/' + folder if folder else '') + '?ref=' + branch
        files = directory_files(read_public(session, url, MAX_DIRECTORY, deadline),
                                folder, collections=collections)
        self.store.refresh_user_references()
        known = self.store.github_blobs()
        pending = {}
        for path, blob, size in files:
            if blob not in known:
                pending[blob] = (path, size)
        if sum(size for _, size in pending.values()) > MAX_UPDATE:
            raise SyncError('github_size_limit')
        self._progress(total=len(pending))
        downloaded = []
        for blob, (path, size) in pending.items():
            if self.closed.is_set():
                raise SyncError('github_cancelled')
            # Never use download_url from the listing. Rebuild the trusted URL and
            # check the Git object ID in case the branch changed during transfer.
            url = f'https://raw.githubusercontent.com/{repo}/{branch}/{quote(path, safe="/")}'
            body = read_public(session, url, size, deadline)
            if len(body) != size or git_blob_id(body) != blob:
                raise SyncError('github_changed')
            key, ref = decode_reference(body)
            downloaded.append((blob, key, path, ref))
            self._progress(done=len(downloaded))
        if self.closed.is_set():
            raise SyncError('github_cancelled')
        checked = now()
        added = self.store.save_github_references(source, checked, downloaded)
        return dict(added=added, checked=checked)

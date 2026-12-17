"""Versioned reference storage and strict manual adapter around original KBF."""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import sys
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from collections import Counter

sys.path.insert(0, str(Path(__file__).parent / 'upstream'))
import kbf_common as kbf
from kbf_test import compute_verdict

METHOD = 'kbf-6b4c403-desktop-v2'
ASSET_FORMAT = 'modelmonitor-reference-asset'
NUMBERED = re.compile(r'^\s*(?:\((\d+)\)|(\d+)[.)])\s*(.*)$')
PASTE_PROFILES = ('paste-v1', 'paste-v2')


def now():
    return datetime.now(timezone.utc).isoformat()


def git_blob_id(raw):
    # GitHub's Contents API describes bytes, including whitespace and BOM.
    header = f'blob {len(raw)}\0'.encode('ascii')
    return hashlib.sha1(header + raw, usedforsecurity=False).hexdigest()


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def environment(mode, details=None):
    details = details or {}
    layout = 'mixed-batch-100-v1' if details.get('batch_size') == 100 else 'domain-batch-10-v1'
    if mode == 'codex-account':
        return {'mode':'client','client':'codex','transport':'native-official-auth','layout':layout,'reasoning':'low','tools':'instructed-off; tool use rejected','template':'codex-account-low-v1'}
    if mode == 'manual':
        if details.get('input_profile') in PASTE_PROFILES:
            return {'mode': 'manual', 'template': 'chat-numbered-v2', 'input_profile': details['input_profile']}
        layout = details.get('layout', 'whole-numbered-v1')
        if layout not in ('whole-numbered-v1', 'user-batched-numbered-v1', 'unknown'):
            raise ValueError('invalid_layout')
        return {'mode': mode, 'client': str(details.get('client', 'unknown'))[:80],
                'reasoning': str(details.get('reasoning', 'unknown'))[:80],
                'context': str(details.get('context', 'unknown'))[:80],
                'layout': layout, 'tools': str(details.get('tools', 'unknown'))[:30], 'template': 'chat-numbered-v2'}
    return {'mode': 'api', 'protocol': details.get('protocol', 'openai-chat'),
            'layout': layout, 'temperature': 0,
            'system_prompt': kbf.TEST_SYS_PROMPT, 'thinking': details.get('thinking', 'research-auto-v1')}


def prompt(probes):
    sentences = '\n'.join(f'({i+1}) {kbf.DOMAIN_CLOZE[p["domain"]].format(name=p["name"])}'
                          for i, p in enumerate(probes))
    return kbf.USER_TPL.format(sentences=sentences)


def parse_answers(text, probes):
    """Reject ambiguous numbering BEFORE calling the original numeric parser."""
    if not isinstance(text, str) or len(text) > 2_000_000:
        raise ValueError('invalid_input')
    text = re.sub(r'<think>.*?</think>', '', text, flags=re.S)
    values = [None] * len(probes)
    seen, duplicates, outside, invalid = set(), set(), set(), set()
    unnumbered, ignored, ambiguous_lines = 0, 0, []
    for line_number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.strip().startswith(('```', '#')):
            continue
        # Common Markdown list/emphasis wrappers do not change question numbers.
        line = re.sub(r'^\s*(?:[-*+]\s+|>\s*)', '', line).replace('**', '').replace('`', '')
        match = NUMBERED.match(line)
        if not match:
            # Ignore only an explicit introduction whose sole number is the
            # batch size. Do not discard arbitrary numeric prose or extra answers.
            intro = re.fullmatch(r'(?:以下是|下面是|这是)\s*(?:这\s*)?(\d+)\s*(?:道|个)\s*(?:题目|问题|题)\s*(?:的)?\s*(?:答案|回答)\s*[:：。.!！]?', line.strip())
            if not intro:
                intro = re.fullmatch(r'Here are (?:the )?answers to (?:the )?(\d+) questions\s*[:.!]?', line.strip(), flags=re.I)
            if intro and int(intro.group(1)) == len(probes):
                ignored += 1
                continue
            # Ignore prose without numbers, but never guess about unnumbered
            # numeric answers, tables, numbered-looking text or partial answers.
            if re.search(r'\d', line):
                unnumbered += 1
                ambiguous_lines.append(line_number)
            else:
                ignored += 1
            continue
        index = int(match.group(1) or match.group(2))
        if index in seen:
            duplicates.add(index)
        seen.add(index)
        if not 1 <= index <= len(probes):
            outside.add(index)
            continue
        limits = kbf.DOMAIN_RANGES[probes[index-1]['domain']]
        value = kbf.extract_nums(f'(1) {match.group(3)}', 1, limits)[0]
        if value is not None and not math.isfinite(value):
            value = None
        values[index-1] = value
        if value is None:
            invalid.add(index)
    missing = [i+1 for i in range(len(probes)) if i+1 not in seen]
    valid = sum(v is not None for v in values)
    return values, {'valid': valid, 'total': len(probes), 'missing': missing,
                    'duplicates': sorted(duplicates), 'outside': sorted(outside),
                    'invalid': sorted(invalid), 'unnumbered': unnumbered, 'ignored': ignored,
                    'ambiguous_lines': ambiguous_lines,
                    'blocked': bool(duplicates or outside or unnumbered)}


def score(values, ref):
    matches = [None if v is None else int(kbf.check_match(kbf.probe_consensus(p), v, p['domain']))
               for p, v in zip(ref['probes'], values)]
    total = sum(v is not None for v in matches)
    row = {'total': total, 'hamming': sum(v == 0 for v in matches)}
    compute_verdict(row, ref)
    return row


class Store:
    def __init__(self, root, bundled):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.refs_dir = self.root / 'references'
        self.refs_dir.mkdir(exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.root / 'app.db', check_same_thread=False)
        self.db.execute('CREATE TABLE IF NOT EXISTS items (kind TEXT,id TEXT,data TEXT,PRIMARY KEY(kind,id))')
        self.refs = {}
        self.generated_ids = set()
        self.bundled_ids = set()
        self.bundled_blobs = set()
        self.github_sources = {}
        previous = self.list('github_sync')
        self.github_cache = previous[0] if previous else {}
        self._user_files = {}
        self.reference_errors = []
        for path in sorted(Path(bundled).glob('*.json')):
            try:
                raw = path.read_bytes()
                ref = json.loads(raw.decode('utf-8-sig'))
                self.validate_reference(ref)
                key = digest(ref)
                self.refs[key] = ref
                self.bundled_ids.add(key)
                self.bundled_blobs.add(git_blob_id(raw))
            except (ValueError, KeyError, TypeError):
                continue
        for item in self.list('generated_reference'):
            ref = item['reference_data']
            self.validate_reference(ref)
            if digest(ref) != item['id']:
                raise ValueError('invalid_reference')
            self.refs[item['id']] = ref
            if item['id'] not in self.bundled_ids:
                self.generated_ids.add(item['id'])
        for item in self.list('github_reference'):
            key = item['id']
            if key in self.bundled_ids or key in self.generated_ids:
                continue
            try:
                self.reference(key)  # Validate the saved immutable snapshot.
            except ValueError:
                continue
            self.github_sources[key] = item
        self.refresh_user_references()

    def github_blobs(self):
        with self.lock:
            active = self.bundled_ids | self.generated_ids | set(self.github_sources)
            active.update(item['id'] for item in self._user_files.values() if item.get('id'))
            # The same JSON can be published with different whitespace or line endings.
            aliases = {blob for blob, key in self.github_cache.get('aliases', {}).items() if key in active}
            return aliases | self.bundled_blobs | {item['blob'] for item in self.github_sources.values()}

    def save_github_references(self, source, checked, downloaded):
        # A failed update never exposes half a release. Persist snapshots and
        # their provenance in one transaction, publishing to memory after commit.
        with self.lock:
            known = self.bundled_ids | self.generated_ids | set(self.github_sources)
            local = {item.get('id') for item in self._user_files.values()}
            additions = {}
            aliases = dict(self.github_cache.get('aliases', {}))
            for blob, key, path, ref in downloaded:
                if key in known or key in local or key in additions:
                    aliases[blob] = key
                    continue
                metadata = dict(id=key, source=source, blob=blob, path=path, checked=checked)
                additions[key] = (ref, metadata)
            with self.db:
                for key, (ref, metadata) in additions.items():
                    for kind, record in (('reference_snapshot', dict(id=key, reference_data=ref)),
                                         ('github_reference', metadata)):
                        self.db.execute('INSERT OR REPLACE INTO items VALUES (?,?,?)',
                                        (kind, key, json.dumps(record, ensure_ascii=False, allow_nan=False)))
                info = dict(id='latest', source=source, checked=checked, aliases=aliases)
                self.db.execute('INSERT OR REPLACE INTO items VALUES (?,?,?)',
                                ('github_sync', 'latest', json.dumps(info)))
            self.github_cache = info
            for key, (ref, metadata) in additions.items():
                self.refs[key] = ref
                self.github_sources[key] = metadata
            return len(additions)

    def refresh_user_references(self):
        # Only changed files are parsed. Never rewrite user files or replace a
        # content-addressed reference already used by an active task.
        with self.lock:
            current = {}
            for path in sorted(self.refs_dir.iterdir()):
                if path.suffix.lower() != '.json':continue
                try:
                    stat = path.stat()
                    signature = (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)
                    previous = self._user_files.get(path.name)
                    if previous and previous['signature'] == signature:
                        current[path.name] = previous
                        continue
                    if stat.st_size > 32_000_000 or not path.is_file():raise ValueError('invalid_reference')
                    raw = path.read_bytes()
                    after = path.stat()
                    if signature != (after.st_mtime_ns, after.st_ctime_ns, after.st_size):
                        continue  # A copy is still in progress; try on the next refresh.
                    ref = json.loads(raw.decode('utf-8-sig'))
                    if isinstance(ref, dict) and ref.get('format') == ASSET_FORMAT:
                        key = self.import_asset(ref)
                        ref = self.reference(key)
                    else:
                        self.validate_reference(ref)
                        key = digest(ref)
                        # Keep immutable snapshots for history and resumed tasks
                        # even when the original filename is later replaced.
                        self.put('reference_snapshot', {'id':key, 'reference_data':ref})
                        self.refs[key] = ref
                    current[path.name] = {'signature':signature, 'id':key}
                except (ValueError, KeyError, TypeError, AttributeError, OSError, UnicodeError, OverflowError):
                    # No raw file data/exception text is exposed to the renderer.
                    current[path.name] = {'signature':None, 'error':'invalid_reference'}
            self._user_files = current
            self.reference_errors = [{'file':name, 'reason':item['error']} for name,item in current.items() if item.get('error')]

    @staticmethod
    def validate_reference(ref):
        if (not isinstance(ref, dict) or not isinstance(ref.get('reference_model'), str) or not ref['reference_model'].strip()
                or not isinstance(ref.get('probes'), list) or not 1 <= len(ref['probes']) <= 20000
                or not isinstance(ref.get('timestamp',''), str)):
            raise ValueError('invalid_reference')
        for p in ref['probes']:
            if not isinstance(p, dict):raise ValueError('invalid_reference')
            v = kbf.probe_consensus(p)
            if p.get('domain') not in kbf.DOMAIN_CLOZE or not isinstance(p.get('name'), str):
                raise ValueError('invalid_reference')
            if not isinstance(v, (int, float)) or not math.isfinite(v):
                raise ValueError('invalid_reference')

    def put(self, kind, data):
        with self.lock:
            self.db.execute('INSERT OR REPLACE INTO items VALUES (?,?,?)',
                            (kind, data['id'], json.dumps(data, ensure_ascii=False, allow_nan=False)))
            self.db.commit()
        return data

    def get(self, kind, item_id):
        with self.lock:
            row = self.db.execute('SELECT data FROM items WHERE kind=? AND id=?', (kind, item_id)).fetchone()
        if not row:
            raise ValueError('not_found')
        return json.loads(row[0])

    def list(self, kind):
        with self.lock:
            return [json.loads(r[0]) for r in self.db.execute('SELECT data FROM items WHERE kind=? ORDER BY rowid DESC', (kind,))]

    def reference(self, ref_id):
        if ref_id not in self.refs:
            try:
                ref = self.get('reference_snapshot', ref_id)['reference_data']
                self.validate_reference(ref)
                if digest(ref) != ref_id:raise ValueError('invalid_reference')
                self.refs[ref_id] = ref
            except (ValueError, KeyError, TypeError):
                raise ValueError('reference_not_found') from None
        return self.refs[ref_id]

    def catalog(self):
        self.refresh_user_references()
        with self.lock:
            active = self.bundled_ids | self.generated_ids | set(self.github_sources) | {item['id'] for item in self._user_files.values() if item.get('id')}
            references = [(key,ref) for key,ref in self.refs.items() if key in active]
        counts=Counter(c['reference'] for c in self.list('calibration') if c.get('source') != 'reference-self-test')
        return [{'id': key, 'model': ref['reference_model'], 'version': key[:12],
                 'date': ref.get('timestamp', ''), 'count': len(ref['probes']),
                 'source': 'bundled' if key in self.bundled_ids else 'github' if key in self.github_sources else 'user',
                 'synced': self.github_sources.get(key, {}).get('checked', ''),
                 'method': METHOD, 'family': re.match(r'[a-zA-Z]+',ref['reference_model'].split('/')[-1]).group(0) if re.match(r'[a-zA-Z]+',ref['reference_model'].split('/')[-1]) else 'other',
                 'provider': self.collection_provider(ref),
                 'baseline_available': self.has_reference_baseline(key),
                 'calibration_count': counts[key],
                 'purpose': (self.metadata(key)).get('purpose', 'published-reference' if key in self.bundled_ids else 'baseline'),
                 'source_note': (self.metadata(key)).get('source_note', ''),
                 'provenance': 'KBF 6b4c403' if key in self.bundled_ids else self.github_sources.get(key, {}).get('source', 'user'),
                 'conditions_recorded': bool(ref.get('test_config'))} for key, ref in references]

    @staticmethod
    def collection_provider(ref):
        provider=(ref.get('provider_map') or ref.get('provider_pinning') or {}).get(ref['reference_model'])
        return provider[:80] if isinstance(provider,str) else 'unknown'

    def metadata(self, ref_id):
        try:
            return self.get('reference_metadata', ref_id)
        except ValueError:
            return {}

    def has_reference_baseline(self, ref_id):
        if self.reference_self_test(ref_id) is not None:return True
        for cal in self.list('calibration'):
            env = cal.get('environment', {})
            if (cal.get('reference') == ref_id and cal.get('method') == METHOD
                    and env.get('mode') == 'api' and env == environment('api', {'protocol':env.get('protocol')})
                    and 0 <= cal['hamming'] < cal['total'] <= len(self.reference(ref_id)['probes'])
                    and cal['total'] / len(self.reference(ref_id)['probes']) >= .5):
                return True
        return False

    def published_baseline(self, ref_id):
        # A published self-test is a research baseline, not a certification of
        # its endpoint or of every possible client environment.
        if ref_id not in self.bundled_ids:
            return None
        return self.reference_self_test(ref_id)

    def reference_self_test(self, ref_id):
        """Read enrollment self-test counts; never calibrate on target answers."""
        ref = self.reference(ref_id)
        results = ref.get('target_results', {})
        if not isinstance(results, dict):
            return None
        item = results.get(ref['reference_model'].split('/')[-1], {})
        if not isinstance(item, dict):
            return None
        n, h = item.get('total'), item.get('hamming')
        if type(n) is not int or type(h) is not int or not 0 <= h < n <= len(ref['probes']) or n / len(ref['probes']) < .5:
            return None
        return {'total': n, 'hamming': h}

    def paste_baseline(self, ref_id, env):
        """Apply the enrolled reference baseline to the versioned paste flow.

        KBF Appendix D R7 compares agent replies with an API reference baseline.
        This binding records its use, not a new chat-environment self-test.
        Legacy input profiles keep their original applicability rules.
        """
        baseline = self.reference_self_test(ref_id)
        origin = 'reference-file-self-test'
        provenance = self.metadata(ref_id)
        if not baseline:
            # Product-generated references store their self-test in a separate,
            # atomically published calibration rather than mutating probe JSON.
            for cal in self.list('calibration'):
                cal_env = cal.get('environment', {})
                if (cal.get('reference') == ref_id and cal.get('method') == METHOD
                        and cal_env.get('mode') == 'api'
                        and cal_env == environment('api', {'protocol':cal_env.get('protocol')})
                        and 0 <= cal['hamming'] < cal['total'] <= len(self.reference(ref_id)['probes'])
                        and cal['total'] / len(self.reference(ref_id)['probes']) >= .5):
                    baseline = {k: cal[k] for k in ('total', 'hamming')}
                    origin = 'saved-reference-self-test'
                    provenance = cal.get('provenance', provenance)
                    break
        if not baseline:
            return None
        # Only explicit provenance fields are copied, never credentials or target replies.
        provenance = {k:provenance[k] for k in ('purpose', 'source_note') if k in provenance}
        provenance.setdefault('purpose', 'published-reference' if ref_id in self.bundled_ids else 'baseline')
        item = dict(baseline, id='paste-reference-' + digest({'reference':ref_id, 'environment':env,
                    'method':METHOD, 'baseline':baseline, 'origin':origin, 'provenance':provenance}),
                    reference=ref_id, environment=env, method=METHOD, source='reference-self-test',
                    created=now(), provenance=provenance,
                    limitation='reference-baseline-comparison; client conditions not individually validated; ' + origin if env.get('client')=='codex' else 'reference-baseline-comparison; chat conditions not individually validated; ' + origin)
        self.put('calibration', item)
        return item

    def resolve_calibration(self, ref_id, env, calibration_id=None):
        if calibration_id:
            return self.get('calibration', calibration_id)
        if env == environment('manual', {'input_profile':'paste-v2'}) or env == environment('codex-account'):
            return self.paste_baseline(ref_id, env)
        matching = [c for c in self.list('calibration') if c['reference'] == ref_id
                    and c['environment'] == env and c['method'] == METHOD
                    and (ref_id not in self.bundled_ids or c.get('provenance',{}).get('purpose')!='baseline')]
        if matching:
            return matching[0]
        if env.get('layout') == 'mixed-batch-100-v1' and (env.get('mode') == 'api' or env.get('client') == 'codex'):
            item = self.paste_baseline(ref_id, env)
            if item:
                item['limitation'] = 'reference-baseline-comparison; mixed batches up to 100; batch conditions not individually calibrated'
                self.put('calibration', item)
            return item
        baseline = self.published_baseline(ref_id)
        if baseline and env == environment('api', {'protocol': env.get('protocol')}):
            item = dict(baseline, id='published-' + digest({'reference': ref_id, 'environment': env, 'method': METHOD}),
                reference=ref_id, environment=env, method=METHOD, source='published-kbf-api-self-test',
                created=now(), limitation='source-conditions-incomplete; research API profile; not chat calibration')
            self.put('calibration', item)
            return item
        if env == environment('api', {'protocol':env.get('protocol')}):
            item=self.paste_baseline(ref_id,env)
            if item:
                item['limitation']='reference-baseline-comparison; source request conditions not fully recorded'
                self.put('calibration',item)
            return item
        return None

    def import_reference(self, ref):
        if isinstance(ref, dict) and ref.get('format') == ASSET_FORMAT:
            return self.import_asset(ref)
        self.validate_reference(ref)
        key = digest(ref)
        path = self.refs_dir / f'{key}.json'
        if not path.exists():
            path.write_text(json.dumps(ref, ensure_ascii=False, indent=2, allow_nan=False), 'utf-8')
        self.refs[key] = ref
        return key

    def export_asset(self, ref_id):
        """Maintenance data, separate from the public detection report.

        Self-test counts are needed to migrate calibrations. Never include target
        answers, task diagnostics, connection credentials or recovery records.
        """
        # Paste bindings are evaluation records, not newly collected calibrations.
        calibrations = [c for c in self.list('calibration') if c['reference'] == ref_id
                        and c.get('source') != 'reference-self-test']
        return {'format': ASSET_FORMAT, 'schema_version': 1, 'reference_id': ref_id,
                'reference_data': self.reference(ref_id), 'metadata': self.metadata(ref_id),
                'calibrations': calibrations, 'exported': now(),
                'notice': 'Reference answers and research calibration counts; not a detection report or source authentication.'}

    def import_asset(self, asset):
        if asset.get('schema_version') != 1:
            raise ValueError('invalid_reference')
        ref = asset.get('reference_data')
        if not isinstance(ref, dict):
            raise ValueError('invalid_reference')
        self.validate_reference(ref)
        ref_id = digest(ref)
        metadata, calibrations = asset.get('metadata', {}), asset.get('calibrations', [])
        if asset.get('reference_id') != ref_id or not isinstance(metadata, dict) or not isinstance(calibrations, list) or len(calibrations) > 1000:
            raise ValueError('invalid_reference')
        # Allow only product provenance, never arbitrary connection fields.
        allowed = ('purpose', 'source_note', 'endpoint_host', 'model', 'method', 'protocol',
                   'generation', 'contrast', 'request_profile')
        if any(k not in (*allowed, 'id', 'imported_asset') for k in metadata):
            raise ValueError('invalid_reference')
        def validate_provenance(value):
            if not isinstance(value, dict) or any(k not in (*allowed, 'id', 'imported_asset') for k in value):
                raise ValueError('invalid_reference')
            if value.get('purpose', 'baseline') not in ('baseline', 'trusted-reference', 'published-reference'):
                raise ValueError('invalid_reference')
            for k in ('source_note', 'endpoint_host', 'model', 'method', 'protocol'):
                if k in value and not isinstance(value[k], str):
                    raise ValueError('invalid_reference')
            for k in ('generation', 'contrast', 'request_profile'):
                if value.get(k) is not None and not isinstance(value[k], dict):
                    raise ValueError('invalid_reference')
            nested = {'generation': ('rounds','quota','layout_passes','batch_size'),
                      'contrast': ('endpoint_host','model','protocol'),
                      'request_profile': ('mode','protocol','layout','temperature','system_prompt','thinking')}
            for k, fields in nested.items():
                if value.get(k) is not None and any(f not in fields for f in value[k]):
                    raise ValueError('invalid_reference')
        validate_provenance(metadata)
        records = []
        for cal in calibrations:
            if not isinstance(cal, dict):
                raise ValueError('invalid_reference')
            n, h, env = cal.get('total'), cal.get('hamming'), cal.get('environment')
            if (cal.get('reference') != ref_id or type(n) is not int or type(h) is not int
                    or not 0 <= h < n <= len(ref['probes']) or n / len(ref['probes']) < .5
                    or not isinstance(env, dict) or env.get('mode') not in ('api', 'manual')
                    or not isinstance(cal.get('method'), str) or not isinstance(cal.get('source'), str)
                    or not isinstance(cal.get('created'), str) or not isinstance(cal.get('id'), str)):
                raise ValueError('invalid_reference')
            if cal['method'] == METHOD and (env.get('input_profile') == 'paste-v1' or env != environment(env['mode'], env)
                    or (env['mode'] == 'manual' and any(env.get(k) in ('', 'unknown') for k in ('client','reasoning','context','tools','layout')))):
                raise ValueError('invalid_reference')
            if 'provenance' in cal:
                validate_provenance(cal['provenance'])
            fields = ('reference', 'environment', 'method', 'total', 'hamming', 'source',
                      'created', 'provenance', 'limitation')
            record = {k: cal[k] for k in fields if k in cal}
            # Remap IDs deterministically: importing never overwrites an existing
            # calibration, and repeated imports do not create duplicate records.
            record['id'] = 'imported-' + digest({'reference': ref_id, 'calibration': record})
            record['imported_asset'] = True
            records.append(record)
        meta = {k: metadata[k] for k in allowed if k in metadata}
        meta.update(id=ref_id, imported_asset=True)
        with self.lock:
            try:
                self.db.execute('BEGIN')
                items = [('generated_reference', {'id': ref_id, 'reference_data': ref}),
                         ('reference_metadata', meta)] + [('calibration', c) for c in records]
                for kind, item in items:
                    self.db.execute('INSERT OR IGNORE INTO items VALUES (?,?,?)',
                                    (kind, item['id'], json.dumps(item, ensure_ascii=False, allow_nan=False)))
                self.db.commit()
            except Exception:
                self.db.rollback()
                raise
            self.refs[ref_id] = ref
            if ref_id not in self.bundled_ids:
                self.generated_ids.add(ref_id)
        return ref_id

    def calibrate(self, ref_id, values, env, source, provenance=None):
        ref = self.reference(ref_id)
        item = self.prepare_calibration(ref_id, ref, values, env, source)
        if provenance:
            item['provenance'] = provenance
        self.put('calibration', item)
        return self.public_calibration(item)

    @staticmethod
    def prepare_calibration(ref_id, ref, values, env, source):
        if env.get('input_profile') in PASTE_PROFILES:
            raise ValueError('environment_unknown')
        row = score(values, ref)
        total = row['total']
        if total / len(ref['probes']) < .5 or row['hamming'] >= total:
            raise ValueError('calibration_insufficient')
        if env['mode'] == 'manual' and any(env.get(k) in ('', 'unknown') for k in ('client', 'reasoning', 'context', 'tools', 'layout')):
            raise ValueError('environment_unknown')
        item = {'id': str(uuid.uuid4()), 'reference': ref_id, 'environment': env,
                'method': METHOD, 'total': total, 'hamming': row['hamming'],
                'source': source, 'created': now()}
        return item

    def publish_generated(self, ref, values, env, source, metadata=None):
        """Publish reference JSON and its calibration in one SQLite transaction.

        Keeping both in SQLite avoids a second filesystem commit point. Export
        remains ordinary reference JSON; no incomplete build enters the catalog.
        """
        self.validate_reference(ref)
        ref_id = digest(ref)
        calibration = self.prepare_calibration(ref_id, ref, values, env, source)
        record = {'id': ref_id, 'reference_data': ref}
        if metadata:
            calibration['provenance']=metadata
        with self.lock:
            try:
                self.db.execute('BEGIN')
                for kind, item in (('generated_reference', record), ('calibration', calibration)):
                    self.db.execute('INSERT OR REPLACE INTO items VALUES (?,?,?)',
                        (kind, item['id'], json.dumps(item, ensure_ascii=False, allow_nan=False)))
                if metadata:
                    self.db.execute('INSERT OR REPLACE INTO items VALUES (?,?,?)',('reference_metadata',ref_id,json.dumps(dict(metadata,id=ref_id),ensure_ascii=False,allow_nan=False)))
                self.db.commit()
            except Exception:
                self.db.rollback()
                raise
            self.refs[ref_id] = ref
            self.generated_ids.add(ref_id)
        return ref_id, self.public_calibration(calibration)

    @staticmethod
    def public_calibration(item):
        return {k: item[k] for k in ('id', 'reference', 'environment', 'method', 'source', 'created','provenance','limitation') if k in item}

    def public_report(self, report):
        """Expose continuous comparison metrics, never an identity verdict.

        Old reports are projected from their saved diagnostic, without rerunning
        against a newer reference or changing the historical record.
        """
        result = {k: v for k, v in report.items() if k != 'match'}
        result['metrics'] = None
        try:
            stats = self.get('diagnostic', report['id']).get('statistics') or {}
            n, errors = stats.get('total', 0), stats.get('hamming', 0)
            sn, se = stats.get('self_total', 0), stats.get('self_hamming', 0)
            if report['status'] == 'complete' and n > 0 and sn > 0 and 0 <= errors <= n and 0 <= se <= sn:
                # The legacy verdict rounds p0. Display colour uses the full
                # precision bound instead, including the all-errors endpoint.
                p0 = 1.0 if se == sn else float(kbf.clopper_pearson_p0(se, sn))
                if math.isfinite(p0) and stats.get('target_coverage', 0) >= .5 and stats.get('self_coverage', 0) >= .5:
                    error_rate = errors / n
                    result['metrics'] = {'matching_rate': 1-error_rate, 'error_rate': error_rate,
                        'cp99_p0': p0, 'above_threshold': error_rate > p0,
                        'compared': n, 'reference_compared': sn}
        except (ValueError, KeyError, TypeError):
            pass
        return result

    def evaluate(self, ref_id, values, env, calibration_id=None, entry='manual', status='complete', usage=None, details=None, connection_info=None):
        ref = self.reference(ref_id)
        public = {'id': str(uuid.uuid4()), 'reference': ref_id, 'model': ref['reference_model'],
                  'version': ref_id[:12], 'method': METHOD, 'created': now(), 'entry': entry,
                  'environment': env, 'status': status, 'match': None,
                  'valid': sum(v is not None for v in values), 'total': len(ref['probes']),
                  'calibration': calibration_id, 'usage': usage, 'integrity': details,
                  'connection': connection_info}
        internal = None
        if status == 'complete':
            if public['valid'] / public['total'] < .5:
                public['status'] = 'insufficient_answers'
            else:
                cal = self.resolve_calibration(ref_id, env, calibration_id)
                if not cal:
                    public['status'] = 'needs_calibration'
                elif cal['reference'] != ref_id or cal['environment'] != env or cal['method'] != METHOD:
                    public['status'] = 'environment_mismatch'
                else:
                    public['calibration'] = cal['id']
                    public['calibration_source'] = cal['source']
                    public['baseline_purpose']=cal.get('provenance',{}).get('purpose','published-reference' if cal['source'].startswith('published-') else 'trusted-reference')
                    public['limitation'] = cal.get('limitation')
                    calibrated = dict(ref)
                    calibrated['target_results'] = {ref['reference_model'].split('/')[-1]:
                                                     {'total': cal['total'], 'hamming': cal['hamming']}}
                    internal = score(values, calibrated)
                    public['match'] = {'SAME': 'Match', 'DIFF': 'No match'}.get(internal.get('verdict'))
                    if public['match'] is None:
                        public['status'] = 'needs_calibration'
        self.put('diagnostic', {'id': public['id'], 'values': values, 'statistics': internal})
        return self.put('report', public)

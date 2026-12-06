"""Read-only settings views and bounded exports, including sanitized failed answers."""
import csv
import io
import json
import uuid
from datetime import datetime, timedelta, timezone
from diagnostics import FIELDS, ANSWER_FIELDS, MAX_FAILED_ANSWER_CHARS

MAX_EVENTS = 10000

def method(task, report=None):
    config = task.get('confirmed_settings') or {}
    if task.get('execution_profile') == 'codex-account-low-v1' or config.get('transport') == 'codex-account':
        return 'codex-account'
    if (task.get('connection') or {}).get('via_proxy'):
        return 'proxy'
    if (report or {}).get('entry') == 'manual':
        return 'manual'
    return 'api'

def log_path(app, identifier):
    identifier = str(uuid.UUID(identifier))
    app.store.get('task', identifier)
    path = app.store.root / 'logs' / ('task-' + identifier + '.jsonl')
    if path.is_symlink():
        raise ValueError('invalid_input')
    return path

def log_rows(app):
    rows = []
    for task in app.store.list('task'):
        try:
            path = log_path(app, task['id'])
            if not path.is_file():
                continue
        except (ValueError, OSError):
            continue
        usage = task.get('usage') or {}
        timing = task.get('timing') or {}
        rows.append({'id': task['id'], 'created': task.get('created'), 'status': task.get('status'),
                     'model': (task.get('connection') or {}).get('declared_model') or (task.get('confirmed_settings') or {}).get('model', ''),
                     'method': method(task), 'requests': usage.get('requests'),
                     'elapsed_ms': timing.get('elapsed_ms'), 'network_ms': timing.get('network_ms'),
                     'preflight': bool(task.get('preflight'))})
    return sorted(rows, key=lambda x: x.get('created') or '', reverse=True)[:100]

def read_log(app, identifier, limit=MAX_EVENTS):
    path = log_path(app, identifier)
    events, truncated = [], False
    if path.is_file():
        # Bound both reads and serialized event output. Skip incomplete active lines.
        with path.open('rb') as stream:
            raw = stream.read(8_100_001)
        if len(raw) > 8_100_000:
            raw = raw[:8_100_000]; truncated = True
        for line in raw.decode('utf-8', errors='replace').splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            if len(events) >= limit:
                truncated = True; break
            events.append({k: (v[:MAX_FAILED_ANSWER_CHARS if k=='raw_answer' else 500] if isinstance(v,str) else v) for k,v in event.items()
                           if k in FIELDS | {'event','time','offset_ms'} and (k not in ANSWER_FIELDS or event.get('event')=='failed_answer') and isinstance(v,(str,int,float,bool,type(None)))})
    return {'id': identifier, 'available': path.is_file(), 'events': events, 'truncated': truncated}

def logs_export(app, data):
    ids = [data['id']] if data.get('id') else [x['id'] for x in log_rows(app)]
    rows, remaining = [], MAX_EVENTS
    for identifier in ids:
        if remaining <= 0:
            break
        detail = read_log(app, identifier, remaining)
        rows.append(detail); remaining -= len(detail['events'])
    return {'format':'modelmonitor-logs-v1', 'created':datetime.now(timezone.utc).isoformat(),
            'logs':rows, 'truncated':len(rows)<len(ids) or any(x['truncated'] for x in rows), 'event_limit':MAX_EVENTS}

def history_export(app, data):
    if data.get('range', 'all') not in ('all', '30') or data.get('format', 'json') not in ('json','csv'):
        raise ValueError('invalid_input')
    reports = {r['id']: app.public_report(r) for r in app.store.list('report')}
    tasks = [app.public_task(t) for t in app.store.list('task')]
    linked = {t.get('report') for t in tasks}
    pairs = [(t, reports.get(t.get('report'), {})) for t in tasks if not t.get('consumed_by') and not t.get('resumed_by')]
    pairs += [({}, report) for identifier, report in reports.items() if identifier not in linked]
    cutoff = datetime.now(timezone.utc) - timedelta(days=30)
    rows = []
    for task, report in pairs:
        created = task.get('created') or report.get('created')
        if data.get('range') == '30':
            try:
                dt = datetime.fromisoformat(created.replace('Z', '+00:00'))
                if dt.tzinfo is None: dt = dt.replace(tzinfo=timezone.utc)
                if dt < cutoff: continue
            except (ValueError, TypeError, AttributeError): continue
        status = task.get('status') or report.get('status')
        if data.get('include_failed', True) is False and status != 'complete': continue
        usage = task.get('usage') or report.get('usage') or {}
        metrics = report.get('metrics') or {}
        rows.append({'id': task.get('id') or report.get('id'), 'created': created, 'status':status,
                     'method':method(task,report), 'preflight':bool(task.get('preflight')),
                     'request_model':(task.get('connection') or report.get('connection') or {}).get('declared_model'),
                     'reference_model':report.get('model') or next((r['model'] for r in app.store.catalog() if r['id']==task.get('reference')), None),
                     'reference_id':task.get('reference') or report.get('reference'),
                     'error_rate':metrics.get('error_rate'), 'cp99_p0':metrics.get('cp99_p0'),
                     'valid':report.get('valid'), 'total':report.get('total'),
                     'requests':usage.get('requests'), 'tokens':usage.get('reported_tokens'),
                     'estimated_cost_usd':usage.get('estimated_cost'), 'price_source':'openrouter',
                     'price_model':usage.get('price_model'), 'price_date':usage.get('price_date'), 'not_a_bill':True})
    rows.sort(key=lambda row: row.get('created') or '', reverse=True)
    if data.get('format') == 'csv':
        stream = io.StringIO(newline='')
        fields=list(rows[0]) if rows else ['id','created','status','method','reference_model','error_rate','cp99_p0','estimated_cost_usd','price_source']
        writer=csv.DictWriter(stream, fieldnames=fields);writer.writeheader()
        # Spreadsheet exports must not interpret model identifiers as formulas.
        for row in rows:
            writer.writerow({k: ("'"+v if isinstance(v,str) and v.lstrip().startswith(('=','+','-','@','\t','\r')) else v) for k,v in row.items()})
        return {'content':'\ufeff'+stream.getvalue(), 'count':len(rows)}
    return {'format':'modelmonitor-history-v1', 'created':datetime.now(timezone.utc).isoformat(),
            'records':rows, 'count':len(rows), 'limitation':'Matching tests do not establish model identity or capability. Costs are OpenRouter estimates, not bills.'}

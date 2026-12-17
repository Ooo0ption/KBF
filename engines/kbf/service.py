"""Private stdio control channel. Only the Electron parent owns this pipe."""
from __future__ import annotations

import argparse
import collections
import contextlib
import io
import json
import math
import os
import sys
import threading
import time
import tempfile
import uuid
import copy
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from dataclasses import dataclass
from response_observation import observe_response
from pathlib import Path
from urllib.parse import urlsplit

import requests

from core import METHOD, Store, digest, environment, kbf, now, parse_answers, prompt
from connections import Recovery, Relay, endpoint_url
from pricing import Prices
from reference_sync import ReferenceSync
from diagnostics import TaskLog
from transport_pool import SessionPool, transport_key
from codex_worker import NativePool

from audit_budget import AuditBudget, make_budget, remaining, charge, output_key
import thinking_policy


def canonical_model(model):
    name = str(model or '').strip().lower().rsplit('/', 1)[-1]
    return {'deepseek-flash':'deepseek-v4.1-flash', 'deepseek-v4-flash':'deepseek-v4.1-flash',
            'claude-sonnet-4-6':'claude-sonnet-4.6', 'claude-opus-4-6':'claude-opus-4.6'}.get(name, name)


from task_control import TaskStop


def usage_locked(method):
    def locked(self,*args,**kwargs):
        with self.lock:return method(self,*args,**kwargs)
    return locked


@dataclass(frozen=True)
class Admission:
    stage: str
    reserve: int
    request: int


class Usage:
    def __init__(self, options, event=None):
        self.lock=threading.RLock()
        self.changed = threading.Condition(self.lock)
        self.forecast = AuditBudget(options['_audit_budget']) if options.get('_audit_budget') else None
        self.sample_output_left = None
        self.last_sample = None
        self.saw_thinking = False
        self.limited_reasoning = thinking_policy.limited(options.get("_verified_strategy"))
        self._request_state=threading.local()
        self.halt=threading.Event()
        self.limit_requests = int(options.get('request_limit', 100))
        self.limit_tokens = int(options.get('token_limit', 1000000 if options.get('transport')=='codex-account' else 500000))
        if not 1 <= self.limit_requests <= 10000 or not 1 <= self.limit_tokens <= 10_000_000:
            raise ValueError('invalid_budget')
        self.requests = self.reported = self.estimated = 0
        self.input = self.output = 0
        self.unknown = False
        self.missing_usage_events = 0
        self.prices_unknown = bool(options.get('contrast_id'))
        self.stages = {}
        self.stage = 'audit'
        self.pending_reserve = 0
        self.cancel = event or threading.Event()

    @property
    def stage(self):return getattr(self._request_state,'stage','audit')
    @stage.setter
    def stage(self,value):self._request_state.stage=value
    @property
    def pending_reserve(self):return getattr(self._request_state,'reserve',0)
    @pending_reserve.setter
    def pending_reserve(self,value):self._request_state.reserve=value
    @property
    def current_request(self):return getattr(self._request_state,'number',self.requests)

    @usage_locked
    def admit(self, payload):
        if self.cancel.is_set():
            raise TaskStop('cancelled')
        if self.halt.is_set():
            raise TaskStop('peer_failed')
        if self.sample_output_left is not None:
            key = output_key(payload)
            if self.sample_output_left <= 0 and self.unknown and not self.saw_thinking:
                raise TaskStop('forecast_unknown')
            if self.sample_output_left <= 0:
                raise TaskStop('thinking_limit' if self.saw_thinking else 'response_truncated')
            payload[key] = min(payload[key], self.sample_output_left)
        if self.forecast:
            # Near the cap, let an in-flight request settle before spending the
            # balance. Its reservation may be much larger than actual usage.
            while self.forecast.can_wait(payload):
                self.changed.wait(.1)
                if self.cancel.is_set():raise TaskStop('cancelled')
                if self.halt.is_set():raise TaskStop('peer_failed')
        reserve = len(json.dumps(payload, ensure_ascii=False).encode()) + int(
            payload.get(output_key(payload), 2000))
        if self.requests >= self.limit_requests or self.estimated + reserve > self.limit_tokens:
            raise TaskStop('budget_exhausted')
        if self.forecast:
            try:
                self.forecast.reserve(self.requests+1, payload)
            except TaskStop as exc:
                self.log_budget_stop(str(exc))
                raise
        self.requests += 1
        self._request_state.number=self.requests
        self.estimated += reserve  # Conservative reservation retained even when upstream omits usage.
        self.pending_reserve = reserve
        stage = self.stages.setdefault(self.stage, {'requests': 0, 'reported_tokens': 0})
        stage['requests'] += 1
        return Admission(self.stage,reserve,self.current_request)

    @usage_locked
    def mark_unknown(self, *, number=None, pause=False):
        if self.sample_output_left is not None and pause:
            self.sample_output_left = 0
        if self.forecast:
            self.forecast.unknown(self.current_request if number is None else number, pause=pause)
            self.changed.notify_all()
        self.unknown = True
        self.missing_usage_events += 1

    def log_budget_stop(self, reason):
        log = getattr(self, 'diagnostics', None)
        if log and self.forecast:
            tokens, usd = remaining(self.forecast.plan)
            log.emit('audit_paused', phase=self.stage, request=self.requests, reason=reason,
                     remaining_tokens=tokens, remaining_usd=usd)

    @usage_locked
    def check_forecast(self):
        if self.forecast and self.forecast.stop:
            self.log_budget_stop(self.forecast.stop)
            raise TaskStop(self.forecast.stop)

    @usage_locked
    def record(self, data, *, admission=None, successful=True, meta=None):
        # Native requests are admitted by the relay thread and settled by the
        # task thread. Carry their stage/reservation explicitly across that boundary.
        stage=admission.stage if admission is not None else self.stage
        reserve=admission.reserve if admission is not None else self.pending_reserve
        u = data.get('usage') or {}
        number = admission.request if admission is not None else self.current_request
        values = [u.get('prompt_tokens',u.get('input_tokens')), u.get('completion_tokens',u.get('output_tokens')),
                  u.get('cache_read_input_tokens',0), u.get('cache_creation_input_tokens',0),
                  u.get('total_tokens',0)] if isinstance(u,dict) else []
        if not values or any(type(x) is not int or x < 0 for x in values) or not sum(values[:4]):
            self.mark_unknown(number=number, pause=successful)
            self.pending_reserve = 0
            return
        inp = max(0, int(u.get('prompt_tokens', u.get('input_tokens', 0))))
        if 'input_tokens' in u:
            inp += max(0,int(u.get('cache_read_input_tokens',0))) + max(0,int(u.get('cache_creation_input_tokens',0)))
        out = max(0, int(u.get('completion_tokens', u.get('output_tokens', 0))))
        self.input += inp
        self.output += out
        self.reported += max(inp + out, int(u.get('total_tokens', 0)))
        self.stages[stage]['reported_tokens'] += max(inp + out, int(u.get('total_tokens', 0)))
        actual=max(inp + out,int(u.get('total_tokens',0)))
        if self.sample_output_left is not None:
            self.sample_output_left -= out
            self.last_sample = dict(input_tokens=inp, output_tokens=out, reported_tokens=actual)
        if self.forecast:
            self.forecast.settle(number, inp, out, actual)
            if successful and meta:
                # Stop waiting workers before releasing this request's hold.
                over = out > (meta.get('output_limit') or out)
                # Low/Minimal may vary per batch. The actual per-call limit and
                # the cumulative token and cost reservations still apply.
                unexpected = not self.limited_reasoning and out > self.forecast.plan['sample_output']
                if meta['thinking_state']=='detected' and (meta['truncated'] or over or unexpected):
                    self.forecast.stop = 'thinking_limit'
                elif meta['truncated'] or over:
                    self.halt.set()
            self.changed.notify_all()
        self.estimated = max(self.reported,self.estimated-reserve+actual)
        self.pending_reserve = 0

    @usage_locked
    def public(self, prices=None):
        prices = prices or {}
        a, b = prices.get('input_price'), prices.get('output_price')
        cost = None
        if a is not None and b is not None and not self.unknown and not self.prices_unknown:
            cost = (self.input * float(a) + self.output * float(b)) / 1_000_000
        return {**({'audit_budget': dict(self.forecast.plan)} if self.forecast else {}),
                'billing':'account-plan' if prices.get('transport')=='codex-account' else 'api', 'requests': self.requests, 'reported_tokens': self.reported,
                'reserved_tokens': self.estimated, 'unknown_usage': self.unknown,
                'request_limit':self.limit_requests,'token_limit':self.limit_tokens,
                'input_tokens':self.input,'output_tokens':self.output,
                'input_price_per_million':a,'output_price_per_million':b,
                'estimated_cost': cost, 'currency': 'USD', 'price_source': prices.get('price_source','unknown'),
                **{k:prices.get(k) for k in ('price_model','price_basis','price_date')},'not_a_bill':True,
                'stages': copy.deepcopy(self.stages)}


LOCAL = threading.local()


class StrategyRejected(Exception):
    """Try another request shape only when the control was rejected or ignored."""


class MeteredRequests:
    """Legacy generation and strategy-discovery calls share the same admission gate."""
    def __getattr__(self, name):
        return getattr(requests, name)

    def post(self, url, **kwargs):
        # Legacy discovery/enrollment owns its retries; do not multiply them.
        if getattr(LOCAL, 'stage', '') in ('strategy_probe','generation','contrast','layout_filter'):
            return self._post_once(url, **kwargs)
        # Admission, accounting and logs run for every attempt, including failures.
        for attempt in range(3):
            LOCAL.network_attempt = attempt + 1
            try:
                response = self._post_once(url, **kwargs)
            except requests.RequestException:
                if attempt == 2:
                    raise
                retry_wait('connection_failed', attempt)
            else:
                if response.status_code not in (429, 500, 502, 503, 504) or attempt == 2:
                    return response
                retry_wait('rate_limited' if response.status_code == 429 else 'upstream_error', attempt)

    def _post_once(self, url, **kwargs):
        usage = getattr(LOCAL, 'usage', None)
        if usage is None:
            raise RuntimeError('network_without_budget')
        payload = kwargs.get('json', {})
        contrast_model=getattr(LOCAL,'contrast_model',None)
        usage.stage = 'contrast' if contrast_model and payload.get('model') == contrast_model else getattr(LOCAL, 'stage', 'audit')
        usage.admit(payload)
        progress=getattr(LOCAL,'progress',None)
        if progress:
            progress(usage.stage)
        log=getattr(LOCAL,'diagnostics',None)
        if log and usage.stage=='strategy_probe' and usage.sample_output_left is None:
            strategy=next((name for name,yes in [('reasoning_none',payload.get('reasoning',{}).get('effort')=='none'),('reasoning_minimal',payload.get('reasoning',{}).get('effort')=='minimal'),('thinking_disabled',payload.get('thinking',{}).get('type')=='disabled'),('enable_thinking_false',payload.get('enable_thinking') is False)] if yes),'other')
            log.emit('strategy_attempt',phase=usage.stage,strategy=strategy,request=usage.current_request)
        kwargs['allow_redirects'] = False
        kwargs['timeout'] = (10, 120 if getattr(LOCAL, 'batch_size', 10) > 10 and usage.stage != 'strategy_probe' else 30)
        if getattr(LOCAL,'proxy_base',None) and url.startswith(LOCAL.proxy_base+'/'):
            kwargs['headers']={**kwargs.get('headers',{}),'X-ModelMonitor-Probe':'1'}
        if (not getattr(LOCAL,'via_proxy',False) and getattr(LOCAL,'auth_scheme',None)=='bearer'
                and url==getattr(LOCAL,'auth_endpoint',None)
                and any(v in (LOCAL.auth_key,'Bearer '+LOCAL.auth_key) for k,v in kwargs.get('headers',{}).items() if k.lower() in ('x-api-key','authorization'))):
            headers={k:v for k,v in kwargs.get('headers',{}).items() if k.lower() not in ('x-api-key','authorization')}
            headers['Authorization']='Bearer '+LOCAL.auth_key
            kwargs['headers']=headers
        log=getattr(LOCAL,'diagnostics',None)
        started=time.perf_counter();status=None;headers_ms=None;error=None
        metadata=dict(phase=usage.stage,request=usage.current_request,batch=getattr(LOCAL,'batch',None),attempt=getattr(LOCAL,'attempt',None),network_attempt=getattr(LOCAL,'network_attempt',1),batch_size=getattr(LOCAL,'batch_size',None))
        if log:log.emit('http_start',**metadata)
        try:
            pool = getattr(LOCAL, 'session_pool', None)
            if pool is not None:
                key = transport_key(LOCAL.session_scope, url, kwargs.get('headers', {}))
                lease = pool.borrow(key)
            else:
                lease = contextlib.nullcontext((getattr(LOCAL, 'session', None), False))
            with lease as (session, reused):
                metadata['session_reused'] = reused
                if session:
                    response = session.post(url, stream=True, **kwargs)
                    headers_ms = round((time.perf_counter()-started)*1000, 2)
                    status = response.status_code
                    try:
                        response.content
                    finally:
                        response.close()
                else:
                    response = requests.post(url, **kwargs)
                status = response.status_code
        except requests.RequestException as exc:
            error=type(exc).__name__;usage.mark_unknown()
            raise
        finally:
            if log:
                elapsed=round((time.perf_counter()-started)*1000,2)
                log.emit('http_end',**metadata,status=status,error_type=error,elapsed_ms=elapsed,headers_ms=headers_ms,body_ms=round(elapsed-headers_ms,2) if headers_ms is not None else None)
        try:
            response_data=response.json()
            if not isinstance(response_data,dict):raise ValueError('upstream_error')
            meta=observe_response(response_data,payload.get(output_key(payload)))
            usage.record(response_data, successful=status < 300, meta=meta)
            LOCAL.response_meta=meta
            if log:log.emit('response_meta',**metadata,**meta)
            if log:log.emit('usage',phase=usage.stage,request=usage.current_request,input_tokens=usage.input,output_tokens=usage.output)
        except (ValueError, TypeError):
            usage.mark_unknown(pause=status < 300)
        if response.status_code in (401, 403):
            raise TaskStop('authentication_failed')
        # Trying more reasoning parameters cannot repair a missing route.
        if response.status_code == 404:
            raise TaskStop('endpoint_not_found')
        if response.status_code == 405:
            raise TaskStop('endpoint_method_not_allowed')
        if response.status_code in (400, 422) and usage.sample_output_left is not None:
            raise StrategyRejected('unsupported_parameter')
        if response.status_code in (400, 415, 422) and getattr(LOCAL, 'stage', '') != 'strategy_probe':
            raise TaskStop('protocol_incompatible')
        return response


kbf.requests = MeteredRequests()

class TracedTime:
    def __getattr__(self,name):return getattr(time,name)
    def sleep(self,seconds):
        usage=getattr(LOCAL,'usage',None);log=getattr(LOCAL,'diagnostics',None)
        if not usage:return time.sleep(seconds)
        started=time.perf_counter();cancelled=usage.cancel.wait(seconds)
        if log:log.emit('retry_wait',phase=getattr(LOCAL,'stage','unknown'),requested_ms=seconds*1000,elapsed_ms=round((time.perf_counter()-started)*1000,2))
        if cancelled:raise TaskStop('cancelled')
kbf.time=TracedTime()


def retry_wait(reason, attempt):
    usage=getattr(LOCAL,'usage',None)
    if usage and usage.halt.is_set():raise TaskStop('peer_failed')
    progress = getattr(LOCAL, 'progress', None)
    log = getattr(LOCAL, 'diagnostics', None)
    if log:
        log.emit('batch_retry', batch=getattr(LOCAL,'batch',None), attempt=attempt+2, reason=reason)
    if progress:
        progress('retry_wait')
    # Bounded and cancellable; retries share the original task budget.
    kbf.time.sleep((3, 6)[attempt] if reason == 'rate_limited' else (1, 3)[attempt])



def batches(probes, size=10):
    if size == 100:
        indexed = list(enumerate(probes))
        return [indexed[i:i+size] for i in range(0, len(indexed), size)]
    groups = collections.defaultdict(list)
    for i, p in enumerate(probes):
        groups[p['domain']].append((i, p))
    return [group[i:i+10] for _, group in sorted(groups.items()) for i in range(0, len(group), 10)]


class App:
    def __init__(self, data, bundled, home=None, codec=None, codex_mock_upstream=None):
        self.codex_mock_upstream=codex_mock_upstream
        self.store = Store(data, bundled)
        self.reference_sync = ReferenceSync(self.store)
        self.prices = Prices(self.store.root, refresh=home is None)
        os.environ['MODELMONITOR_GENERATED_DIR'] = str(self.store.root / 'generated-work')
        self.recovery = Recovery(data, home, **({'codec': codec} if codec else {}))
        from local_connections import LocalConnections
        self.local_connections = LocalConnections(self.recovery)
        self.tasks = {}
        self.worker_lock = threading.Lock()
        self.sessions = SessionPool()
        self.probe_workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix='probe')
        self.native = NativePool()
        self.relay = None
        for task in self.store.list('task'):
            if task['status'] == 'running':
                task['status'] = 'interrupted'
                if task.get('usage'):
                    task['usage'].update(unknown_usage=True,estimated_cost=None)
                self.store.put('task', task)

    def calibrations(self):
        return [self.store.public_calibration(c) for c in self.store.list('calibration')
                if c.get('source') != 'reference-self-test']

    def manual(self, data, calibrate=False):
        ref_id = data['reference']
        ref = self.store.reference(ref_id)
        session = self.store.get('manual_session', data['session']) if data.get('session') else None
        if session and session['reference'] != ref_id:
            raise ValueError('session_reference_mismatch')
        values, info = parse_answers(data.get('text', ''), ref['probes'])
        if data.get('check_only'):
            return info
        paste_only = data.get('input_profile') in ('paste-v1', 'paste-v2')
        env = environment('manual', {'input_profile':data['input_profile']} if paste_only else data.get('environment'))
        if info['blocked']:
            raise ValueError('numbering_conflict')
        if calibrate:
            if paste_only:
                raise ValueError('environment_unknown')
            if data.get('trusted') is not True:
                raise ValueError('trusted_source_required')
            if not str(data.get('source_note','')).strip():
                raise ValueError('source_basis_required')
            return self.store.calibrate(ref_id, values, env, 'user-confirmed-manual-reference',
                {'purpose':'trusted-reference','source_note':str(data.get('source_note','user-attested'))[:1000]})
        result = self.store.evaluate(ref_id, values, env, None if paste_only else data.get('calibration'), details=info,
            connection_info=None if paste_only else {'declared_model': str(data.get('declared_model') or 'unknown')[:160]})
        if session:
            result['manual_task'] = session['id']
            self.store.put('report', result)
        return result

    @staticmethod
    def preparation_binding(data):
        return digest({k: data.get(k) for k in ('base_url','model','protocol','api_key','auth_scheme','reference','via_proxy','local_id','configuration_id','transport','batch_size','calibration','thinking','provider')})

    def resume_parent(self, data):
        if not data.get('resume_from'):
            return None
        task = self.store.get('task', data['resume_from'])
        if (data.get('kind', 'audit') != 'audit' or data.get('preflight') or
                task.get('kind') != 'audit' or task.get('preflight') or task.get('resumed_by') or
                task.get('status') not in ('connection_failed','upstream_error','rate_limited','cancelled',
                                          'interrupted','budget_exhausted','numbering_conflict','response_truncated','thinking_limit') or
                task.get('resume_binding') != self.preparation_binding(data) or
                task.get('confirmed_settings', {}).get('method') != METHOD or
                task.get('origin') != data.get('task_origin', 'api')):
            raise ValueError('resume_changed')
        return task

    def checkpoint(self, task, vals, completed, usage, config):
        # Values, completed indices and usage are committed together. A crash can
        # never leave a batch marked complete without its answers.
        self.store.put('partial', {'id':task['id'], 'values':vals,
                       'completed':sorted(completed), 'usage':usage.public(config)})
        task['usage'] = usage.public(config)
        self.store.put('task', task)

    def resume_state(self, task, ref):
        if not task.get('resume_from'):
            return [None] * len(ref['probes']), set()
        checkpoint = self.store.get('partial', task['resume_from'])
        return list(checkpoint['values']), set(checkpoint.get('completed', []))

    def preparation(self, data):
        if not data.get('preparation_id'):
            return None
        task = self.store.get('task', data['preparation_id'])
        if (not task.get('preflight') or task.get('preparation_binding') != self.preparation_binding(data)
                or task['status'] == 'running' or task.get('consumed_by')):
            raise ValueError('preparation_changed')
        if not data.get('preflight') and (task['status'] != 'complete' or not task.get('sample_usage')):
            raise ValueError('preparation_required')
        return task

    def priced(self,data):
        data = dict(data, batch_size=10, concurrency=2 if data.get('kind','audit')=='audit' and data.get('transport')!='codex-account' else 1)
        ref=None
        if data.get('reference'):
            try:ref=self.store.reference(data['reference'])['reference_model']
            except ValueError:pass
        return {**data,**self.prices.quote(data.get('model'),ref)}

    def public_task(self,task):
        row=dict(task)
        effort=thinking_policy.EFFORTS.get(task.get('thinking_strategy'))
        if effort:row['requested_effort']=effort
        row.pop('resume_binding', None)
        row.pop('preparation_binding', None)
        row['resumable'] = bool(task.get('resume_binding') and task.get('confirmed_settings',{}).get('batch_size')==10 and not task.get('resumed_by') and task['status'] in ('connection_failed','upstream_error','rate_limited','cancelled','interrupted','budget_exhausted','numbering_conflict','response_truncated','thinking_limit'))
        config={**(task.get('confirmed_settings') or {}),'reference':task.get('reference')}
        if task.get('usage') and task['usage'].get('price_source')!='openrouter':
            config=self.priced(config);u=dict(task['usage']);a,b=config['input_price'],config['output_price']
            cost=None
            if a is not None and b is not None and not u.get('unknown_usage',True) and not config.get('contrast'):
                cost=(u.get('input_tokens',0)*a+u.get('output_tokens',0)*b)/1e6
            u.update(estimated_cost=cost,not_a_bill=True,input_price_per_million=a,output_price_per_million=b,**{k:config[k] for k in ('price_source','price_model','price_basis','price_date')})
            row['usage']=u;row['confirmed_settings']={**(task.get('confirmed_settings') or {}),**{k:config[k] for k in ('input_price','output_price','price_source','price_model','price_basis','price_date')}}
        return row

    def public_report(self,report):
        row=self.store.public_report(report)
        if row.get('usage') and row['usage'].get('price_source')!='openrouter':
            linked=next((t for t in self.store.list('task') if t.get('report')==row['id']),None)
            if linked:row['usage']=self.public_task(linked)['usage']
            else:
                row['usage']={**row['usage'],'estimated_cost':None,'price_source':'openrouter','price_basis':'unavailable','not_a_bill':True}
        return row

    def audit_plan(self, data, prepared, parent, prices, sample_known):
        """Bind a quote to the server-owned preflight and all its continuations."""
        if data.get('kind', 'audit') != 'audit':
            return None, None
        native = data.get('transport') == 'codex-account'
        previous = (parent or {}).get('usage') or {}
        if parent:
            settings = parent.get('confirmed_settings', {})
            plan = previous.get('audit_budget') or settings.get('audit_budget')
            if plan:
                if prices != [settings.get('input_price'), settings.get('output_price')]:
                    return None, 'forecast_changed'
                return dict(plan), None
            # Migrate existing desktop checkpoints using the original sample,
            # original number of batches and cumulative metered usage.
            tasks = {t['id']: t for t in self.store.list('task')}
            original, seen = parent, set()
            while original.get('resume_from'):
                if original['id'] in seen or original['resume_from'] not in tasks:
                    return None, 'forecast_unknown'
                seen.add(original['id'])
                original = tasks[original['resume_from']]
            prepared = next((t for t in tasks.values() if t.get('preflight') and
                             t.get('consumed_by') == original['id']), None)
            if prepared:
                old = original.get('confirmed_settings', {})
                if prices != [old.get('input_price'), old.get('output_price')]:
                    return None, 'forecast_changed'
                sample_known = not (prepared.get('sample_usage') or {}).get('unknown_usage', True)
        if not prepared:
            if parent and (native or 'preflight_sample' in previous.get('stages', {})):
                return None, 'forecast_unknown'
            # Direct jobs without a preflight use the explicit request/token caps.
            return None, None
        sample = prepared.get('sample_usage') or {}
        probes = self.store.reference(data['reference'])['probes']
        groups = batches(probes, data['batch_size'])
        count = len(groups)
        factor = max(count, len(probes) / max(1, prepared.get('sample_probe_count', 10)))
        # Do not multiply a paid formatting retry by every group in the audit.
        basis = sample.get('last_request') if not parent and sample_known else None
        plan = make_budget({**(basis or sample), 'unknown_usage': not sample_known}, factor, prices, native)
        if not plan:
            return None, 'forecast_unknown'
        if not native:
            plan['sample_prompt_bytes'] = len(prompt([probe for _, probe in groups[0]]).encode('utf-8'))
        if parent:
            initial = prepared.get('usage') or {}
            if previous.get('unknown_usage', True) or initial.get('unknown_usage', True):
                return None, 'forecast_unknown'
            delta = [previous[k] - initial[k] for k in ('input_tokens','output_tokens','reported_tokens')]
            if min(delta) < 0 or delta[2] < sum(delta[:2]):
                return None, 'forecast_unknown'
            charge(plan, *delta)
        return plan, None

    def estimate(self, data):
        data=self.priced(data)
        kind = data.get('kind', 'audit')
        if data.get('transport')=='codex-account' and (not data.get('local_id') or kind not in ('audit','check') or data.get('via_proxy')):
            raise ValueError('unsupported_action')
        parent = self.resume_parent(data)
        prepared = None if parent else self.preparation(data)
        if data.get('preflight') and (kind != 'check' or data.get('via_proxy') or not data.get('reference')):
            raise ValueError('unsupported_action')
        if kind not in ('audit', 'calibrate', 'generate', 'check'):
            raise ValueError('unsupported_action')
        origin = data.get('task_origin') or ('maintenance' if kind in ('generate','calibrate') else 'clients' if data.get('via_proxy') else 'api')
        if (origin not in ('api','clients','maintenance','local') or
            (origin in ('api','local') and (data.get('via_proxy') or kind not in ('audit','check'))) or
            (origin == 'clients' and (not data.get('via_proxy') or kind not in ('audit','check'))) or
            (origin == 'maintenance' and kind not in ('generate','calibrate'))):
            raise ValueError('task_origin_mismatch')
        if kind != 'generate' and kind != 'check' and not data.get('reference'):
            raise ValueError('reference_required')
        n = 1 if kind == 'check' else len(batches(self.store.reference(data['reference'])['probes'], data['batch_size'])) if kind != 'generate' else None
        if parent:
            checkpoint = self.store.get('partial', parent['id'])
            completed = set(checkpoint.get('completed', []))
            n = sum(not all(i in completed for i, _ in group) for group in batches(self.store.reference(data['reference'])['probes'], data['batch_size']))
        usage = Usage(data)
        if parent and (parent.get('usage') or {}).get('audit_budget'):
            settings = parent['confirmed_settings']
            if usage.limit_requests > settings['request_limit'] or usage.limit_tokens > settings['token_limit']:
                raise ValueError('resume_changed')
        if data.get('base_url'):
            endpoint_url(data['base_url'],data.get('protocol','openai-chat'))
        if data.get('via_proxy'):
            if not self.relay:
                raise ValueError('proxy_not_running')
            if any(data.get(k)!=self.relay.config.get(k) for k in ('protocol','model')) or data.get('base_url','').rstrip('/')!=self.relay.config['base_url'].rstrip('/'):
                raise ValueError('proxy_connection_mismatch')
            if kind != 'check':
                clients = self.recovery.inspect()
                if not clients['recovery_pending']:
                    raise ValueError('client_not_taken_over')
                if not clients['configuration_intact']:
                    raise ValueError('client_configuration_changed')
                if self.proxy_status().get('client_model_changed'):
                    raise ValueError('client_model_changed')
            if kind == 'audit':
                reference_model = self.store.reference(data['reference'])['reference_model']
                if canonical_model(data['model']) != canonical_model(reference_model) and data.get('reference_confirmed') is not True:
                    raise ValueError('reference_model_confirmation_required')
        if kind == 'generate':
            for key,lo,hi,default in [('generation_rounds',1,3,1),('generation_quota',5,40,20),('layout_passes',0,2,0)]:
                if not lo <= int(data.get(key,default)) <= hi:
                    raise ValueError('invalid_generation_options')
        prices = [data.get('input_price'), data.get('output_price')]
        for price in prices:
            if price is not None and (not math.isfinite(float(price)) or float(price) < 0):
                raise ValueError('invalid_price')
        # No price call, endpoint probe, or model request occurs here.
        safe = {k: data.get(k) for k in ('reference','kind','base_url','model','protocol','request_limit','token_limit',
            'local_id','configuration_id','transport','auth_scheme','connection_id','calibration','contrast_id','via_proxy','input_price','output_price','purpose','source_note','layout_passes','generation_rounds','generation_quota','preflight','preparation_id','resume_from','batch_size','concurrency')}
        safe['key_digest'] = digest(str(data.get('api_key', '')))
        safe['task_origin'] = origin
        safe['reference_confirmed'] = data.get('reference_confirmed') is True
        if data.get('contrast'):
            contrast=data['contrast'];endpoint_url(contrast['base_url'],contrast['protocol'])
            safe['contrast_digest']=digest({k:contrast.get(k) for k in ('base_url','model','protocol','api_key')})
        baseline_available=True
        if kind=='audit':
            env=environment('codex-account', data) if data.get('transport')=='codex-account' else environment('api',data)
            cal=self.store.resolve_calibration(data['reference'],env,data.get('calibration'))
            baseline_available=bool(cal and cal['reference']==data['reference'] and cal['environment']==env and cal['method']==METHOD)
        spent = (parent or prepared or {}).get('usage') or {}
        remaining_requests = max(0, usage.limit_requests - spent.get('requests', 0))
        remaining_tokens = max(0, usage.limit_tokens - spent.get('reserved_tokens', 0))
        sample = (prepared or {}).get('sample_usage') or {}
        sample_known = not sample.get('unknown_usage', True)
        # Legacy single-request samples with a complete, positive token tally
        # were incorrectly tainted by earlier strategy failures. Recover only
        # that provable case; never erase an actual missing sample request.
        if sample.get('scope') is None and sample.get('requests') == 1:
            counts=[sample.get(k) for k in ('input_tokens','output_tokens','reported_tokens')]
            if all(type(v) is int and v>=0 for v in counts) and counts[2]>0 and sum(counts[:2])==counts[2]:
                sample_known = True
        plan, stop_reason = self.audit_plan(data, prepared, parent, prices, sample_known)
        projected_tokens, projected_cost = remaining(plan) if plan else (None, None)
        if plan:
            safe['audit_budget'] = plan
            if AuditBudget(plan).available_output() < min(plan['sample_output'], kbf.CLOZE_TOKENS_PER_QUESTION):
                stop_reason = 'forecast_limit'
        preparation_cost = ((spent.get('input_tokens', 0)*float(prices[0]) + spent.get('output_tokens', 0)*float(prices[1])) / 1_000_000
                            if spent and not spent.get('unknown_usage') and all(x is not None for x in prices) else None)
        return {'pause_reason':stop_reason, 'remaining_requests':remaining_requests, 'remaining_tokens':remaining_tokens,
                'projected_audit_tokens':projected_tokens, 'projected_audit_cost':projected_cost,
                'preparation_cost':preparation_cost, 'preparation_usage':spent,
                'budget_sufficient':not stop_reason and remaining_requests >= (n or 1) and remaining_tokens > 0 and (parent is not None or projected_tokens is None or remaining_tokens >= projected_tokens),
                'minimum_requests': n, 'request_limit': usage.limit_requests,
                'token_limit': usage.limit_tokens, 'estimated_ceiling_usd':
                usage.limit_tokens * max(map(float, prices)) / 1_000_000 if all(x is not None for x in prices) and not data.get('contrast_id') else None,
                'price_source': 'openrouter',
                **{k:data.get(k) for k in ('price_model','price_basis','price_date')},
                'not_a_bill': True, 'confirmation': digest(safe),
                'summary': {**({'audit_budget':plan} if plan else {}), **{k: safe[k] for k in ('reference','kind','base_url','model','protocol','via_proxy','input_price','output_price','local_id','configuration_id','transport','batch_size','resume_from','concurrency')},
                    **{k:data.get(k) for k in ('price_source','price_model','price_basis','price_date')},
                    'request_limit':usage.limit_requests, 'token_limit':usage.limit_tokens,
                    'purpose':data.get('purpose','trusted-reference'), 'source_note':str(data.get('source_note',''))[:1000] if kind in ('calibrate','generate') else '',
                    'method':METHOD, 'task_origin':origin, 'reference_model':self.store.reference(data['reference'])['reference_model'] if data.get('reference') and kind!='generate' else None,
                    'reference_confirmed':safe['reference_confirmed'], 'request_profile':environment('codex-account', data) if data.get('transport')=='codex-account' else environment('api',data), 'minimum_requests':n,
                    'generation':{'rounds':int(data.get('generation_rounds',1)), 'quota':int(data.get('generation_quota',20)),
                                  'layout_passes':int(data.get('layout_passes',0)), 'batch_size':10} if kind=='generate' else None,
                    'stages':(['strategy_probe','generation'] + (['contrast'] if data.get('contrast') else []) +
                              (['layout_filter'] if int(data.get('layout_passes',0)) else []) + ['calibration']) if kind=='generate' else
                             ['preflight_sample'] if data.get('preflight') else ['connection_check'] if kind=='check' else ['strategy_probe','calibration' if kind=='calibrate' else 'audit'],
                    'contrast':{k:data['contrast'].get(k) for k in ('base_url','model','protocol')} if data.get('contrast') else None},
                'strategy_requests': 'included-in-budget; endpoint-dependent',
                'baseline_available':baseline_available}

    def strategy(self, config, task=None):
        key = (endpoint_url(config['base_url'], config['protocol']), config['protocol'], config['model'])
        if config.get('kind','audit') in ('audit','check'):
            # Direct/relay audits have no saved preflight. Probe once under
            # the same policy, without changing the reference enrollment code.
            usage=LOCAL.usage
            previous=LOCAL.stage
            trial={'kind':'check','id':(task or {}).get('id'),'reference':config['reference']}
            try:
                self.preflight(trial,dict(config,preflight=True),usage,stage='strategy_probe')
                return trial['thinking_strategy']
            except (ValueError, TaskStop, requests.RequestException):
                if task is not None:
                    for field in ('failure_detail', 'thinking_evidence', 'response_observation'):
                        if field in trial:task[field]=trial[field]
                raise
            finally:
                usage.sample_output_left=None
                LOCAL.stage=previous
        if urlsplit(config['base_url']).hostname=='api.deepseek.com':
            # Documented native controls avoid unnecessary paid strategy probes.
            # https://api-docs.deepseek.com/guides/thinking_mode/
            return 'deepseek-responses-none-v1' if config['protocol']=='openai-responses' else 'thinking_disabled'
        if key not in kbf.THINKING_STRATEGY_CACHE:
            previous = LOCAL.stage
            LOCAL.stage = 'strategy_probe'
            try:
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    strategy = kbf.discover_thinking_strategy(config['protocol'], config['model'], key[0], config['api_key'], 0, allow_expanded=False)
                if strategy is None or strategy == kbf.BARE_EXPANDED_STRATEGY:
                    raise ValueError('protocol_incompatible')
                kbf.THINKING_STRATEGY_CACHE[key] = strategy
            finally:
                LOCAL.stage = previous
        return kbf.THINKING_STRATEGY_CACHE[key]

    @staticmethod
    def validation_event(task,usage,number,group,attempt,info,reason,terminal=False):
        detail={'batch':number,'attempt':attempt,'domain':group[0][1]['domain'],'batch_size':len(group),'reason':reason,
                'valid_count':info['valid'],'duplicate_count':len(info['duplicates']),'outside_count':len(info['outside']),
                'unnumbered_count':info['unnumbered'],'missing_count':len(info['missing'])}
        log=getattr(usage,'diagnostics',None)
        if log:log.emit('answer_validation',phase=usage.stage,**detail)
        if terminal:task['failure_detail']=detail

    @staticmethod
    def failed_answer(task,usage,number,group,attempt,text,reason,observation=None):
        log=getattr(usage,'diagnostics',None)
        if log:
            log.emit('failed_answer',phase=usage.stage,request=usage.current_request,
                batch=number,attempt=attempt,domain=group[0][1]['domain'],batch_size=len(group),
                reference=task.get('reference'),probe_indices=','.join(str(i+1) for i,_ in group),
                reason=reason,raw_answer=text,**(observation or {}))

    @staticmethod
    def alignment_hint(task,usage,number,group,attempt,info):
        task['alignment_hint_count']=task.get('alignment_hint_count',0)+1
        log=getattr(usage,'diagnostics',None)
        if log:log.emit('answer_alignment_hint',phase=usage.stage,batch=number,attempt=attempt,
                       domain=group[0][1]['domain'],reason='reference_similarity_only',valid_count=info['valid'])

    def _fetch_group(self, group, num, config, task, usage):
        from protocols import build_request
        LOCAL.batch_size=len(group)
        probes = [p for _, p in group]
        output_limit = kbf.CLOZE_TOKENS_PER_QUESTION * len(probes)
        best_values=None
        LOCAL.batch=num+1
        for attempt in range(2):
            LOCAL.attempt=attempt+1
            log=getattr(LOCAL,'diagnostics',None)
            if attempt and log:
                log.emit('batch_retry', batch=num+1, attempt=attempt+1, reason=retry_reason,
                         output_limit=output_limit)
            provider = kbf.auto_pin_provider(config['model'], config['base_url'], config['protocol'], explicit=config.get('provider') or None)
            headers, payload, extract, _, messages = build_request(config['protocol'], config['model'],
                kbf.TEST_SYS_PROMPT, prompt(probes), 0, output_limit, config['api_key'], provider)
            strategy = config.get('_verified_strategy') or self.strategy(config)
            if strategy in thinking_policy.EFFORTS:
                thinking_policy.apply_control(strategy, config, payload)
            elif task['kind'] in ('audit', 'check'):
                raise TaskStop('thinking_unavailable')
            else:
                kbf.apply_thinking_strategy(strategy, payload, messages)
            task['thinking_strategy'] = strategy
            unmetered_before = usage.missing_usage_events
            response = kbf.requests.post(endpoint_url(config['base_url'], config['protocol']), headers=headers, json=payload)
            if response.status_code >= 300:
                raise ValueError('authentication_failed' if response.status_code in (401, 403) else
                                 'rate_limited' if response.status_code == 429 else 'upstream_error')
            try:
                response_data=response.json()
            except ValueError as exc:
                raise ValueError('upstream_error') from exc
            if not isinstance(response_data,dict):
                raise ValueError('upstream_error')
            output_limit = payload.get(output_key(payload), output_limit)
            meta=observe_response(response_data, output_limit)
            task['response_observation']=meta
            thinking = meta['thinking_state'] == 'detected'
            if thinking: usage.saw_thinking = True
            try:
                text = ('\n'.join(b.get('text','') for b in response_data.get('content',[]) if b.get('type')=='text') if config['protocol']=='anthropic-messages' else extract(response_data)) or ''
                if not isinstance(text,str):raise ValueError('upstream_error')
            except (AttributeError,IndexError,KeyError,TypeError) as exc:
                raise ValueError('upstream_error') from exc
            if meta['truncated'] or (meta['response_output_tokens'] or 0) > output_limit:
                self.failed_answer(task,usage,num+1,group,attempt+1,text,'response_truncated',meta)
                # Do not spend another request raising a provider's output limit.
                if thinking:raise TaskStop('thinking_limit')
                if output_limit < kbf.CLOZE_TOKENS_PER_QUESTION * len(probes) and usage.forecast:
                    raise TaskStop('forecast_limit')
                raise ValueError('response_truncated')
            usage.check_forecast()
            if config.get('preflight') and meta['response_output_tokens'] is None:
                # The first successful but unmetered response cannot fund a retry.
                usage.sample_output_left = 0
            if thinking and config.get('preflight'):
                if not meta['response_output_tokens'] or usage.missing_usage_events != unmetered_before:
                    raise TaskStop('forecast_unknown')
                if not thinking_policy.limited(strategy):
                    if meta['output_limit_reached']:
                        raise TaskStop('thinking_limit')
                    raise StrategyRejected('thinking_detected')
            if text:
                task['connection_result']={'state':'usable','checked_at':now()}
            try:values, info = parse_answers(text, probes)
            except ValueError:
                self.failed_answer(task,usage,num+1,group,attempt+1,text,'invalid_answer',meta)
                raise
            if info['blocked']:
                reason='duplicate_numbers' if info['duplicates'] else 'outside_numbers' if info['outside'] else 'unnumbered_numbers'
                self.failed_answer(task,usage,num+1,group,attempt+1,text,reason,meta)
                self.validation_event(task,usage,num+1,group,attempt+1,info,reason,attempt==1)
                if attempt == 0:
                    retry_reason='numbering_conflict'
                    continue
                raise ValueError('numbering_conflict')
            valid_layout,issue=kbf.validate_batch(values,group,consensus_vals=[kbf.probe_consensus(p) for p in probes])
            if not valid_layout and issue.startswith('shifted'):
                if task['kind'] in ('audit','check'):
                    # Target disagreement is the measurement, not proof of
                    # malformed output. Explicit question IDs remain authoritative.
                    self.alignment_hint(task,usage,num+1,group,attempt+1,info)
                else:
                    # Preserve original reference-enrollment validation.
                    self.failed_answer(task,usage,num+1,group,attempt+1,text,'suspected_shift',meta)
                    self.validation_event(task,usage,num+1,group,attempt+1,info,'suspected_shift',attempt==1)
                    if attempt==0:
                        retry_reason='shifted_answers'
                        continue
                    raise ValueError('numbering_conflict')
            if best_values is None or sum(v is not None for v in values)>sum(v is not None for v in best_values):
                best_values=values
            task['_partial_values']=best_values
            if any(v is None for v in values):
                self.failed_answer(task,usage,num+1,group,attempt+1,text,'incomplete_answers',meta)
            if any(v is None for v in values) and attempt == 0:
                self.validation_event(task,usage,num+1,group,attempt+1,info,'incomplete_answers')
                retry_reason='incomplete_answers'
                continue
            break
        return best_values

    preflight_candidates = staticmethod(thinking_policy.candidates)

    def preflight(self, task, data, usage, stage='preflight_sample'):
        # A real group is both the compatibility probe and the pricing sample.
        # It never contributes answers to the subsequent independent audit.
        group=batches(self.store.reference(data['reference'])['probes'])[0]
        task['total']=1
        LOCAL.stage=stage
        # Parameter fallbacks share a single sample's output allowance.
        usage.sample_output_left = kbf.CLOZE_TOKENS_PER_QUESTION * len(group)
        for strategy in self.preflight_candidates(data):
            # A provider can silently ignore an off switch. Once that
            # happens, spend the remainder only on an explicit effort level.
            if usage.saw_thinking and not thinking_policy.limited(strategy):
                continue
            task['thinking_strategy']=strategy
            task.pop('response_observation', None)
            task.pop('thinking_evidence', None)
            before=usage.public(data)
            missing_before=usage.missing_usage_events
            trial={'kind':'check','id':task['id'],'reference':task['reference']}
            log=usage.diagnostics
            log.emit('strategy_attempt',phase=LOCAL.stage,strategy=strategy,request=usage.requests+1)
            try:
                values=self._fetch_group(group,0,dict(data,_verified_strategy=strategy),trial,usage)
            except StrategyRejected as exc:
                log.emit('strategy_rejected',phase=LOCAL.stage,strategy=strategy,reason=str(exc))
                continue
            finally:
                if trial.get('failure_detail'):task['failure_detail']=trial['failure_detail']
                if trial.get('response_observation'):
                    task['response_observation']=trial['response_observation']
                    task['thinking_evidence']=trial['response_observation']['thinking_state']
            if thinking_policy.limited(strategy) and any(v is None for v in values):
                raise ValueError('calibration_insufficient')
            if sum(v is not None for v in values)<len(group)*.5:
                raise ValueError('calibration_insufficient')
            if usage.cancel.is_set():raise TaskStop('cancelled')
            task.update({k:v for k,v in trial.items() if not k.startswith('_')})
            task['thinking_evidence']=trial['response_observation']['thinking_state']
            task['done']=1
            after=usage.public(data)
            task['sample_probe_count']=len(group)
            task['sample_usage']={k:after[k]-before[k] for k in ('requests','reported_tokens','input_tokens','output_tokens')}
            task['sample_usage'].update(unknown_usage=usage.missing_usage_events!=missing_before,scope='sample-only-v1')
            if usage.last_sample and task['sample_usage']['requests'] > 1:
                task['sample_usage']['last_request'] = usage.last_sample
            log.emit('strategy_selected',phase=stage,strategy=strategy,thinking_state=task['thinking_evidence'])
            return
        if usage.saw_thinking:
            raise TaskStop('thinking_unavailable')
        raise ValueError('protocol_incompatible')

    def collect(self, ref, config, task, usage):
        vals,completed=self.resume_state(task,ref)
        chunks=batches(ref['probes'],config['batch_size'])
        task['total']=len(chunks)
        task['done']=sum(all(i in completed for i,_ in g) for g in chunks)
        lock=getattr(LOCAL,'task_lock',threading.RLock())
        self.checkpoint(task,vals,completed,usage,config)
        strategy=config.get('_verified_strategy') or self.strategy(config,task)
        task['thinking_strategy']=strategy
        usage.limited_reasoning=thinking_policy.limited(strategy)
        config=dict(config,_verified_strategy=strategy)
        remaining=[(n,g) for n,g in enumerate(chunks) if not all(i in completed for i,_ in g)]
        concurrency=config.get('concurrency',1) if task['kind']=='audit' and not config.get('preflight') else 1
        context={k:v for k,v in LOCAL.__dict__.items() if k!='session'}
        def fetch(item):
            n,group=item
            local_task=dict(task,alignment_hint_count=0)
            try:
                if concurrency>1:
                    LOCAL.__dict__.update(context)
                values=self._fetch_group(group,n,config,local_task,usage)
                return n,group,values,local_task,None
            except BaseException as exc:
                usage.halt.set()
                return n,group,local_task.get('_partial_values'),local_task,exc
            finally:
                if concurrency > 1:
                    # Threads outlive tasks. Release auth, usage, log and progress references.
                    LOCAL.__dict__.clear()
        def commit(result):
            n,group,values,detail,error=result
            with lock:
                if values is not None:
                    for (i,_),v in zip(group,values):vals[i]=v
                if error is None:completed.update(i for i,_ in group)
                task['done']=sum(all(i in completed for i,_ in g) for g in chunks)
                if detail.get('connection_result',{}).get('state')=='usable':task['connection_result']=detail['connection_result']
                if detail.get('failure_detail'):task['failure_detail']=detail['failure_detail']
                task['alignment_hint_count']=task.get('alignment_hint_count',0)+detail.get('alignment_hint_count',0)
                if detail.get('response_observation'):
                    observation=detail['response_observation']
                    # A successful in-flight peer can finish after the failed group.
                    # Keep the truncation evidence that explains the saved task status.
                    if not (task.get('response_observation') or {}).get('truncated'):
                        task['response_observation']=observation
                    rank={'reported_zero':0,'unknown':1,'detected':2}
                    current=task.get('thinking_evidence','reported_zero')
                    task['thinking_evidence']=max(current,observation['thinking_state'],key=lambda v:rank[v])
                self.checkpoint(task,vals,completed,usage,config)
            return error
        if concurrency==1:
            for item in remaining:
                error=commit(fetch(item))
                if error:raise error
        else:
            pool = self.probe_workers
            # Refill a free slot as soon as its result is checkpointed. On
            # failure, drain in-flight answers without admitting new work.
            queue=iter(remaining)
            pending=set()
            failure=None
            try:
                while True:
                    while len(pending)<concurrency and not (failure or usage.halt.is_set() or usage.cancel.is_set()):
                        item=next(queue,None)
                        if item is None:break
                        pending.add(pool.submit(fetch,item))
                    if not pending:break
                    finished,pending=wait(pending,return_when=FIRST_COMPLETED)
                    for future in finished:
                        error=commit(future.result())
                        if error and str(error)!='peer_failed':failure=failure or error
            finally:
                # A failed checkpoint must not leave the next task sharing running work.
                if pending:
                    usage.halt.set()
                    wait(pending)
            if failure:raise failure
            if usage.cancel.is_set():raise TaskStop('cancelled')
        return vals

    def start(self, data):
        data=self.priced(data)
        if data.get('consent') is not True:
            raise ValueError('consent_required')
        estimate = self.estimate(data)
        if data.get('confirmation') != estimate['confirmation']:
            raise ValueError('confirmation_changed')
        if data.get('kind','audit')=='audit' and not estimate['baseline_available']:
            raise ValueError('needs_calibration')
        if (not data.get('api_key') and data.get('transport')!='codex-account') or not data.get('model'):
            raise ValueError('connection_required')
        endpoint_url(data['base_url'], data['protocol'])
        if data.get('kind') in ('calibrate', 'generate') and data.get('purpose', 'trusted-reference') == 'trusted-reference' and data.get('trusted') is not True:
            raise ValueError('trusted_source_required')
        if data.get('kind') in ('calibrate','generate') and data.get('purpose','trusted-reference')=='trusted-reference' and not str(data.get('source_note','')).strip():
            raise ValueError('source_basis_required')
        parent = self.resume_parent(data)
        prepared = None if parent else self.preparation(data)
        if data.get('transport')=='codex-account' and not data.get('preflight') and not prepared and not parent:
            raise ValueError('preparation_required')
        if estimate['pause_reason']:
            raise ValueError(estimate['pause_reason'])
        data = dict(data, _audit_budget=estimate['summary'].get('audit_budget'), _verified_strategy=None)
        if (prepared or parent) and not estimate['budget_sufficient']:
            raise ValueError('budget_exhausted')
        inherited = (parent or prepared or {}).get('thinking_strategy')
        if not data.get('preflight') and inherited and inherited not in thinking_policy.EFFORTS:
            # An old checkpoint cannot silently change its control or its quote.
            raise ValueError('thinking_unavailable')
        if not self.worker_lock.acquire(blocking=False):
            raise ValueError('task_running')
        if parent:
            data = dict(data, _preparation_usage=parent.get('usage') or {}, _verified_strategy=parent.get('thinking_strategy'))
        if prepared:
            data = dict(data, _preparation_usage=prepared['usage'], _verified_strategy=None if data.get('preflight') else prepared.get('thinking_strategy'))
        task = {'id': str(uuid.uuid4()), 'kind': data.get('kind', 'audit'), 'status': 'running', 'origin':estimate['summary']['task_origin'],
                'created': now(), 'done': 0, 'total': 0, 'usage': None, 'report': None,
                'connection_result':{'state':'not_checked'},
                'purpose': data.get('purpose','trusted-reference'),'reference':data.get('reference'),
                'confirmed_settings':estimate['summary'],'answer_validation_profile':'explicit-numbering-v2',
                'connection':{'declared_model':data['model'],'endpoint_host':urlsplit(data['base_url']).hostname,'protocol':data['protocol'],'via_proxy':bool(data.get('via_proxy'))}}
        if task['kind'] == 'audit':
            task['resume_binding'] = self.preparation_binding(data)
            task['resume_from'] = parent['id'] if parent else None
            partial = self.store.get('partial', parent['id']) if parent else {'values':[None]*len(self.store.reference(data['reference'])['probes']), 'completed':[]}
            self.store.put('partial', {**partial, 'id':task['id']})
        if parent:
            parent['resumed_by'] = task['id']
            self.store.put('task', parent)
        if data.get('preflight'):
            task.update(preflight=True, preparation_binding=self.preparation_binding(data))
        if prepared:
            prepared['consumed_by'] = task['id']
            self.store.put('task', prepared)
        self.tasks[task['id']] = threading.Event()
        self.store.put('task', task)
        started=self.public_task(task)
        threading.Thread(target=self.run, args=(task, dict(data)), daemon=True).start()
        return started

    def run(self, task, data):
        usage = Usage(data, self.tasks[task['id']])
        previous = data.get('_preparation_usage') or {}
        usage.requests = previous.get('requests', 0)
        usage.reported = previous.get('reported_tokens', 0)
        usage.estimated = previous.get('reserved_tokens', 0)
        usage.input = previous.get('input_tokens', 0)
        usage.output = previous.get('output_tokens', 0)
        usage.unknown = previous.get('unknown_usage', False)
        usage.stages = {k:dict(v) for k,v in previous.get('stages', {}).items()}
        if data.get('preflight'):
            usage.limit_requests = min(usage.limit_requests, usage.requests + (1 if data.get('transport')=='codex-account' else 5))
            usage.limit_tokens = min(usage.limit_tokens, usage.estimated + (100000 if data.get('transport')=='codex-account' else 10000))
        LOCAL.usage = usage
        LOCAL.batch_size = 10 if data.get('preflight') else data['batch_size']
        LOCAL.batch = None
        LOCAL.attempt = None
        LOCAL.session_pool = self.sessions
        LOCAL.session_scope = tuple(data.get(k) for k in ('protocol', 'configuration_id', 'local_id', 'connection_id', 'via_proxy'))
        log=TaskLog(self.store.root,task['id'],secrets=[data.get('api_key'),(data.get('contrast') or {}).get('api_key'),self.relay.token if data.get('via_proxy') and self.relay else None]);LOCAL.diagnostics=log
        usage.diagnostics=log
        log.emit('task_start',phase=task['kind'],model=data['model'],protocol=data['protocol'],endpoint_host=urlsplit(data['base_url']).hostname,transport=data.get('transport') or 'api',batch_size=LOCAL.batch_size,concurrency=data.get('concurrency',1))
        LOCAL.stage = 'connection_check' if task['kind'] == 'check' else 'calibration' if task['kind'] == 'calibrate' else 'audit'
        LOCAL.contrast_model = None
        LOCAL.auth_scheme=data.get('auth_scheme')
        LOCAL.auth_endpoint=endpoint_url(data['base_url'],data['protocol'])
        LOCAL.auth_key=data.get('api_key')
        LOCAL.via_proxy=bool(data.get('via_proxy'))
        LOCAL.proxy_base=self.relay.base if data.get('via_proxy') and self.relay else None
        LOCAL.task_lock=threading.RLock()
        task_lock=LOCAL.task_lock
        def progress(phase):
            with task_lock:
                progress_locked(phase)
        def progress_locked(phase):
            if task.get('phase')!=phase:log.emit('phase',phase=phase)
            task['timing']=log.summary()
            task['phase']=phase
            task['usage']=usage.public(data)
            self.store.put('task',task)
        LOCAL.progress=progress
        provenance={'purpose':data.get('purpose','trusted-reference'),'source_note':str(data.get('source_note',''))[:1000],
                    'endpoint_host':urlsplit(data['base_url']).hostname,'model':data['model'],
                    'method':METHOD,'protocol':data['protocol'],'request_profile':environment('codex-account', data) if data.get('transport')=='codex-account' else environment('api',data),
                    'generation':task['confirmed_settings'].get('generation'),
                    'contrast':{'endpoint_host':urlsplit(data['contrast']['base_url']).hostname,
                                'model':data['contrast']['model'],'protocol':data['contrast']['protocol']} if data.get('contrast') else None}
        ref_id = data.get('reference')
        vals = []
        try:
            if data.get('via_proxy'):
                if not self.relay:
                    raise ValueError('proxy_not_running')
                # The loopback listener explicitly serves /v1, independent of the provider URL.
                data = dict(data, base_url=self.relay.base + '/v1', api_key=self.relay.token)
            if data.get('transport')=='codex-account':
                from codex_jobs import run_account
                run_account(self,task,data,usage,progress)
            elif data.get('preflight'):
                self.preflight(task,data,usage)
            elif task['kind'] == 'check':
                from protocols import build_request
                headers, payload, extract, _, _ = build_request(data['protocol'], data['model'], '',
                    'Reply with OK.', 0, 64, data['api_key'], None)
                task['thinking_strategy']=self.preflight_candidates(data)[0]
                thinking_policy.apply_control(task['thinking_strategy'],data,payload)
                response = kbf.requests.post(endpoint_url(data['base_url'], data['protocol']), headers=headers, json=payload)
                if response.status_code >= 300:
                    raise ValueError('authentication_failed' if response.status_code in (401, 403) else 'upstream_error')
                if not extract(response.json()):
                    raise ValueError('upstream_error')
                task['connection_result']={'state':'usable','checked_at':now()}
                task['done'] = task['total'] = 1
            elif task['kind'] == 'generate':
                import generate_probes as generator
                resolved = kbf.ResolvedEndpoint(api_base=endpoint_url(data['base_url'], data['protocol']),
                    api_key=data['api_key'], protocol=data['protocol'], provider=None, source='desktop-memory')
                contrast = data.get('contrast')
                LOCAL.stage = 'generation'
                LOCAL.contrast_model = contrast['model'] if contrast else None
                contrast_resolved = kbf.ResolvedEndpoint(api_base=endpoint_url(contrast['base_url'], contrast['protocol']),
                    api_key=contrast['api_key'], protocol=contrast['protocol'], provider=None, source='desktop-memory') if contrast else resolved
                all_probes = []
                task['total']=len(generator.DOMAINS)
                # Existing discovery algorithm; no prompts or credentials printed into user logs.
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    for index,(domain, cfg) in enumerate(generator.DOMAINS.items()):
                        task['phase'] = 'generation'
                        task['domain'] = domain
                        task['usage'] = usage.public(data)
                        self.store.put('task', task)
                        found, _ = generator.generate_domain(resolved, data['model'], domain, cfg,
                            max_rounds=int(data.get('generation_rounds',1)), batch_size=10, contrast_model=contrast['model'] if contrast else None,
                            quota=int(data.get('generation_quota',20)), contrast_resolved=contrast_resolved)
                        all_probes.extend(found)
                        task['done']=index+1
                        self.store.put('task',task)
                if len(all_probes) < 100:
                    raise ValueError('generation_insufficient')
                ref = {'reference_model': data['model'], 'timestamp': now(), 'probes': all_probes,
                       'desktop_source': provenance['purpose'], 'generation': {'rounds':int(data.get('generation_rounds',1)), 'quota':int(data.get('generation_quota',20))},
                       'contrast_model': contrast['model'] if contrast else None}
                if int(data.get('layout_passes',0)):
                    LOCAL.stage='layout_filter'
                    task.update(done=0,total=int(data['layout_passes']),phase='layout_filter')
                    self.store.put('task',task)
                    with tempfile.TemporaryDirectory(dir=self.store.root) as scratch:
                        candidate=Path(scratch)/'candidate.json'
                        candidate.write_text(json.dumps(ref,ensure_ascii=False),'utf-8')
                        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
                            generator.layout_filter(resolved,candidate,data['model'],passes=int(data['layout_passes']),batch_size=10)
                        ref=json.loads(candidate.read_text('utf-8'))
                    if len(ref['probes'])<100:
                        raise ValueError('generation_insufficient')
                # The new reference becomes available only once all generation stages complete.
                LOCAL.stage = 'calibration'
                LOCAL.contrast_model = None
                vals = self.collect(ref, data, task, usage)
                if usage.cancel.is_set():
                    raise TaskStop('cancelled')
                ref_id, cal = self.store.publish_generated(ref, vals, environment('api', data), 'user-confirmed-api-reference',provenance)
                task['new_reference'] = ref_id
                task['calibration'] = cal['id']
            else:
                ref = self.store.reference(ref_id)
                vals = self.collect(ref, data, task, usage)
                if usage.cancel.is_set():
                    raise TaskStop('cancelled')
                if task['kind'] == 'calibrate':
                    task['calibration'] = self.store.calibrate(ref_id, vals, environment('api', data),
                                                             'user-confirmed-api-reference',provenance)['id']
                else:
                    report = self.store.evaluate(ref_id, vals, environment('api', data), data.get('calibration'),
                        'proxy' if data.get('via_proxy') else 'api', usage=usage.public(data),
                        connection_info={'declared_model': data['model'], 'endpoint_host': provenance['endpoint_host'],
                            'thinking_strategy':task.get('thinking_strategy'),
                            'requested_effort':thinking_policy.EFFORTS.get(task.get('thinking_strategy')),
                            'thinking_evidence':task.get('thinking_evidence'),
                            'sampling_temperature':None if thinking_policy.omit_temperature(task['thinking_strategy'],data) else 0})
                    task['report'] = report['id']
            usage.check_forecast()
            task['status'] = 'complete'
        except TaskStop as exc:
            task['status'] = str(exc)
            if task['status'] == 'thinking_limit':
                task['thinking_evidence'] = 'detected'
                log.emit('audit_paused', phase=task.get('phase'), reason='thinking_limit')
        except requests.RequestException:
            task['status'] = 'connection_failed'
            usage.mark_unknown()
        except SystemExit:
            task['status']='protocol_incompatible'
        except ValueError as exc:
            allowed = {'authentication_failed', 'rate_limited', 'upstream_error', 'numbering_conflict',
                       'generation_insufficient', 'calibration_insufficient', 'proxy_not_running','protocol_incompatible','connection_failed','codex_cli_required','codex_cli_outdated','codex_tools_used','local_login_unavailable','client_configuration_changed','response_truncated'}
            task['status'] = str(exc) if str(exc) in allowed else 'execution_failed'
            if task['status']=='execution_failed':log.emit('execution_error',phase=task.get('phase'),error_type=type(exc).__name__)
        except (KeyError, TypeError, IndexError) as exc:
            # Never forward raw upstream errors, prompts or API keys to UI/logs.
            task['status'] = 'execution_failed'
            log.emit('execution_error',phase=task.get('phase'),error_type=type(exc).__name__)
        except Exception as exc:
            task['status'] = 'execution_failed'
            log.emit('execution_error',phase=task.get('phase'),error_type=type(exc).__name__)
        finally:
            if task['status'] != 'complete' and ref_id and task['kind'] == 'audit':
                try:
                    partial = self.store.get('partial', task['id'])['values']
                    if not any(v is not None for v in partial):raise ValueError('no_partial_answers')
                    report = self.store.evaluate(ref_id, partial, environment('codex-account', data) if data.get('transport')=='codex-account' else environment('api', data), data.get('calibration'),
                        'proxy' if data.get('via_proxy') else 'api', status=task['status'], usage=usage.public(data))
                    task['report'] = report['id']
                except ValueError:
                    pass
            task['usage'] = usage.public(data)
            previous=task.get('connection_result',{'state':'not_checked'})
            if task['status'] in ('connection_failed','authentication_failed','upstream_error','rate_limited',
                                  'protocol_incompatible','endpoint_not_found','endpoint_method_not_allowed'):
                task['connection_result']={'state':'failed','reason':task['status'],'previously_usable':previous['state']=='usable','checked_at':now()}
            elif previous['state']=='not_checked' and usage.requests:
                task['connection_result']={'state':'unverified'}
            if task.get('report'):
                saved=self.store.get('report',task['report'])
                saved['connection_result']=task['connection_result']
                self.store.put('report',saved)
            self.native.finish(keep=bool(data.get('preflight') and task['status']=='complete'
                                        and data.get('transport')=='codex-account'))
            task['finished']=now();task['timing']=log.summary()
            log.emit('task_end',status=task['status'],elapsed_ms=task['timing']['elapsed_ms'])
            self.store.put('task', task)
            LOCAL.session_pool=None;LOCAL.session_scope=None;LOCAL.diagnostics=None
            self.tasks.pop(task['id'], None)
            LOCAL.usage = None
            LOCAL.progress = None
            LOCAL.via_proxy = False
            LOCAL.proxy_base = None
            LOCAL.auth_key = None
            LOCAL.auth_scheme = None
            LOCAL.auth_endpoint = None
            self.worker_lock.release()

    def dispatch(self, action, data):
        if action in ('settings_logs','settings_log','history_export','logs_export'):
            from settings_data import log_rows, read_log, history_export, logs_export
            if action == 'settings_logs': return log_rows(self)
            if action == 'settings_log': return read_log(self, data['id'])
            if action == 'history_export': return history_export(self, data)
            return logs_export(self, data)
        if action in ('estimate','start'):
            data={k:v for k,v in data.items() if k!='transport' and not k.startswith('_')}
        if action == 'task_log_export':
            task=self.store.get('task',data['id'])
            ids=[]; current=task; seen=set()
            while current['id'] not in seen and len(seen)<100:
                seen.add(current['id'])
                ids=[t['id'] for t in self.store.list('task') if t.get('consumed_by')==current['id']]+[current['id']]+ids
                if not current.get('resume_from'):break
                current=self.store.get('task',current['resume_from'])
            events=[]
            for identifier in ids:
                path=self.store.root/'logs'/('task-'+str(uuid.UUID(identifier))+'.jsonl')
                if path.exists():
                    for line in path.read_text().splitlines():
                        try:events.append(dict(json.loads(line),task_id=identifier))
                        except ValueError:pass
            return {'format':'modelmonitor-timing-v1','task':{k:task.get(k) for k in ('id','created','finished','kind','status','preflight','reference','connection','thinking_strategy','thinking_evidence','failure_detail','alignment_hint_count','answer_validation_profile')},'usage':self.public_task(task).get('usage'),'timing':task.get('timing'),'events':events,'available':bool(events)}
        if action == 'local_add_manual':
            return self.local_connections.add_manual(data)
        if action == 'local_scan':
            return self.local_connections.scan()
        if action == 'local_add_directory':
            return self.local_connections.add_directory(data['directory'])
        if action in ('estimate','start') and data.get('local_id'):
            data=self.local_connections.resolve(data)
        if action == 'task_progress':
            # Poll only the IDs already displayed as running. Never enumerate
            # accounts, parse config files, or probe CLI versions on this path.
            ids=data.get('ids',[])
            if not isinstance(ids,list) or len(ids)>32:raise ValueError('invalid_input')
            return [self.public_task(self.store.get('task',str(i))) for i in ids]
        if action == 'reference_sync':
            return self.reference_sync.start(data.get('source',self.reference_sync.snapshot()['source']))
        if action == 'reference_sync_status':
            status = self.reference_sync.snapshot()
            if status['status'] == 'complete' and data.get('include_catalog'):
                # Refresh only the library. No client scans or credential access.
                status.update(references=self.store.catalog(), reference_errors=list(self.store.reference_errors))
            return status
        if action == 'bootstrap':
            return {'reference_sync': self.reference_sync.snapshot(), 'references': self.store.catalog(), 'reference_errors':list(self.store.reference_errors), 'calibrations': self.calibrations(),
                    'reports': [self.public_report(r) for r in self.store.list('report')], 'tasks': [self.public_task(t) for t in self.store.list('task')],
                    'clients': self.recovery.inspect(), 'proxy': self.proxy_status(),
                    'local_connections':self.local_connections.scan(),
                    'manual_sessions': [{k:s[k] for k in ('id','reference','created','name')} for s in self.store.list('manual_session')]}
        if action == 'questions':
            return {'text': prompt(self.store.reference(data['reference'])['probes']) +
                '\nReply directly in this chat. Do not write files or use external tools, search, or code execution. If you continue in multiple replies, retain the original global question numbers.'}
        if action == 'manual':
            result = self.manual(data)
            return result if data.get('check_only') else self.store.public_report(result)
        if action == 'manual_calibrate':
            return self.manual(data, True)
        if action == 'estimate':
            return self.estimate(data)
        if action == 'start':
            return self.start(data)
        if action == 'cancel':
            if data['id'] in self.tasks:
                self.tasks[data['id']].set()
            return {'requested': True}
        if action == 'draft_save':
            # Drafts never contain a connection API key.
            if data.get('session'):
                session = self.store.get('manual_session',data['session'])
                if session['reference'] != data['reference']:
                    raise ValueError('session_reference_mismatch')
                session.update(text=str(data.get('text',''))[:2_000_000], environment=data.get('environment',session.get('environment',{})), calibration=data.get('calibration',session.get('calibration','')))
                return self.store.put('manual_session',session)
            return self.store.put('draft', {'id': data['reference'], 'text': str(data.get('text', ''))[:2_000_000]})
        if action == 'draft_load':
            if data.get('session'):
                session = self.store.get('manual_session',data['session'])
                if session['reference'] != data['reference']:
                    raise ValueError('session_reference_mismatch')
                return session
            try:
                return self.store.get('draft', data['reference'])
            except ValueError:
                return {'text': ''}
        if action == 'manual_session_create':
            self.store.reference(data['reference'])
            session={'id':str(uuid.uuid4()),'reference':data['reference'],'created':now(),'name':str(data.get('name',''))[:80],
                     'text':'','environment':data.get('environment',{}),'calibration':''}
            if data.get('migrate_legacy'):
                session['text']=self.dispatch('draft_load',{'reference':data['reference']})['text']
            return self.store.put('manual_session',session)
        if action == 'reference_import':
            return {'id': self.store.import_reference(data['reference_data'])}
        if action == 'reference_export':
            return self.store.export_asset(data['reference']) if data.get('bundle') else self.store.reference(data['reference'])
        if action == 'report_export':
            return self.public_report(self.store.get('report', data['id']))
        if action == 'reanalyze':
            report = self.store.get('report', data['id'])
            diag = self.store.get('diagnostic', data['id'])
            result=self.store.evaluate(report['reference'], diag['values'], report['environment'],
                                       report['calibration'], entry=report['entry'], status=report['status'],
                                       usage=report['usage'], details=report.get('integrity'), connection_info=report.get('connection'))
            if report.get('manual_task'):
                result['manual_task']=report['manual_task'];self.store.put('report',result)
            if report.get('connection_result'):
                result['connection_result']=report['connection_result'];self.store.put('report',result)
            return self.store.public_report(result)
        if action == 'proxy_start':
            if self.relay or self.recovery.journal():
                raise ValueError('recovery_pending')
            endpoint_url(data['base_url'], data['protocol'])
            if not data.get('api_key'):
                raise ValueError('connection_required')
            self.relay = Relay(data)
            return self.proxy_status()
        if action == 'discover_client':
            return self.recovery.discover(data['client'])
        if action == 'prepare_client':
            snapshot = self.recovery.configuration_id(data['client'])
            if data.get('configuration_id') and data['configuration_id'] != snapshot:
                raise ValueError('client_configuration_changed')
            connection = self.recovery.prepare(data['client'], data.get('overrides'),snapshot)
            if snapshot != self.recovery.configuration_id(data['client']):
                raise ValueError('client_configuration_changed')
            return {'connection':connection, 'configuration_id':snapshot}
        if action == 'takeover':
            if data.get('consent') is not True or not self.relay:
                raise ValueError('consent_required')
            return self.recovery.takeover(data['client'], self.relay, data.get('configuration_id'))
        if action == 'restore':
            return self.recovery.restore()
        if action == 'restore_preserve':
            return self.recovery.restore(preserve_external=True)
        if action == 'proxy_stop':
            if self.recovery.journal():
                raise ValueError('restore_first')
            if self.relay:
                self.relay.close()
                self.relay = None
            return self.proxy_status()
        raise ValueError('unsupported_action')

    def proxy_status(self):
        clients = self.recovery.inspect()
        journal = self.recovery.journal()
        ordinary = dict(self.relay.last_ordinary) if self.relay and self.relay.last_ordinary else None
        if not journal or not ordinary or ordinary['created'] < journal.get('started','9999'):
            ordinary = None
        return {'running': bool(self.relay), 'address': self.relay.base if self.relay else None,
                'requests': self.relay.count if self.relay else 0,
                'last_status': self.relay.last_status if self.relay else None,
                'connection_id':self.relay.config.get('id') if self.relay else None,
                'model':self.relay.config.get('model') if self.relay else None,
                'protocol':self.relay.config.get('protocol') if self.relay else None,
                'observations':self.relay.observations() if self.relay else [],
                'upstream_request':self.relay.observations()[0] if self.relay and self.relay.events else None,
                'client_request':ordinary,
                'client_model_changed':bool(ordinary and ordinary['model'] != self.relay.config.get('model')),
                'client_confirmed':bool(ordinary and clients['configuration_intact']),
                'client_request_success':bool(ordinary and ordinary['state']=='complete' and
                                             type(ordinary['status']) is int and 200 <= ordinary['status'] < 300)}

    def release_workers(self):
        self.reference_sync.closed.set()
        self.probe_workers.shutdown(wait=False)
        self.sessions.close()
        self.native.close()

    def close(self):
        for event in list(self.tasks.values()):
            event.set()
        # Allow native child processes to observe cancellation and exit before the engine exits.
        native_running=any(t.get('status')=='running' and t.get('confirmed_settings',{}).get('transport')=='codex-account' for t in self.store.list('task'))
        deadline=time.monotonic()+3
        while native_running and self.worker_lock.locked() and time.monotonic()<deadline:
            time.sleep(.05)
        restored = self.recovery.restore()
        if restored['restored']:
            self.release_workers()
        if restored['restored'] and self.relay:
            self.relay.close()
            self.relay = None
        return restored


def main():
    # PyInstaller ignores PYTHONIOENCODING in isolated mode on Windows.
    # Both ends of the private IPC pipe always use UTF-8, including Latin names.
    sys.stdin.reconfigure(encoding='utf-8')
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser()
    parser.add_argument('--data', required=True)
    parser.add_argument('--references', required=True)
    parser.add_argument('--credential-fd', type=int)
    args = parser.parse_args()
    output = sys.stdout
    codec = None
    if args.credential_fd is not None:
        from credentials import ParentCredentials
        codec = ParentCredentials(args.credential_fd)
    app = App(args.data, args.references, home=os.environ.get('MODELMONITOR_TEST_HOME'), codec=codec,
              codex_mock_upstream=os.environ.get('MODELMONITOR_TEST_CODEX_UPSTREAM') if os.environ.get('MODELMONITOR_TEST_HOME') else None)
    output.write(json.dumps({'ready': True}) + '\n')
    output.flush()
    for line in sys.stdin:
        if len(line) > 8_000_000:
            continue
        request = None
        try:
            request = json.loads(line)
            action = request['action']
            result = app.close() if action == 'shutdown' else app.dispatch(action, request.get('data', {}))
            response = {'id': request['id'], 'result': result}
        except Exception as exc:
            code = str(exc) if isinstance(exc, ValueError) and str(exc).replace('_', '').isalnum() else 'operation_failed'
            response = {'id': request.get('id') if request else None, 'error': code}
        output.write(json.dumps(response, ensure_ascii=False, allow_nan=False) + '\n')
        output.flush()
        if request and request.get('action') == 'shutdown' and response.get('result', {}).get('restored'):
            break
    else:
        # Electron closed its pipe unexpectedly. Never leave an idle CLI behind.
        for event in list(app.tasks.values()):
            event.set()
        app.release_workers()


if __name__ == '__main__':
    # Native jobs import service helpers lazily. The executable entry point
    # must be that same module, or it replaces kbf.requests with a second
    # MeteredRequests instance whose thread-local budget is never initialized.
    sys.modules['service'] = sys.modules[__name__]
    main()

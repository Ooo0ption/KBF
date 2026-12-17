"""The accepted preflight quote, tracked independently of the task's broad limits.

All mutations run under Usage.lock. Prices are fixed at confirmation. One
price unit is a picodollar per token, or one millionth of USD per million.
Pending requests count as spent until the provider returns usage.
"""
from decimal import Decimal, ROUND_HALF_EVEN
from math import ceil
from task_control import TaskStop

SCALE = 10**12


def output_key(payload):
    for field in ('max_output_tokens', 'max_completion_tokens'):
        if field in payload:
            return field
    return 'max_tokens'


def _rate(price):
    return int((Decimal(str(price)) * 10**6).to_integral_value(rounding=ROUND_HALF_EVEN))


def make_budget(sample, factor, prices, native=False):
    if not sample or not factor or sample.get('unknown_usage', True):
        return None
    inp, out, total = (sample.get(k) for k in ('input_tokens', 'output_tokens', 'reported_tokens'))
    if not all(type(v) is int and v >= 0 for v in (inp, out, total)) or inp + out <= 0 or total != inp + out:
        return None
    priced = all(p is not None for p in prices)
    a, b = map(_rate, prices) if priced else (0, 0)
    if priced and any(p > 0 and r == 0 for p, r in zip(prices, (a, b))):
        return None
    return dict(version=1, native=native, sample_input=inp, sample_output=out,
                input_rate=a, output_rate=b, priced=priced,
                limit_tokens=ceil(total * factor),
                limit_cost=int(Decimal(inp*a + out*b) * Decimal(str(factor))),
                used_tokens=0, used_cost=0, peak_input=inp)


def remaining(plan):
    amounts = max(0, plan['limit_cost'] - plan['used_cost']) / SCALE if plan['priced'] else None
    return max(0, plan['limit_tokens'] - plan['used_tokens']), amounts


def charge(plan, inp, out, total):
    # Unattributed tokens are held at the higher of the two quoted rates.
    a, b = plan['input_rate'], plan['output_rate']
    plan['used_tokens'] += total
    plan['used_cost'] += inp*a + out*b + max(0, total-inp-out)*max(a,b)
    plan['peak_input'] = max(plan['peak_input'], inp)


class AuditBudget:
    def __init__(self, plan):
        self.plan = dict(plan)
        self.pending = {}
        self.stop = None

    def input_hold(self, payload):
        p = self.plan
        # A batch can contain substantially more text than the sample. Reserve
        # one token for every additional UTF-8 byte without storing the prompt.
        baseline = p.get('sample_prompt_bytes')
        rows = payload.get('messages') or payload.get('input')
        if not baseline or not isinstance(rows, list) or not rows:
            return p['peak_input']
        text = rows[-1].get('content') if isinstance(rows[-1], dict) else None
        if not isinstance(text, str):
            raise TaskStop('forecast_unknown')
        delta = max(0, len(text.encode('utf-8')) - baseline)
        return max(p['peak_input'], p['sample_input'] + delta)

    def available_output(self, payload=None):
        p = self.plan
        # The input estimate cannot be a guarantee about provider-side wrappers.
        # Keep the largest input observed, including the preflight sample.
        inp = self.input_hold(payload or {})
        available = p['limit_tokens'] - p['used_tokens'] - inp
        cost = p['limit_cost'] - p['used_cost'] - p['input_rate']*inp
        if cost < 0:
            return -1
        if p['output_rate']:
            available = min(available, cost // p['output_rate'])
        return available

    def can_wait(self, payload):
        limit = payload.get(output_key(payload), 0)
        return bool(self.pending and not self.stop and self.available_output(payload) < limit)

    def reserve(self, number, payload):
        if self.stop:
            raise TaskStop(self.stop)
        p = self.plan
        remaining = self.available_output(payload)
        key = output_key(payload)
        if p['native']:
            # Native sessions control their own output. Admit only a full sample.
            out = p['sample_output']
        else:
            asked = int(payload[key])
            out = min(asked, remaining)
            # Do not spend the last few tokens on a predictably incomplete answer.
            if out < min(asked, max(1, p['sample_output'])):
                raise TaskStop('forecast_limit')
        if remaining < out:
            raise TaskStop('forecast_limit')
        if not p['native']:
            payload[key] = out
        inp = self.input_hold(payload or {})
        reserved = inp + out, inp*p['input_rate'] + out*p['output_rate']
        self.pending[number] = reserved
        p['used_tokens'] += reserved[0]
        p['used_cost'] += reserved[1]

    def settle(self, number, inp, out, total):
        tokens, cost = self.pending.pop(number)
        p = self.plan
        p['used_tokens'] -= tokens
        p['used_cost'] -= cost
        charge(p, inp, out, total)
        if p['used_tokens'] > p['limit_tokens'] or p['used_cost'] > p['limit_cost']:
            self.stop = 'forecast_limit'

    def unknown(self, number, *, pause=False):
        # Never release a reservation for an unmetered request, even on restart.
        self.pending.pop(number, None)
        if pause:
            self.stop = 'forecast_unknown'

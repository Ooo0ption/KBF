"""Display-only forecasts. They must never participate in request admission."""
from decimal import Decimal
from math import ceil


def output_key(payload):
    for field in ('max_output_tokens', 'max_completion_tokens'):
        if field in payload:
            return field
    return 'max_tokens'


def audit_estimate(prepared, parent, batches, probe_count, prices):
    """Estimate unfinished work, including when reopening an old capped task.

    Keep only the size and metered usage of one sample. Never subtract prior
    use from a quote or carry forward an old balance, reservation or peak.
    """
    if parent:
        settings = parent.get('confirmed_settings') or {}
        saved = (settings.get('audit_estimate') or settings.get('audit_budget')
                 or (parent.get('usage') or {}).get('audit_budget') or {})
        inp, out = saved.get('sample_input'), saved.get('sample_output')
        size = saved.get('sample_size') or settings.get('batch_size', 10)
    elif prepared:
        sample = prepared.get('sample_usage') or {}
        # Older single-request records sometimes included unrelated failed
        # probes in their unknown flag. Only recover a fully metered sample.
        if sample.get('unknown_usage', True) and not (
                sample.get('scope') is None and sample.get('requests') == 1):
            return None
        basis = sample.get('last_request') or sample
        inp, out = basis.get('input_tokens'), basis.get('output_tokens')
        if type(inp) is not int or type(out) is not int or basis.get('reported_tokens') != inp + out:
            return None
        size = prepared.get('sample_probe_count', 10)
    else:
        return None
    if (type(inp) is not int or type(out) is not int or min(inp, out) < 0 or
            inp + out <= 0 or type(size) is not int or size < 1):
        return None
    # Each batch repeats the prompt. Scale answer length by the number of
    # questions still outstanding, including short end-of-domain batches.
    estimated_input = inp * batches
    estimated_output = ceil(out * probe_count / size)
    cost = None
    if all(price is not None for price in prices):
        a, b = (Decimal(str(price)) for price in prices)
        cost = float((estimated_input*a + estimated_output*b) / 1_000_000)
    return dict(sample_input=inp, sample_output=out, sample_size=size,
                tokens=estimated_input + estimated_output, cost=cost)

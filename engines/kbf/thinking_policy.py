"""Explicit reasoning controls for desktop API tests. Never request above Low."""
import re
from urllib.parse import urlsplit

# These identifiers also travel with a verified quote and its checkpoints.
EFFORTS = {
    'thinking_disabled': 'none', 'enable_thinking_false': 'none',
    'deepseek-responses-none-v1': 'none', 'reasoning_none': 'none', 'chat_none': 'none',
    'reasoning_minimal': 'minimal', 'chat_minimal': 'minimal',
    'reasoning_low': 'low', 'chat_low': 'low', 'adaptive_low': 'low',
    'effort_low': 'low', 'between_tools_low': 'low', 'codex-low': 'low',
}


def limited(strategy):
    return EFFORTS.get(strategy) in ('minimal', 'low')


def _model(config):
    # Accept provider prefixes, dotted versions, Claude Code aliases and dated IDs.
    return re.sub(r'[._]', '-', config['model'].lower().split('/')[-1])


def candidates(config):
    protocol = config['protocol']
    host = urlsplit(config['base_url']).hostname
    model = _model(config)
    always_on = re.search(r'(?:^|-)claude-(?:opus-5-5|(?:fable|mythos)-5)(?:-|$)', model)
    between_tools = re.search(r'(?:^|-)claude-sonnet-5-5(?:-|$)', model)
    if protocol == 'anthropic-messages':
        # Only Sonnet 5.5 supports between_tools. The audit supplies no tools.
        if between_tools:
            return ('between_tools_low', 'adaptive_low', 'effort_low')
        if always_on:
            return ('adaptive_low', 'effort_low')
        if host == 'api.deepseek.com':
            return ('thinking_disabled', 'effort_low')
        return ('thinking_disabled', 'adaptive_low', 'effort_low')
    if protocol == 'openai-responses' or host in ('openrouter.ai', 'www.openrouter.ai'):
        if always_on or between_tools:
            return ('reasoning_low',)
        if host == 'api.deepseek.com':
            return ('deepseek-responses-none-v1', 'reasoning_low')
        return ('reasoning_none', 'reasoning_minimal', 'reasoning_low')
    if host == 'api.deepseek.com':
        return ('thinking_disabled', 'chat_low')
    if always_on or between_tools:
        return ('chat_low',)
    chat = ('chat_none', 'chat_minimal', 'chat_low')
    if host == 'api.openai.com':
        return chat
    # Some compatible endpoints use a separate on/off switch.
    if model.startswith(('deepseek-', 'kimi-')) or host == 'ark.cn-beijing.volces.com':
        return ('thinking_disabled', 'chat_none', 'chat_minimal', 'chat_low')
    if model.startswith('qwen'):
        return ('enable_thinking_false', *chat)
    return ('chat_none', 'thinking_disabled', 'enable_thinking_false', 'chat_minimal', 'chat_low')


def apply_control(strategy, config, payload):
    """Encode the verified control using the protocol that accepted it."""
    effort = EFFORTS[strategy]
    if strategy == 'thinking_disabled':
        payload['thinking'] = {'type': 'disabled'}
    elif strategy == 'enable_thinking_false':
        payload['enable_thinking'] = False
    elif strategy in ('adaptive_low', 'effort_low', 'between_tools_low'):
        if strategy != 'effort_low':
            payload['thinking'] = {'type': 'adaptive' if strategy == 'adaptive_low' else 'between_tools'}
        payload['output_config'] = {'effort': effort}
    elif strategy.startswith('chat_'):
        payload['reasoning_effort'] = effort
        if urlsplit(config['base_url']).hostname == 'api.openai.com' or re.match(r'^(gpt-[5-9]|o[1-9])', _model(config)):
            payload['max_completion_tokens'] = payload.pop('max_tokens')
    elif strategy.startswith('reasoning_') or strategy == 'deepseek-responses-none-v1':
        payload['reasoning'] = {'effort': effort}
    else:
        raise ValueError('protocol_incompatible')
    # Sampling controls can conflict with constrained reasoning or modern Claude.
    if omit_temperature(strategy, config):
        payload.pop('temperature', None)


def omit_temperature(strategy, config):
    return limited(strategy) or bool(re.search(r'claude-(?:opus|sonnet|haiku|fable|mythos)-(?:[5-9]|4-[7-9])', _model(config)))

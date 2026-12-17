"""Response metadata only. Never retain text, thinking contents or signatures."""
def observe_response(data, output_limit=None):
    data=data if isinstance(data,dict) else {}
    usage=data.get('usage')
    usage=usage if isinstance(usage,dict) else {}
    details=usage.get('completion_tokens_details') or usage.get('output_tokens_details') or {}
    details=details if isinstance(details,dict) else {}
    reasoning=details.get('reasoning_tokens')
    if type(reasoning) is not int or reasoning<0:reasoning=None
    blocks=data.get('content') or data.get('output') or []
    blocks=blocks if isinstance(blocks,list) else []
    thinking_blocks=sum(isinstance(b,dict) and b.get('type') in ('thinking','redacted_thinking','reasoning') for b in blocks)
    choices=data.get('choices')
    choices=choices if isinstance(choices,list) else []
    first=choices[0] if choices and isinstance(choices[0],dict) else {}
    message=first.get('message')
    if isinstance(message,dict) and any(message.get(k) for k in ('reasoning','reasoning_content','reasoning_details')):
        thinking_blocks+=1
    incomplete=data.get('incomplete_details')
    incomplete=incomplete if isinstance(incomplete,dict) else {}
    reason=data.get('stop_reason') or first.get('finish_reason') or incomplete.get('reason')
    reason=reason if isinstance(reason,str) else None
    allowed={'end_turn','stop','stop_sequence','max_tokens','length','max_output_tokens','model_context_window_exceeded','tool_use','tool_calls','refusal','content_filter','pause_turn'}
    reason=reason if reason in allowed else 'other' if reason else 'unknown'
    status=data.get('status')
    status=status if isinstance(status,str) else None
    status=status if status in ('completed','incomplete','failed','cancelled','in_progress') else 'unknown'
    output=usage.get('output_tokens',usage.get('completion_tokens'))
    if type(output) is not int or output<0:output=None
    return {'stop_reason':reason,'response_status':status,'truncated':reason in ('max_tokens','length','max_output_tokens','model_context_window_exceeded') or status=='incomplete',
            'output_limit':output_limit,'response_output_tokens':output,
            'output_limit_reached':bool(output is not None and output_limit and output>=output_limit),
            'reasoning_tokens':reasoning,'thinking_blocks':thinking_blocks,
            'thinking_state':'detected' if thinking_blocks or reasoning and reasoning>0 else 'reported_zero' if reasoning==0 else 'unknown'}

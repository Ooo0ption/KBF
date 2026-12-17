"""Account preflight/audit using the same probes and scoring, with explicit native conditions."""
from core import environment, kbf, parse_answers, prompt, now
from codex_account import execute_batch

PROFILE='codex-account-low-v1'

def run_account(app,task,data,usage,progress):
    from service import batches, retry_wait, LOCAL
    from task_control import TaskStop
    env=environment('codex-account',data)
    ref=app.store.reference(data['reference'])
    preflight=bool(data.get('preflight'))
    groups=batches(ref['probes'], 10 if preflight else data['batch_size'])
    if preflight:groups=groups[:1]
    task.update(total=len(groups),thinking_strategy='codex-low',execution_profile=PROFILE)
    vals,completed=app.resume_state(task,ref)
    task['done']=sum(all(i in completed for i,_ in g) for g in groups)
    app.checkpoint(task,vals,completed,usage,data)
    usage.stage='preflight_sample' if preflight else 'audit'
    before=usage.public(data)
    missing_before=usage.missing_usage_events
    for number,group in enumerate(groups):
        if all(i in completed for i,_ in group):continue
        LOCAL.batch=number+1
        LOCAL.batch_size=len(group)
        if usage.cancel.is_set():raise TaskStop('cancelled')
        # Reject account/config switches before every batch, not just at confirmation.
        probes=[p for _,p in group]
        for attempt in range(3):
            current=app.local_connections.resolve(data)
            try:
                text,evidence=execute_batch(current['_codex_home'],data['model'],prompt(probes),kbf.TEST_SYS_PROMPT,usage,progress,
                    mock_upstream=app.codex_mock_upstream, probe_count=len(probes), pool=getattr(app, 'native', None),
                    configuration_id=current.get('configuration_id'), batch=number+1)
                break
            except ValueError as exc:
                if str(exc) not in ('connection_failed','upstream_error','rate_limited') or attempt==2:raise
                retry_wait(str(exc),attempt)
        task['connection_result']={'state':'usable','checked_at':now()}
        task['native_execution']=evidence
        usage.check_forecast()
        try:values,info=parse_answers(text,probes)
        except ValueError:
            app.failed_answer(task,usage,number+1,group,attempt+1,text,'invalid_answer')
            raise
        if info['blocked']:
            reason='duplicate_numbers' if info['duplicates'] else 'outside_numbers' if info['outside'] else 'unnumbered_numbers'
            app.failed_answer(task,usage,number+1,group,attempt+1,text,reason)
            app.validation_event(task,usage,number+1,group,1,info,reason,True)
            raise ValueError('numbering_conflict')
        if any(v is None for v in values):
            app.failed_answer(task,usage,number+1,group,attempt+1,text,'incomplete_answers')
        valid,issue=kbf.validate_batch(values,group,consensus_vals=[kbf.probe_consensus(p) for p in probes])
        if not valid and issue.startswith('shifted'):
            app.alignment_hint(task,usage,number+1,group,1,info)
        for (index,_),value in zip(group,values):vals[index]=value
        task['done']=number+1
        completed.update(i for i,_ in group)
        app.checkpoint(task,vals,completed,usage,data)
        progress(usage.stage)
    if usage.cancel.is_set():raise TaskStop('cancelled')
    if preflight:
        if sum(v is not None for v in vals)<len(groups[0])*.5:raise ValueError('calibration_insufficient')
        after=usage.public(data)
        task['sample_probe_count']=len(groups[0])
        task['sample_usage']={k:after[k]-before[k] for k in ('requests','reported_tokens','input_tokens','output_tokens')}
        task['sample_usage']['unknown_usage']=usage.missing_usage_events != missing_before
        task['sample_usage']['scope']='sample-only-v1'
    else:
        report=app.store.evaluate(data['reference'],vals,env,entry='codex-account',usage=usage.public(data),connection_info={'declared_model':data['model'],'endpoint_host':'chatgpt.com','thinking_strategy':'codex-low','execution_profile':PROFILE})
        task['report']=report['id']

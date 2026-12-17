"""Allowlisted diagnostics and bounded failed-answer text; never persist credentials."""
import json, threading, time, re
from pathlib import Path
from datetime import datetime, timezone

FIELDS={'stop_reason','response_status','truncated','output_limit','response_output_tokens','output_limit_reached','reasoning_tokens','thinking_blocks','thinking_state','concurrency','network_attempt','phase','batch','attempt','status','error_type','elapsed_ms','headers_ms','first_byte_ms','body_ms','requested_ms','input_tokens','output_tokens','request','strategy','reason','method','complete','response_bytes','cli_ms','cleanup_ms','model','protocol','endpoint_host','transport','domain','batch_size','valid_count','duplicate_count','outside_count','unnumbered_count','missing_count'}
MAX_FAILED_ANSWER_CHARS=16384
ANSWER_FIELDS={'raw_answer','answer_chars','answer_saved_chars','answer_truncated','answer_redacted','reference','probe_indices'}
FIELDS |= ANSWER_FIELDS | {'remaining_tokens', 'remaining_usd', 'session_reused', 'worker_reused', 'catalog_cache_hit', 'setup_ms'}

class ActiveTime:
    """Union of intervals reported in completion order, including nested requests."""
    def __init__(self):
        self.intervals=[]
        self.total=0.0

    def add(self, end, duration):
        start=max(0.0,end-duration)
        while self.intervals and self.intervals[-1][1]>=start:
            left,right=self.intervals.pop()
            self.total-=right-left
            start=min(start,left)
        self.intervals.append((start,end))
        self.total+=end-start


class TaskLog:
    def __init__(self, root, task_id, secrets=()):
        self.path=Path(root)/'logs'/('task-'+task_id+'.jsonl')
        self.secrets=sorted({x for x in secrets if isinstance(x,str) and len(x)>=4},key=len,reverse=True)
        self.lock=threading.Lock();self.started=time.perf_counter();self.network_ms=0;self.wait_ms=0;self.count=0
        self.http=ActiveTime()
        self.http_or_wait=ActiveTime()
        self.native=False
        # Bound disk usage: retain newest 100 task logs, never touch other files.
        self.available=True
        try:
            self.path.parent.mkdir(exist_ok=True)
            for old in sorted(self.path.parent.glob('task-*.jsonl'),key=lambda p:p.stat().st_mtime,reverse=True)[99:]:
                try:old.unlink()
                except OSError:pass
        except OSError:self.available=False
    def failed_text(self,text):
        text=text if isinstance(text,str) else ''
        original=len(text)
        cleaned=re.sub(r'<(think|thinking|analysis)\b[^>]*>.*?(?:</\1\s*>|$)','[Thinking omitted]',text,flags=re.I|re.S)
        for secret in self.secrets:cleaned=cleaned.replace(secret,'[REDACTED]')
        cleaned=re.sub(r'(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+','Bearer [REDACTED]',cleaned)
        cleaned=re.sub(r"(?i)([\"']?(?:api[_-]?key|access_token|refresh_token|id_token|authorization)[\"']?\s*[:=]\s*[\"']?)[^\"'\s,}]+",r'\1[REDACTED]',cleaned)
        redacted=cleaned!=text
        return {'raw_answer':cleaned[:MAX_FAILED_ANSWER_CHARS],'answer_chars':original,
                'answer_saved_chars':len(cleaned[:MAX_FAILED_ANSWER_CHARS]),
                'answer_truncated':len(cleaned)>MAX_FAILED_ANSWER_CHARS,'answer_redacted':redacted}
    def emit(self,event,**values):
        if event=='failed_answer':values={**values,**self.failed_text(values.get('raw_answer'))}
        else:values={k:v for k,v in values.items() if k not in ANSWER_FIELDS}
        data={k:v for k,v in values.items() if k in FIELDS and isinstance(v,(str,int,float,bool,type(None)))}
        with self.lock:
            end=round((time.perf_counter()-self.started)*1000,2)
            data.update(event=event,time=datetime.now(timezone.utc).isoformat(),offset_ms=end)
            duration=values.get('elapsed_ms',0)
            if event in ('http_end','native_http_end'):
                self.network_ms+=duration
                self.count+=1
                # Native relay events are delivered together at the end of each CLI run.
                if event=='native_http_end':self.native=True
                else:self.http.add(end,duration)
            if event=='retry_wait':self.wait_ms+=duration
            if event in ('http_end','retry_wait'):self.http_or_wait.add(end,duration)
            try:
                if self.path.exists() and self.path.stat().st_size>8_000_000:return
                with self.path.open('a',encoding='utf-8') as f:f.write(json.dumps(data,ensure_ascii=False)+'\n')
                self.path.chmod(0o600)
            except OSError:self.available=False

    def summary(self):
        with self.lock:
            elapsed=round((time.perf_counter()-self.started)*1000,2)
            # Keep the original sums for exports and older consumers.
            result={'log_available':self.available,'elapsed_ms':elapsed,'network_ms':round(self.network_ms,2),
                    'retry_wait_ms':round(self.wait_ms,2),'requests':self.count}
            occupied=self.network_ms+self.wait_ms
            if not self.native:
                occupied=self.http_or_wait.total
                result.update(network_active_ms=round(self.http.total,2),
                              retry_only_ms=round(max(0,occupied-self.http.total),2))
            result['other_ms']=round(max(0,elapsed-occupied),2)
            return result

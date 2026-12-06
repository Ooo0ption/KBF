"""Public OpenRouter standard text-price estimates, independent of actual billing."""
import json, math, re, threading
from pathlib import Path
import requests
from pricing_snapshot import SNAPSHOT

def normalized(value):
    return re.sub(r"[-_.\s]", "", str(value or '').lower().rsplit('/',1)[-1])

class Prices:
    def __init__(self, root, refresh=False):
        self.path=Path(root)/'openrouter-prices.json'
        self.snapshot=SNAPSHOT
        try:
            saved=json.loads(self.path.read_text())
            if saved.get('models') and saved.get('fetched_at','')>SNAPSHOT['fetched_at']:self.snapshot=saved
        except (OSError,ValueError):pass
        # Fetch off the request path; new prices take effect on next launch, so
        # preparation confirmations and in-flight tasks keep a stable snapshot.
        if refresh:threading.Thread(target=self.refresh,daemon=True).start()
    def refresh(self):
        from datetime import datetime, timezone
        try:
            age=(datetime.now(timezone.utc)-datetime.fromisoformat(self.snapshot['fetched_at'])).total_seconds()
            if age<86400:return
            response=requests.get('https://openrouter.ai/api/v1/models',timeout=(5,10))
            response.raise_for_status()
            models={x['id']:x['pricing'] for x in response.json()['data']}
            if not models:return
            data={'fetched_at':datetime.now(timezone.utc).isoformat(),'models':models}
            tmp=self.path.with_suffix('.tmp');tmp.write_text(json.dumps(data));tmp.replace(self.path)
        except (requests.RequestException,ValueError,KeyError,TypeError,OSError):pass
    def match(self, model):
        models=self.snapshot['models']
        if model in models:return model
        matches=[key for key in models if ':' not in key and not key.startswith('~') and normalized(key)==normalized(model)]
        return matches[0] if len(matches)==1 else None
    def quote(self, model, reference=None):
        matched=self.match(model);basis='requested-model'
        if not matched and reference:matched=self.match(reference);basis='reference-model'
        result={'price_source':'openrouter','price_model':matched,'price_basis':basis if matched else 'unavailable','price_date':self.snapshot['fetched_at'],'not_a_bill':True,'input_price':None,'output_price':None}
        if matched:
            try:
                p=self.snapshot['models'][matched];a=float(p['prompt'])*1e6;b=float(p['completion'])*1e6
                if not all(math.isfinite(x) and x>=0 for x in (a,b)):raise ValueError()
                result.update(input_price=a,output_price=b)
            except (ValueError,TypeError,KeyError):result.update(price_basis='unavailable')
        return result

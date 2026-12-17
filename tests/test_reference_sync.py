"""GitHub update tests use isolated databases and in-memory HTTP fixtures."""
import hashlib
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'engines/kbf'))
from core import digest, environment
from reference_sync import DEFAULT_FOLDER, parse_folder, directory_files, decode_reference, SyncError, MAX_FILE
from service import App


SOURCE = 'https://github.com/fixture/Library/tree/main/resources/references'
DIRECTORY = 'https://api.github.com/repos/fixture/Library/contents/resources/references?ref=main'
RAW = 'https://raw.githubusercontent.com/fixture/Library/main/resources/references/'


def reference(model='lab/gpt-test', value=10):
    return dict(reference_model=model, timestamp='2026-12-17T00:00:00',
                probes=[dict(domain='physics',name=f'item-{i}',value=value) for i in range(10)],
                target_results={model.split('/')[-1]:dict(total=10,hamming=1)})


def entry(name, raw):
    sha=hashlib.sha1(b'blob %d\x00'%len(raw)+raw).hexdigest()
    return dict(type='file',name=name,path='resources/references/'+name,size=len(raw),
                sha=sha,download_url='https://untrusted.invalid/not-used')


class Response:
    def __init__(self, body=b'', status=200):
        self.status_code=status
        self.headers={}
        self.body=body
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def iter_content(self,size):yield self.body


class GithubSyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.data=self.root/'data'
        self.bundled=self.root/'bundled'
        self.bundled.mkdir()
        self.included=reference('lab/builtin')
        self.builtin_raw=json.dumps(self.included).encode()
        (self.bundled/'existing.json').write_bytes(self.builtin_raw)
        self.app=self.open_app()
        self.calls=[]
        self.responses={}
        owner=self
        class Client:
            def __init__(self):self.headers={};self.trust_env=True
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def get(self,url,**options):
                owner.assertFalse(self.trust_env)
                owner.assertFalse(options['allow_redirects'])
                owner.assertNotIn('auth',options)
                owner.calls.append(url)
                result=owner.responses[url]
                if isinstance(result,Exception):raise result
                return result() if callable(result) else result
        self.client=patch('reference_sync.requests.Session',Client)
        self.client.start()

    def open_app(self):
        return App(self.data,self.bundled,self.root/'home',codec=lambda *_:self.fail('credential access'))

    def close(self):
        self.app.close()
        self.app.store.db.close()

    def tearDown(self):
        self.client.stop()
        self.close()
        self.tmp.cleanup()

    def listing(self, files):
        rows=[entry(name,raw) for name,raw in files.items()]
        rows.append(dict(name='subdir',type='dir'))
        rows.append(dict(name='README.md',type='file'))
        self.responses[DIRECTORY]=Response(json.dumps(rows).encode())
        for name,raw in files.items():
            self.responses[RAW+name]=Response(raw)

    def update(self,start=True):
        if start:
            self.assertEqual(self.app.dispatch('reference_sync',{'source':SOURCE})['status'],'running')
        end=time.monotonic()+3
        while time.monotonic()<end:
            status=self.app.dispatch('reference_sync_status',{})
            if status['status']!='running':return status
            time.sleep(.01)
        self.fail('Sync did not settle')

    def test_explicit_incremental_download_and_offline_restart(self):
        remote=reference()
        self.listing({'new.json':json.dumps(remote).encode(),'existing.json':self.builtin_raw})
        self.assertEqual(len(self.app.dispatch('bootstrap',{})['references']),1)
        self.assertEqual(self.calls,[])
        self.assertEqual(self.update()['added'],1)
        self.assertEqual(self.calls,[DIRECTORY,RAW+'new.json'])
        rows=self.app.store.catalog()
        self.assertEqual(len(rows),2)
        row=next(r for r in rows if r['source']=='github')
        self.assertEqual(row['id'],digest(remote))
        self.assertTrue(row['baseline_available'])
        self.assertEqual(row['provenance'],SOURCE)
        self.assertIsNotNone(self.app.store.resolve_calibration(row['id'],environment('api')))
        self.assertTrue(self.app.dispatch('questions',{'reference':row['id']})['text'])
        self.close()
        self.app=self.open_app()
        self.assertEqual(self.app.dispatch('bootstrap',{})['reference_sync']['source'],SOURCE)
        self.assertEqual(len(self.calls),2)
        self.assertEqual(self.update()['added'],0)
        self.assertEqual(self.calls[2:],[DIRECTORY])
        self.assertEqual(self.app.store.reference(row['id']),remote)
        self.assertEqual(self.app.store.list('task'),[])

    def test_same_json_different_whitespace_is_cached_and_does_not_rescan_clients(self):
        self.listing({'reformatted.json':json.dumps(self.included,indent=2).encode()})
        self.assertEqual(self.update()['added'],0)
        with patch.object(self.app.local_connections,'scan',side_effect=AssertionError('do not scan')):
            state=self.app.dispatch('reference_sync_status',dict(include_catalog=True))
        self.assertEqual(len(state['references']),1)
        self.assertEqual(self.update()['added'],0)
        self.assertEqual(self.calls,[DIRECTORY,RAW+'reformatted.json',DIRECTORY])

    def test_changed_same_filename_keeps_history_and_user_files(self):
        a,b=reference(),reference(value=20)
        local=self.app.store.refs_dir/'new.json'
        original=json.dumps(reference('local/only')).encode()
        local.write_bytes(original)
        self.app.store.catalog()
        self.listing({'new.json':json.dumps(a).encode()})
        self.assertEqual(self.update()['added'],1)
        self.app.store.put('task',dict(id='unchanged',status='complete',reference=digest(a)))
        self.listing({'new.json':json.dumps(b).encode()})
        self.assertEqual(self.update()['added'],1)
        self.close()
        self.app=self.open_app()
        self.assertEqual(len(self.app.store.catalog()),4)
        self.assertEqual(self.app.store.reference(self.app.store.get('task','unchanged')['reference']),a)
        self.assertEqual(self.app.store.reference(digest(b)),b)
        self.assertEqual(local.read_bytes(),original)
        self.assertEqual((self.bundled/'existing.json').read_bytes(),self.builtin_raw)

    def test_invalid_or_changed_file_cannot_partially_commit(self):
        good=json.dumps(reference()).encode()
        cases=[(b'not JSON','github_invalid_file'), (b'{}','github_invalid_file'),
               (json.dumps(dict(reference(),provider_map=3)).encode(),'github_invalid_file')]
        for raw,reason in cases:
            self.listing({'good.json':good,'bad.json':raw})
            self.assertEqual(self.update()['error'],reason)
            self.assertEqual(len(self.app.store.catalog()),1)
        self.listing({'good.json':good,'bad.json':b'{}'})
        self.responses[RAW+'bad.json']=Response(b'[]')
        self.assertEqual(self.update()['error'],'github_changed')
        self.assertEqual(self.app.store.list('github_reference'),[])
        self.assertEqual(self.app.store.list('github_sync'),[])

    def test_storage_failure_rolls_back(self):
        self.app.store.db.execute("CREATE TRIGGER fail_meta BEFORE INSERT ON items WHEN NEW.kind='github_reference' BEGIN SELECT RAISE(ABORT,'test'); END;")
        self.listing({'one.json':json.dumps(reference()).encode()})
        self.assertEqual(self.update()['error'],'github_store_error')
        self.assertEqual(len(self.app.store.catalog()),1)
        self.assertEqual(self.app.store.list('reference_snapshot'),[])

    def test_private_repository_rate_limit_network_and_redirect(self):
        for reply,code in [(Response(status=404),'github_not_public'), (Response(status=429),'github_rate_limit'),
                           (Response(status=302),'github_network_error'), (requests.Timeout('private text'),'github_network_error')]:
            self.responses[DIRECTORY]=reply
            self.assertEqual(self.update()['error'],code)
            self.assertNotIn('private text',str(self.app.reference_sync.snapshot()))
        self.assertEqual(self.calls,[DIRECTORY]*4)

    def test_only_public_github_folder_and_sane_entry_paths(self):
        for source in [None,'http://127.0.0.1/','https://github.com@other.invalid/a/b/tree/main',
                       SOURCE+'/..', SOURCE+'?token=secret', SOURCE+'#id',SOURCE+'/foo%2fbar',
                       'https://github.com/a/b/blob/main/test.json']:
            with self.assertRaisesRegex(SyncError,'github_folder_invalid'):
                self.app.dispatch('reference_sync',{'source':source})
        self.assertFalse(self.calls)
        self.assertEqual(parse_folder(SOURCE+'/')[0],SOURCE)
        for change in [dict(name='../other.json'),dict(path='elsewhere/test.json'),dict(sha='other'),dict(size=MAX_FILE+1)]:
            row={**entry('test.json',b'json'),**change}
            with self.assertRaises(SyncError):
                directory_files(json.dumps([row]).encode(),'resources/references')

    def test_double_click_and_bootstrap_do_not_start_more_downloads(self):
        gate=threading.Event()
        self.listing({'one.json':json.dumps(reference()).encode()})
        response=self.responses[DIRECTORY]
        self.responses[DIRECTORY]=lambda:(gate.wait(2),response)[1]
        try:
            for _ in range(2):
                self.assertEqual(self.app.dispatch('reference_sync',{'source':SOURCE})['status'],'running')
            self.assertEqual(len(self.app.dispatch('bootstrap',{})['references']),1)
        finally:
            gate.set()
        self.assertEqual(self.update(False)['added'],1)
        self.assertEqual(self.calls,[DIRECTORY,RAW+'one.json'])

    def test_kbf_defaults_combine_original_and_monthly_references_only(self):
        self.assertEqual(parse_folder('https://github.com/Ooo0ption/KBF.git')[0],DEFAULT_FOLDER)
        tree_url='https://api.github.com/repos/Ooo0ption/KBF/git/trees/main?recursive=1'
        paths=['probes/reference/a.json','probes/reference_202611/b.json','probes/reference_202701/c.json']
        rows=[]
        for i,path in enumerate(paths+['probes/generated/d.json','probes/reference_202611/test/skip.json',
                                      'settings.json','probes/reference_old/e.json','probes/reference/link.json']):
            raw=json.dumps(reference('fixture/'+str(i))).encode()
            rows.append(dict(type='blob',path=path,sha=entry('',raw)['sha'],size=len(raw),
                             mode='120000' if path.endswith('link.json') else '100644'))
            if path in paths:
                self.responses['https://raw.githubusercontent.com/Ooo0ption/KBF/main/'+path]=Response(raw)
        self.responses[tree_url]=Response(json.dumps(dict(truncated=False,tree=rows)).encode())
        self.app.dispatch('reference_sync',{})
        self.assertEqual(self.update(False)['added'],3)
        self.assertEqual(len(self.calls),4)
        self.responses[tree_url]=Response(json.dumps(dict(truncated=True,tree=rows)).encode())
        self.app.dispatch('reference_sync',{})
        self.assertEqual(self.update(False)['error'],'github_size_limit')
        self.assertEqual(len(self.calls),5)

    def test_current_distribution_is_supported_and_unchanged_files_are_skipped(self):
        files={p.name:p.read_bytes() for p in (ROOT/'resources/references').glob('*.json')}
        self.assertTrue(files)
        for raw in files.values():
            decode_reference(raw)
        self.close()
        self.bundled=ROOT/'resources/references'
        self.app=self.open_app()
        self.listing(files)
        self.assertEqual(self.update()['added'],0)
        self.assertEqual(self.calls,[DIRECTORY])


if __name__=='__main__':unittest.main()

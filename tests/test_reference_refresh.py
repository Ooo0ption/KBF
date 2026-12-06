"""User folder additions must be visible without restarting or sending requests."""
import json,tempfile,sys,unittest,shutil
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'engines/kbf'))
from core import Store, digest, environment
from service import App

def reference(model='openai/fixture', n=12):
 return {'reference_model':model,'timestamp':'2026-12-03T00:00:00','probes':[{'domain':'physics','name':f'item-{i}','value':10.0} for i in range(n)],'target_results':{model.split('/')[-1]:{'total':n,'hamming':1}}}

class ReferenceRefreshTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
  self.store=Store(self.root/'data',self.root/'bundled')
 def tearDown(self):self.store.db.close();self.tmp.cleanup()
 def write(self,name,ref):
  p=self.store.refs_dir/name;p.write_text(json.dumps(ref));return p
 def test_drop_after_startup_becomes_selectable_with_self_test(self):
  self.assertEqual(self.store.catalog(),[])
  ref=reference();self.write('new.json',ref)
  rows=self.store.catalog();self.assertEqual(len(rows),1)
  self.assertEqual(rows[0]['id'],digest(ref));self.assertEqual(rows[0]['source'],'user');self.assertTrue(rows[0]['baseline_available'])
  self.assertIsNone(self.store.published_baseline(digest(ref))) # Do not promote a user file to bundled provenance.
  self.assertIsNotNone(self.store.resolve_calibration(digest(ref),environment('api',{'batch_size':100})))
 def test_refresh_does_not_reparse_unchanged_files_or_send_network_requests(self):
  p=self.write('new.json',reference());self.store.catalog()
  with patch.object(Path,'read_bytes',side_effect=AssertionError('unexpected reparse')),patch('requests.post',side_effect=AssertionError('network')):
   self.assertEqual(len(self.store.catalog()),1)
 def test_replace_and_remove_keep_history_snapshot_but_update_catalog(self):
  first=reference();p=self.write('new.json',first);self.store.catalog()
  newer=reference('openai/other');p.write_text(json.dumps(newer))
  self.assertEqual([r['id'] for r in self.store.catalog()],[digest(newer)])
  self.assertEqual(self.store.reference(digest(first)),first)
  p.unlink();self.assertEqual(self.store.catalog(),[])
  reopened=Store(self.root/'data',self.root/'bundled')
  try:
   self.assertEqual(reopened.catalog(),[])
   self.assertEqual(reopened.reference(digest(first)),first)
   self.assertEqual(reopened.reference(digest(newer)),newer)
  finally:reopened.db.close()
 def test_invalid_file_is_reported_and_can_be_corrected(self):
  bad=self.write('bad.json',[]);self.write('good.json',reference())
  self.assertEqual(len(self.store.catalog()),1)
  self.assertEqual(self.store.reference_errors,[{'file':'bad.json','reason':'invalid_reference'}])
  bad.write_text(json.dumps(reference('anthropic/fixture')))
  self.assertEqual(len(self.store.catalog()),2);self.assertEqual(self.store.reference_errors,[])
 def test_bom_uppercase_extension_and_duplicates(self):
  ref=reference();(self.store.refs_dir/'new.JSON').write_text(json.dumps(ref),encoding='utf-8-sig');self.write('same.json',ref)
  self.assertEqual(len(self.store.catalog()),1)
 def test_missing_baseline_is_not_fabricated(self):
  ref=reference();ref.pop('target_results');self.write('unverified.json',ref)
  self.assertFalse(self.store.catalog()[0]['baseline_available'])
  self.store.calibrate(digest(ref),[10.]*12,environment('api'),'fixture')
  self.assertTrue(self.store.catalog()[0]['baseline_available'])
 def test_asset_dropped_in_folder_is_loaded_idempotently(self):
  ref=reference();rid=self.store.import_reference(ref)
  self.store.calibrate(rid,[10.]*12,environment('api'),'fixture')
  asset=self.store.export_asset(rid)
  (self.store.refs_dir/'asset.json').write_text(json.dumps(asset))
  self.assertEqual(len(self.store.catalog()),1)
  before=len(self.store.list('calibration'));self.store.catalog();self.assertEqual(len(self.store.list('calibration')),before)
 def test_bootstrap_refresh_includes_new_file_and_validation_diagnostics(self):
  app=App(self.root/'app-data',self.root/'bundled',self.root/'home',codec=lambda *_:self.fail('credentials accessed'))
  try:
   self.assertEqual(app.dispatch('bootstrap',{})['references'],[])
   (app.store.refs_dir/'new.json').write_text(json.dumps(reference()))
   (app.store.refs_dir/'broken.json').write_text('{')
   data=app.dispatch('bootstrap',{})
   self.assertEqual(len(data['references']),1);self.assertTrue(data['references'][0]['baseline_available'])
   self.assertEqual(data['reference_errors'][0]['file'],'broken.json')
  finally:app.close();app.store.db.close()

if __name__=='__main__':unittest.main()

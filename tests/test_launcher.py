import hashlib,json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
import launcher as l

class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.root=Path(self.tmp.name); (self.root/'app').mkdir(); (self.root/'app/index.html').write_bytes(l.BASE.read_bytes()); self.s=l.State(self.root); self.s.configure({'repo':'owner/Slowly-Health','auto':True})
        self.base_version=l.html_version(l.BASE.read_bytes()); a,b,c=l.ver(self.base_version); self.next_version=f'{a}.{b}.{c+1}'
        self.raw=l.BASE.read_bytes().replace(f'content="{self.base_version}"'.encode(),f'content="{self.next_version}"'.encode(),1)
        self.rel={'tag_name':'v'+self.next_version,'draft':False,'prerelease':False,'body':'Test release','assets':[{'name':l.ASSET,'state':'uploaded','browser_download_url':'https://github.com/owner/Slowly-Health/releases/download/v'+self.next_version+'/'+l.ASSET,'digest':'sha256:'+hashlib.sha256(self.raw).hexdigest(),'size':len(self.raw)}]}
        self.data={'days':{'2026-12-15':{'values':{'h1':2}}},'habits':[{'id':'h1'}],'settings':{'work':30,'rest':5}}
    def tearDown(self): self.tmp.cleanup()
    def check(self):
        with patch('launcher.read_remote',return_value=json.dumps(self.rel).encode()): return self.s.check()
    def test_persistence_and_conflict(self):
        self.assertEqual(self.s.save({'revision':0,'data':self.data})['revision'],1)
        self.assertEqual(l.State(self.root).record['data'],self.data)
        with self.assertRaises(ValueError): self.s.save({'revision':0,'data':{}})
    def test_import_backup(self):
        self.s.save({'revision':0,'data':self.data}); self.s.save({'revision':1,'data':self.data,'import':True}); self.assertEqual(len(list(self.s.backups.glob('*.json'))),1)
    def test_upgrade_rollback_keeps_data(self):
        self.s.save({'revision':0,'data':self.data}); self.assertTrue(self.check()['available'])
        with patch('launcher.read_remote',return_value=self.raw): self.s.install(self.next_version)
        self.assertEqual(l.State(self.root).info()['version'],self.next_version); self.assertEqual(self.s.record['data'],self.data)
        self.s.rollback(); self.assertEqual(l.State(self.root).info()['version'],self.base_version); self.assertEqual(self.s.record['data'],self.data); self.assertEqual(len(list(self.s.backups.glob('*.json'))),2)
    def test_corrupt_download(self):
        self.check()
        with patch('launcher.read_remote',return_value=b'bad'),self.assertRaises(ValueError): self.s.install(self.next_version)
        self.assertEqual(self.s.info()['version'],self.base_version); self.assertFalse(self.s.pointer.exists())
    def test_no_digest(self):
        self.rel['assets'][0]['digest']=''
        with self.assertRaises(ValueError): self.check()
    def test_reject_prerelease(self):
        self.rel['prerelease']=True
        with self.assertRaises(ValueError): self.check()
    def test_network_failure_keeps_data(self):
        self.s.save({'revision':0,'data':self.data})
        with patch('launcher.read_remote',side_effect=OSError('offline')),self.assertRaises(OSError): self.s.check()
        self.assertEqual(self.s.record['data'],self.data)
    def test_unconfigured(self):
        self.s.configure({'repo':'','auto':True}); self.assertFalse(self.s.check()['available'])
    def test_invalid_repo(self):
        with self.assertRaises(ValueError): self.s.configure({'repo':'http://example.org','auto':True})
    def test_reject_wrong_download_source(self):
        self.rel['assets'][0]['browser_download_url']='https://example.org/file.html'
        with self.assertRaises(ValueError): self.check()
    def test_invalid_version(self):
        self.rel['tag_name']='v2.4.0-beta'
        with self.assertRaises(ValueError): self.check()
    def test_same_version(self):
        self.rel['tag_name']='v'+self.base_version; self.assertFalse(self.check()['available'])
if __name__=='__main__': unittest.main()

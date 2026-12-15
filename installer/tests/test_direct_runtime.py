"""Offline checks of first-install interruption and resumption, no runtime download."""
from pathlib import Path
import tempfile, unittest, hashlib, sys
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'direct'))
import direct_runtime as dr


class DirectTest(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.slot=Path(tmp.name).resolve()
        self.cache=self.slot/'cache'
        (self.slot/'state').mkdir()
        self.targets={}
        self.files={}
        self.verified={}
        for key in ('first','second','third'):
            rel='path/'+key
            name='module/'+'x'*120+'/module.py'
            doc=key.encode()
            self.files[key]=name,doc
            self.verified[key]=dict(files=1,bytes=len(doc),sha256=hashlib.sha256(
                (rel+'/'+name).encode()+b'\0'+hashlib.sha256(doc).digest()).hexdigest())
            self.targets[key]=dict(root=rel,**self.verified[key])
        self.calls=0

    def populate(self, temp, downloads, offline, report):
        self.calls+=1
        for key,g in self.targets.items():
            name,doc=self.files[key]
            dr.save(temp/g['root']/name, None)
            (temp/g['root']/name).write_bytes(doc)
        return self.verified

    def deploy(self,callback=lambda _:None):
        with patch.object(dr.wheels,'install_wheels',side_effect=self.populate):
            return dr.promote(self.cache,self.slot/'packages/direct',self.targets,'f'*64,True,callback)

    def test_resume(self):
        def interrupt(_):
            raise dr.Paused()
        with self.assertRaises(dr.Paused):
            self.deploy(interrupt)
        self.assertEqual(self.deploy(),self.verified)
        self.assertEqual(self.calls,1)

    def test_restart_after_directory_commit(self):
        save=dr.save
        def interrupted(p,obj):
            if p.name=='wheels-ready.json':
                raise dr.Paused()
            save(p,obj)
        with patch.object(dr,'save',side_effect=interrupted):
            with self.assertRaises(dr.Paused):
                self.deploy()
        self.assertEqual(self.deploy(),self.verified)
        self.assertEqual(self.calls,1)

    def test_interrupted_stage_changed_before_resume(self):
        # The first directory has moved. The other two still belong to the stage.
        def interrupt(_):
            raise dr.Paused()
        with self.assertRaises(dr.Paused):
            self.deploy(interrupt)
        pending = self.slot / 'state/wheels-complete/path/third' / self.files['third'][0]
        pending.write_bytes(b'wrong')
        with self.assertRaisesRegex(ValueError, 'Unqualified runtime group'):
            self.deploy()
        self.assertFalse((self.cache / 'path/second').exists())
        self.assertFalse((self.cache / 'path/third').exists())
        self.assertEqual(pending.read_bytes(), b'wrong')
        self.assertEqual(self.calls, 1)

    def test_denied_receipt_commit_leaves_no_temporary_file(self):
        receipt = self.slot / 'state/receipt.json'
        with patch.object(Path, 'rename', side_effect=PermissionError('fixture denied')):
            with self.assertRaisesRegex(PermissionError, 'fixture denied'):
                dr.save(receipt, {'passed': True})
        self.assertEqual(list(receipt.parent.iterdir()), [])

    def test_unowned_and_extra_file(self):
        p=self.cache/'path/second/foo'
        dr.save(p,True)
        with self.assertRaises(ValueError):
            self.deploy()
        self.assertEqual(self.calls,0)
        self.assertTrue(dr.read(p))
        p.unlink()
        self.deploy()
        dr.save(p,True)
        with self.assertRaises(ValueError):
            self.deploy()

    def test_altered_group(self):
        self.deploy()
        (self.cache/'path/first'/self.files['first'][0]).write_bytes(b'x')
        with self.assertRaises(ValueError):
            self.deploy()

if __name__=='__main__':
    unittest.main()

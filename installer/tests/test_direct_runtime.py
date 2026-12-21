"""Offline checks of first-install interruption and resumption, no runtime download."""
from pathlib import Path
import http.client
import io
import itertools
import zipfile
import tempfile, unittest, hashlib, sys
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'direct'))
import direct_runtime as dr


class ProgressTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.path = self.folder/'transfer.json'
        self.meter = dr.RuntimeProgress(self.folder/'pause.requested')

    def test_pause_between_origin_groups_preserves_partial(self):
        downloads = self.folder/'downloads'
        downloads.mkdir()
        part = downloads/'previous.zip.part'
        part.write_bytes(b'resume')
        def pause_after_vc():
            (self.folder/'pause.requested').touch()
            return {'strategy': 'system-v14'}
        with patch.object(dr.origins, '_system_vc', side_effect=pause_after_vc), \
                patch.object(dr.origins, '_on_disk', side_effect=AssertionError('next group started')), \
                self.assertRaises(dr.Paused):
            dr.origins.prepare(self.folder/'cache', downloads, transfer=self.meter)
        self.assertEqual(dr.read(self.path)['name'], dr.origins.VC)
        self.assertEqual(part.read_bytes(), b'resume')
        self.assertFalse((self.folder/'cache').exists())

    def test_throttle_atomic_replacement_and_io_failure(self):
        dr.RuntimeProgress(None).begin('unused', 1, 1)
        dr.RuntimeProgress(self.folder/'other').begin('unused', 1, 1)
        self.assertFalse(self.path.exists())
        with patch.object(dr.time, 'monotonic', side_effect=[0, .01, .2, .6, .61, .62, .63]):
            self.meter.begin('组件', 1, 75)
            self.meter.update('download', 12, 20)
            self.meter.update('download', 14, 20, 2)
            self.assertEqual(dr.read(self.path)['done'], 12)
            self.meter.update('download', 17, 20, 3)
            self.assertEqual(dr.read(self.path), dict(scope='runtime', state='download', name='组件',
                                                      index=1, count=75, done=17, total=20, net=5, session_net=5))
            with patch.object(dr.os, 'replace', side_effect=PermissionError('busy')):
                self.meter.update('check')
            self.assertEqual(dr.read(self.path)['done'], 17)
            self.assertEqual(list(self.folder.iterdir()), [self.path])
            self.meter.update('unpack', 0, 40)
            self.assertEqual(dr.read(self.path)['state'], 'unpack')
            self.meter.begin('next', 2, 75)
            self.assertEqual(dr.read(self.path)['net'], 0)
            self.assertEqual(dr.read(self.path)['session_net'], 5)

    @staticmethod
    def response(url, body, start, size):
        stream = io.BytesIO(body)
        stream.status = 206 if start else 200
        stream.headers = {'Content-Range': f'bytes {start}-{size-1}/{size}'} if start else {}
        stream.geturl = lambda: url
        return stream

    @staticmethod
    def interrupted(url, chunk, start=0, size=0):
        # CPython exposes only complete chunks in IncompleteRead.partial. The
        # dangling 'x' belongs to the truncated chunk and must never be appended.
        status = (f'206 Partial Content\r\nContent-Range: bytes {start}-{size-1}/{size}'
                  if start else '200 OK')
        headers = f'HTTP/1.1 {status}\r\nTransfer-Encoding: chunked\r\n\r\n{len(chunk):x}\r\n'
        sock = Mock()
        sock.makefile.return_value = io.BytesIO(headers.encode('ascii') + chunk + b'\r\n4\r\nx')
        response = http.client.HTTPResponse(sock)
        response.begin()
        response.geturl = lambda: url
        return response

    def component(self, kind, data):
        folder = Path(tempfile.mkdtemp(dir=self.folder))
        url = ('https://github.com/sample.zip' if kind == 'origin'
               else 'https://files.pythonhosted.org/sample.whl')
        item = dict(url=url, bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
        target = folder/url.rsplit('/', 1)[1]
        part = folder/((target.name if kind == 'origin' else item['sha256'])+'.part')
        opener = Mock()
        self.meter.begin(target.name, 1, 1)

        def fetch():
            with patch('time.sleep'), patch.object(dr.origins, 'build_opener', return_value=opener):
                if kind == 'origin':
                    return dr.origins._acquire(folder, item, True, self.meter, repair=True)
                return dr.wheels._fetch(item, folder, False, opener, self.meter)
        return url, target, part, opener, fetch

    def test_incomplete_chunk_resumes_from_115948_bytes(self):
        data = b'a'*115948 + b'finish'
        for kind in ('origin', 'wheel'):
            with self.subTest(kind=kind):
                url, target, part, opener, fetch = self.component(kind, data)
                opener.open.side_effect = [self.interrupted(url, data[:115948]),
                                           self.response(url, data[115948:], 115948, len(data))]
                self.assertEqual(fetch(), target)
                self.assertEqual(target.read_bytes(), data)
                self.assertFalse(part.exists())
                self.assertEqual([c.args[0].get_header('Range') for c in opener.open.call_args_list],
                                 [None, 'bytes=115948-'])
                self.assertEqual(dr.read(self.path)['net'], len(data))

    def test_repeated_truncation_is_bounded_and_keeps_the_partial(self):
        self.assertEqual(sum(dr.wheels.RETRY_SECONDS), 600)
        for kind in ('origin', 'wheel'):
            with self.subTest(kind=kind):
                raw = b'abcdefghijklmnopq'
                url, target, part, opener, fetch = self.component(kind, raw)
                opener.open.side_effect = [self.interrupted(url, bytes([b]), n, len(raw))
                                           for n, b in enumerate(raw[:-1])]
                with self.assertRaisesRegex(OSError, r'16 次'):
                    fetch()
                self.assertEqual([c.args[0].get_header('Range') for c in opener.open.call_args_list],
                                 [None] + [f'bytes={n}-' for n in range(1, 16)])
                self.assertEqual(part.read_bytes(), raw[:-1])
                self.assertFalse(target.exists())

    def test_pause_before_retry_keeps_received_prefix(self):
        for kind in ('origin', 'wheel'):
            with self.subTest(kind=kind):
                url, target, part, opener, fetch = self.component(kind, b'abcdef')
                def pause_during_download(*args, **kwargs):
                    self.meter.pause_file.touch()
                    return self.interrupted(url, b'abc')
                opener.open.side_effect = pause_during_download
                with self.assertRaises(dr.Paused):
                    fetch()
                self.meter.pause_file.unlink()
                opener.open.assert_called_once()
                self.assertEqual(part.read_bytes(), b'abc')
                self.assertFalse(target.exists())

    def test_pause_mid_response_then_restart(self):
        data = b'x' * (dr.wheels.CHUNK // 8) + b'last'
        for kind in ('origin', 'wheel'):
            with self.subTest(kind=kind):
                url, target, part, opener, fetch = self.component(kind, data)
                def pause_after_request(*args, **kwargs):
                    self.meter.pause_file.touch()
                    return self.response(url, data, 0, len(data))
                opener.open.side_effect = pause_after_request
                with self.assertRaises(dr.Paused):
                    fetch()
                self.assertEqual(part.read_bytes(), data[:-4])
                self.meter.pause_file.unlink()
                opener.open.side_effect = [self.response(url, data[-4:], len(data)-4, len(data))]
                fetch()
                self.assertEqual(opener.open.call_args.args[0].get_header('Range'), f'bytes={len(data)-4}-')
                self.assertEqual(target.read_bytes(), data)

    def test_wait_through_long_outage_and_repair_local_corruption(self):
        data = b'locked'
        for kind in ('origin', 'wheel'):
            with self.subTest(kind=kind):
                url, target, part, opener, fetch = self.component(kind, data)
                target.write_bytes(b'broken')
                opener.open.side_effect = [TimeoutError()] * 6 + [self.response(url, data, 0, len(data))]
                fetch()
                self.assertEqual(target.read_bytes(), data)
                self.assertEqual(opener.open.call_count, 7)
                self.assertEqual([p.read_bytes() for p in target.parent.glob('damaged-*')], [b'broken'])

    def test_retry_rejects_wrong_origin_and_local_io_immediately(self):
        import ssl
        for exc in (PermissionError(), ssl.SSLCertVerificationError()):
            with self.subTest(exc=exc):
                _, target, _, opener, fetch = self.component('wheel', b'data')
                opener.open.side_effect = exc
                with self.assertRaises(type(exc)):
                    fetch()
                opener.open.assert_called_once()
                self.assertFalse(target.exists())

    def test_unpinned_source_zip_can_retry_when_server_ignores_range(self):
        item = dict(url='https://codeload.github.com/sample/project/zip/ref',
                    repo='sample/project', ref='ref')
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w') as archive:
            archive.writestr('project-ref/file', b'contents')
        data = stream.getvalue()
        with patch('time.sleep'), patch.object(dr.origins, 'build_opener') as opener:
            request = opener.return_value.open
            request.side_effect = [self.interrupted(item['url'], data[:16]),
                                   self.response(item['url'], data, 0, len(data))]
            result = dr.origins._acquire(self.folder, item, True)
        self.assertEqual(request.call_args.args[0].get_header('Range'), 'bytes=16-')
        self.assertEqual(result.read_bytes(), data)
        self.assertFalse((self.folder/'project-ref.zip.part').exists())

    def test_retry_still_refuses_wrong_range_and_unapproved_host(self):
        for kind, unsafe_host in itertools.product(('origin', 'wheel'), (False, True)):
            with self.subTest(kind=kind, unsafe_host=unsafe_host):
                data = b'abcdef'
                url, target, part, opener, fetch = self.component(kind, data)
                start = 3 if unsafe_host else 2
                retry = self.response('https://example.invalid/'+target.name if unsafe_host else url,
                                      data[start:], start, len(data))
                opener.open.side_effect = [self.interrupted(url, data[:3]), retry]
                with self.assertRaises(ValueError):
                    fetch()
                self.assertEqual(opener.open.call_count, 2)
                self.assertEqual(part.read_bytes(), b'abc')
                self.assertFalse(target.exists())

    def test_resumed_transfer_requires_the_original_hash(self):
        for kind in ('origin', 'wheel'):
            with self.subTest(kind=kind):
                url, target, part, opener, fetch = self.component(kind, b'abcdef')
                opener.open.side_effect = [self.interrupted(url, b'abc'),
                                           self.response(url, b'bad', 3, 6),
                                           self.response(url, b'badbad', 0, 6)]
                with self.assertRaisesRegex(ValueError, 'SHA-256'):
                    fetch()
                self.assertEqual(opener.open.call_count, 3)
                self.assertIsNone(opener.open.call_args.args[0].get_header('Range'))
                self.assertCountEqual([p.read_bytes() for p in target.parent.glob('damaged-*')],
                                      [b'abcbad', b'badbad'])
                self.assertFalse(target.exists())

    def test_wheel_retry_preserves_net_and_uses_http_size(self):
        raw = b'12345678'
        url = 'https://files.pythonhosted.org/example.whl'
        wheel = dict(url=url, sha256=hashlib.sha256(raw).hexdigest(), bytes=200)
        part = self.folder/(wheel['sha256']+'.part')
        part.write_bytes(raw[:3])
        opener = Mock()
        opener.open.side_effect = [self.response(url, raw[3:6], 3, 8), self.response(url, raw[6:], 6, 8)]
        self.meter.begin('example', 1, 75)
        with patch.object(dr.wheels.time, 'sleep') as sleep:
            sleep.side_effect = lambda _: self.assertEqual(dr.read(self.path)['state'], 'retry')
            path = dr.wheels._fetch(wheel, self.folder, False, opener, self.meter)
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(dr.read(self.path)['net'], 5)
        self.assertEqual(dr.read(self.path)['state'], 'check')
        self.meter.begin('cached', 2, 75)
        dr.wheels._fetch(wheel, self.folder, True, opener, self.meter)
        self.assertEqual(dr.read(self.path)['net'], 0)
        for start in (0, 3):
            part.write_bytes(raw[:3])
            opener.open.side_effect = [self.response(url, raw[start:], start, 8)]
            self.meter.begin('example', 1, 75)
            with patch.object(dr.time, 'monotonic', side_effect=itertools.count()):
                dr.wheels._transfer(wheel, part, opener, self.meter)
            data = dr.read(self.path)
            self.assertEqual((data['total'], data['done'], data['net']), (8 if start else 0, 8, 8-start))

    def test_resumed_origin_download_and_local_unpack(self):
        raw = b'abcde'
        item = dict(url='https://github.com/file.zip', bytes=5, sha256=hashlib.sha256(raw).hexdigest())
        (self.folder/'file.zip.part').write_bytes(raw[:2])
        self.meter.begin('sample', 2, 8)
        with patch.object(dr.origins, 'build_opener') as opener:
            opener.return_value.open.return_value = self.response(item['url'], raw[2:], 2, 5)
            path = dr.origins._acquire(self.folder, item, True, self.meter)
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(dr.read(self.path)['net'], 3)
        checksum = hashlib.sha256(b'x/sample\0'+hashlib.sha256(raw).digest()).hexdigest()
        spec = dict(base='x/', files=['sample'], lock=dict(bytes=5, files=1, sha256=checksum))
        with patch.dict(dr.origins.TARGETS, sample=spec), \
                patch.object(dr.time, 'monotonic', side_effect=itertools.count()):
            dr.origins._publish(self.folder, 'sample', [('x/sample', raw)], self.meter)
            data = dr.read(self.path)
            self.assertEqual((data['state'],data['done'],data['total'],data['net']), ('unpack',5,5,3))
            self.assertEqual(list(dr.origins._on_disk(self.folder, 'sample', self.meter)), [('x/sample',raw)])
            self.assertEqual(dr.read(self.path)['state'], 'check')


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

    def populate(self, temp, downloads, offline, report, transfer, selected):
        self.calls+=1
        for key in selected:
            g = self.targets[key]
            name,doc=self.files[key]
            dr.save(temp/g['root']/name, None)
            (temp/g['root']/name).write_bytes(doc)
        return {key:self.verified[key] for key in selected}

    def deploy(self,callback=lambda _:None, *, repair=False):
        with patch.object(dr.wheels,'install_wheels',side_effect=self.populate):
            return dr.promote(self.cache,self.slot/'packages/direct',self.targets,'f'*64,True,callback,
                              repair=repair)

    def test_resume(self):
        def interrupt(_):
            raise dr.Paused()
        with self.assertRaises(dr.Paused):
            self.deploy(interrupt)
        self.assertEqual(self.deploy(),self.verified)
        self.assertEqual(self.calls,len(self.targets))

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
        self.assertEqual(self.calls,len(self.targets))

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
        self.assertEqual(self.calls, len(self.targets))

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

    def test_verify_only_and_recover_single_damaged_group(self):
        self.deploy()
        self.assertEqual(dr.verify_groups(self.cache, self.targets, None), self.verified)
        member = self.cache/'path/second'/self.files['second'][0]
        member.write_bytes(b'damaged')
        with self.assertRaises(dr.wheels.GroupMismatch):
            dr.verify_groups(self.cache, self.targets, None)
        self.assertEqual(member.read_bytes(), b'damaged')
        self.assertEqual(self.deploy(repair=True), self.verified)
        self.assertEqual(self.calls, len(self.targets)+1)
        self.assertEqual(member.read_bytes(), b'second')
        self.assertEqual([(p/self.files['second'][0]).read_bytes()
                          for p in (self.slot/'state').glob('damaged-*')], [b'damaged'])

    def test_resume_before_all_groups_staged(self):
        original = dr._stage_group
        def stage(name, *args):
            if name == 'second':
                raise dr.Paused()
            return original(name, *args)
        with patch.object(dr, '_stage_group', side_effect=stage), self.assertRaises(dr.Paused):
            self.deploy()
        self.assertFalse((self.slot/'state/wheels-ready.json').exists())
        self.assertEqual(self.calls, 1)
        self.assertEqual(self.deploy(), self.verified)
        self.assertEqual(self.calls, len(self.targets))

    def test_guard_only_accepted_with_complete_6gb_evidence(self):
        relative = 'comfy_kitchen/sage_attention.py'
        original, guarded = b'fixture-original', b'fixture-guarded'
        before, after = [hashlib.sha256(data).hexdigest() for data in (original, guarded)]
        spec = {}
        for key in ('py311-cu128', 'ming-kitchen'):
            member = self.cache/key/relative
            member.parent.mkdir(parents=True)
            member.write_bytes(guarded)
            spec[key] = dict(root=key, files=1, bytes=len(original), sha256=hashlib.sha256(
                (key+'/'+relative).encode()+b'\0'+bytes.fromhex(before)).hexdigest())
        backup = self.slot/'state/07B-attention-original.py.bak'
        backup.write_bytes(original)
        proof = dict(profile='compat6-cu128', gpu='fixture', passed=True,
                     attention_sha256=dict(h3=after, ming=after),
                     checks=[dict(backend=stage, torch='2.10.0+cu128', sdpa=True, w4a8=256)
                             for stage in ('h3', 'ming')])
        dr.save(self.slot/'state/compat-probe.json', proof)
        with patch.object(dr,'ORIGINAL',before), patch.object(dr,'GUARDED',after):
            self.assertEqual(set(dr.verify_groups(self.cache, spec, None, True)), set(spec))
            with self.assertRaises(dr.wheels.GroupMismatch):
                dr.verify_groups(self.cache, spec, None)
            backup.write_bytes(b'wrong')
            with self.assertRaisesRegex(ValueError, '07-B'):
                dr.verify_groups(self.cache, spec, None, True)
            backup.write_bytes(original)
            member.write_bytes(original)
            with self.assertRaisesRegex(ValueError, '07-B'):
                dr.verify_groups(self.cache, spec, None, True)

if __name__=='__main__':
    unittest.main()

"""Read-only direct source lock verification. Run against a qualified local archive."""
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'direct'))
import origins as o


class Origins(unittest.TestCase):
    def test_retry_only_transient_windows_file_locks(self):
        locked = PermissionError()
        locked.winerror = 32
        from unittest.mock import Mock
        read = Mock(side_effect=[locked, "verified"])
        with patch("time.sleep") as delay:
            self.assertEqual(o.retry_locked(read), "verified")
            delay.assert_called_once_with(1)
        denied = Mock(side_effect=PermissionError("denied"))
        with self.assertRaises(PermissionError):
            o.retry_locked(denied)
        denied.assert_called_once()

    def test_complete_source_zip_partial_is_reused_and_checked(self):
        item = dict(url="https://codeload.github.com/example/test/zip/ref", repo="example/test", ref="ref")
        with tempfile.TemporaryDirectory() as t, patch.object(o, "build_opener") as opener:
            partial = Path(t) / "test-ref.zip.part"
            with zipfile.ZipFile(partial, "w") as package:
                package.writestr("test-ref/file", b"raw")
            expected = partial.read_bytes()
            self.assertEqual(o._acquire(Path(t), item, True, repair=True).read_bytes(), expected)
            opener.assert_not_called()

    @unittest.skipUnless(sys.platform == "win32", "Tests the Windows PowerShell bootstrap")
    def test_bootstrap_recovers_without_system_python(self):
        # Load the shipping definitions verbatim and replace the HTTP boundary only.
        script = r"""
$ErrorActionPreference = 'Stop'
$body = [IO.File]::ReadAllText($env:VE_TEST_PS)
$defs = [scriptblock]::Create($body.Substring(0,$body.IndexOf('if (![Environment]::Is64BitProcess)')))
. $defs -Root $env:VE_TEST_SLOT -Downloads $env:VE_TEST_SLOT -Online
$size = 6
$expected = 'bef57ec7f53a6d40beb640a780a639c83bc29ac8a9816f1fc6c5c6dcd93c4721'
function Start-Sleep([int]$Seconds) { $script:sleeps++ }
function Request-VEInterpreter([long]$Offset) {
    $script:calls++
    if ($script:calls -eq 1) { throw [Net.WebException]::new('offline') }
    if ($script:calls -eq 2 -and $Offset -ne 0) { throw 'Unexpected start' }
    if ($script:calls -eq 3 -and $Offset -ne 3) { throw 'Unexpected resume' }
    $data = if ($Offset) { 'def' } else { 'abc' }
    $response = [pscustomobject]@{
        StatusCode=200; Headers=@{}; ContentLength=(6-$Offset);
        Stream=[IO.MemoryStream]::new([Text.Encoding]::ASCII.GetBytes($data))
    }
    if ($Offset) {
        $response.StatusCode = 206
        $response.Headers['Content-Range'] = "bytes $Offset-5/6"
    }
    $response | Add-Member -MemberType ScriptMethod -Name GetResponseStream -Value { $this.Stream }
    $response | Add-Member -MemberType ScriptMethod -Name Dispose -Value { $this.Stream.Dispose() }
    return $response
}
$script:calls = 0
$script:sleeps = 0
$target = Join-Path $Downloads 'sample'
[IO.File]::WriteAllText($target, 'wrong')
$meter = @{net=0L;monitor=$true}
Get-VEInterpreterArchive $target $meter
if ($script:calls -ne 3 -or $script:sleeps -ne 3 -or $meter.net -ne 6 -or
    [IO.File]::ReadAllText($target) -ne 'abcdef' -or
    !(Get-ChildItem -LiteralPath $Downloads -Filter 'damaged-*')) { throw 'Resume failed' }
Get-VEInterpreterArchive $target $meter
if ($script:calls -ne 3) { throw 'Unexpected refetch' }
$probe = [IO.File]::Open((Join-Path $Downloads 'bad.part'),'CreateNew','ReadWrite','None')
try {
    $probe.WriteByte(97)
    $reply = Request-VEInterpreter 1
    $reply.Headers['Content-Range'] = 'bytes 2-5/6'
    $blocked = $false
    try { Receive-VEInterpreter $reply $probe 1 $meter } catch { $blocked = $true }
    if (!$blocked -or $probe.Length -ne 1) { throw 'Invalid range accepted' }
} finally { $probe.Dispose() }
Write-Output 'PASS bootstrap'
"""
        with tempfile.TemporaryDirectory() as t:
            fixture = Path(t) / "bootstrap-test.ps1"
            fixture.write_text(script, encoding="utf-8-sig")
            shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
            result = subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-File", str(fixture)],
                                    capture_output=True, timeout=45, creationflags=subprocess.CREATE_NO_WINDOW,
                                    env=dict(os.environ, VE_TEST_SLOT=t, VE_TEST_PS=str(o.HERE / "bootstrap.ps1")))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(b"PASS bootstrap", result.stdout)

    def test_repair_quarantines_only_damaged_group_members(self):
        expected = [("a", b"first"), ("b", b"second")]
        digest = hashlib.sha256()
        for name, data in expected:
            digest.update(name.encode() + b"\0" + hashlib.sha256(data).digest())
        spec = {"lock": {"files": 2, "bytes": 11, "sha256": digest.hexdigest()}}
        with tempfile.TemporaryDirectory() as t, patch.dict(o.TARGETS, fixture=spec):
            root = Path(t) / "cache"
            root.mkdir()
            (root / "a").write_bytes(b"bad")
            (root / "b").write_bytes(b"second")
            stamp = (root / "b").stat().st_mtime_ns
            o._publish(root, "fixture", expected, repair_root=Path(t))
            self.assertEqual((root / "a").read_bytes(), b"first")
            self.assertEqual((root / "b").stat().st_mtime_ns, stamp)
            self.assertEqual([p.read_bytes() for p in Path(t).glob("damaged-*")], [b"bad"])

    def test_repair_missing_python_marker_and_reject_read_only_repair(self):
        marker = "Lib/EXTERNALLY-MANAGED"
        name = "python/" + marker
        marker_data = (b"[externally-managed]\n"
                       b"Error=This Python installation is managed by uv and should not be modified.\n")
        digest = hashlib.sha256(name.encode() + b"\0" + hashlib.sha256(marker_data).digest()).hexdigest()
        spec = dict(base="python/", files=[marker], lock=dict(files=1, bytes=len(marker_data), sha256=digest))
        with tempfile.TemporaryDirectory() as t, patch.dict(o.TARGETS, cpython=spec), \
                patch.object(o, "_check_lock"), patch.object(o, "_acquire") as acquire, \
                patch.object(o, "_python_members", return_value=[(name, marker_data)]):
            root, download = Path(t) / "cache", Path(t) / "downloads"
            download.mkdir()
            with self.assertRaises(FileNotFoundError):
                o.prepare(root, download, python_only=True, verify_only=True)
            acquire.assert_not_called()
            o.prepare(root, download, python_only=True, repair=True)
            self.assertEqual((root / name).read_bytes(), marker_data)
            self.assertEqual(o.prepare(root, download, python_only=True, verify_only=True), {"cpython": spec["lock"]})
            acquire.assert_called_once()

    def test_repair_corrupt_source_zip_revalidates_member_group(self):
        item = o.META["sources"][0]
        key = item["name"]
        raw = b"source"
        digest = hashlib.sha256(b"src/test\0" + hashlib.sha256(raw).digest()).hexdigest()
        spec = dict(base="src/", files=["test"], lock=dict(files=1, bytes=len(raw), sha256=digest))
        with tempfile.TemporaryDirectory() as t, patch.dict(o.TARGETS, {key:spec}, clear=True), \
                patch.object(o, "_check_lock"), patch.object(o, "build_opener") as opener:
            root, downloads = Path(t) / "cache", Path(t) / "downloads"
            downloads.mkdir()
            path = downloads / (item["repo"].split("/")[-1] + "-" + item["ref"] + ".zip")
            path.write_bytes(b"garbage")
            stream = io.BytesIO()
            with zipfile.ZipFile(stream, "w") as z:
                z.writestr("project/test", raw)
            stream.seek(0)
            stream.status, stream.headers = 200, {}
            stream.geturl = lambda: item["url"]
            opener.return_value.open.return_value = stream
            self.assertEqual(o.prepare(root, downloads, online=True, repair=True, crt=Path(t)), {key:spec["lock"]})
            self.assertEqual((root / "src/test").read_bytes(), raw)
            self.assertEqual([p.read_bytes() for p in downloads.glob("damaged-*")], [b"garbage"])

    def test_standalone_python_projection(self):
        # The raw standalone tar lacks uv's BUILD and EXTERNALLY-MANAGED.
        # Test that shape directly, never rebuild it from an installed tree.
        marker = "Lib/EXTERNALLY-MANAGED"
        base = o.TARGETS["cpython"]["base"]
        exe = b"fixture"
        marker_bytes = (b"[externally-managed]\n"
                        b"Error=This Python installation is managed by uv and should not be modified.\n")
        self.assertEqual(hashlib.sha256(marker_bytes).hexdigest(),
                         "d9464392449b553040ca45de3dbce3bb5c3af66e4c807bbd720ab8fd98bb4c54")
        expected = [(base + n, data) for n, data in
                    [("BUILD", b"20260602"), (marker, marker_bytes), ("python.exe", exe)]]
        group = hashlib.sha256()
        for n, data in expected:
            group.update(n.encode() + b"\0" + hashlib.sha256(data).digest())
        cfg = dict(base=base, files=["BUILD", marker, "python.exe"],
                   lock=dict(files=3, bytes=sum(len(d) for _, d in expected), sha256=group.hexdigest()))
        with tempfile.TemporaryDirectory() as t, patch.dict(o.TARGETS, cpython=cfg):
            archive = Path(t) / "python.tar.gz"

            def project(entries):
                with tarfile.open(archive, "w:gz") as tar:
                    for rel, data in entries:
                        entry = tarfile.TarInfo("python/" + rel)
                        entry.size = len(data)
                        tar.addfile(entry, io.BytesIO(data))
                return list(o._python_members(archive))

            files = [("python.exe", exe)]
            rows = project(files)
            self.assertEqual(rows, expected)
            self.assertEqual(o._digest(rows, "cpython"), cfg["lock"])
            with self.assertRaisesRegex(ValueError, "Missing CPython files"):
                project([])
            with self.assertRaisesRegex(ValueError, "Unexpected CPython tar entry"):
                project(files + [(marker, b"x"), (marker, b"y")])
            for name, value in [(marker, b"bad"), ("BUILD", b"20260101")]:
                with self.subTest(name=name), self.assertRaisesRegex(ValueError, "differs"):
                    o._publish(Path(t) / "cache", "cpython", project(files + [(name, value)]))
            self.assertFalse((Path(t) / "cache").exists())

    def test_offline_completed_partial_requires_a_matching_pin(self):
        raw = b"verified upstream"
        item = {"url": "https://github.com/fixture.zip", "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest()}
        with tempfile.TemporaryDirectory() as t, patch.object(o, "build_opener") as opener:
            downloads = Path(t)
            part = downloads / "fixture.zip.part"
            part.write_bytes(b"x" * len(raw))
            with self.assertRaises((ValueError, FileNotFoundError)):
                o._acquire(downloads, item, False)
            self.assertEqual(part.read_bytes(), b"x" * len(raw))
            part.write_bytes(raw)
            target = o._acquire(downloads, item, False)
            self.assertEqual(target.read_bytes(), raw)
            self.assertFalse(part.exists())
            opener.assert_not_called()

    def test_malformed_range_does_not_append_to_partial(self):
        raw = b"abcdefgh"
        item = {"url": "https://github.com/fixture.zip", "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest()}
        with tempfile.TemporaryDirectory() as t, patch.object(o, "build_opener") as opener:
            headers = ("bytes 3-nonsense", "bytes 3-5/8", "bytes 3-7/10", "bytes 3-8/9")
            for number, header in enumerate(headers):
                with self.subTest(header=header):
                    downloads = Path(t) / str(number)
                    downloads.mkdir()
                    part = downloads / "fixture.zip.part"
                    part.write_bytes(raw[:3])
                    response = io.BytesIO(raw[3:])
                    response.status = 206
                    response.headers = {"Content-Range": header}
                    response.geturl = lambda: item["url"]
                    opener.return_value.open.return_value = response
                    with self.assertRaisesRegex(ValueError, "Range"):
                        o._acquire(downloads, item, True)
                    self.assertEqual(part.read_bytes(), raw[:3])
                    self.assertFalse((downloads / "fixture.zip").exists())

    def test_short_response_resumes_from_received_bytes(self):
        raw = b"abcdefgh"
        item = {"url": "https://github.com/fixture.zip", "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest()}
        with tempfile.TemporaryDirectory() as t, patch.object(o, "build_opener") as opener:
            downloads = Path(t)
            short = io.BytesIO(raw[:3])
            short.status = 200
            short.headers = {"Content-Length": "8"}
            remaining = io.BytesIO(raw[3:])
            remaining.status = 206
            remaining.headers = {"Content-Range": "bytes 3-7/8", "Content-Length": "5"}
            short.geturl = remaining.geturl = lambda: item["url"]
            opener.return_value.open.side_effect = [short, remaining]
            def before_retry(_):
                self.assertFalse((downloads / "fixture.zip").exists())
                self.assertEqual((downloads / "fixture.zip.part").read_bytes(), raw[:3])
            with patch("time.sleep", side_effect=before_retry) as delay:
                self.assertEqual(o._acquire(downloads, item, True).read_bytes(), raw)
            delay.assert_called_once()
            self.assertEqual(opener.return_value.open.call_count, 2)
            self.assertEqual(opener.return_value.open.call_args.args[0].get_header("Range"), "bytes=3-")
            self.assertFalse((downloads / "fixture.zip.part").exists())

    def test_preexisting_conflict_blocks_whole_group(self):
        rows = [("first.txt", b"first"), ("second.txt", b"second")]
        fingerprint = hashlib.sha256()
        for name, data in rows:
            fingerprint.update(name.encode() + b"\0" + hashlib.sha256(data).digest())
        spec = {"lock": {"files": 2, "bytes": 11, "sha256": fingerprint.hexdigest()}}
        with tempfile.TemporaryDirectory() as t, patch.dict(o.TARGETS, fixture=spec):
            root = Path(t)
            conflict = root / "second.txt"
            conflict.write_bytes(b"keep")
            with self.assertRaisesRegex(ValueError, "Unexpected existing"):
                o._publish(root, "fixture", rows)
            self.assertEqual(conflict.read_bytes(), b"keep")
            self.assertFalse((root / "first.txt").exists())

    def test_denied_source_rename_preserves_cache(self):
        row = ("source.py", b"inert")
        digest = hashlib.sha256(b"source.py\0" + hashlib.sha256(row[1]).digest()).hexdigest()
        spec = {"lock": {"files": 1, "bytes": len(row[1]), "sha256": digest}}
        with tempfile.TemporaryDirectory() as t, patch.dict(o.TARGETS, fixture=spec):
            root = Path(t)
            with patch.object(Path, "rename", side_effect=PermissionError("access denied")):
                with self.assertRaises(PermissionError):
                    o._publish(root, "fixture", [row])
            self.assertEqual(list(root.iterdir()), [])

    @unittest.skipUnless(os.environ.get("VIDEOENGING_COMPONENT_ARCHIVE"),
                         "Optional local runtime.zip for the 22-member ClipProj projection")
    def test_locked_clipproj_local_projection(self):
        # Source members are real. The ZIP wrapper and resumed HTTPS response are fixtures.
        group = "ComfyUI-ClipProj"
        item = next(s for s in o.META["sources"] if s["name"] == group)
        cfg = o.TARGETS[group]
        stream = io.BytesIO()
        with zipfile.ZipFile(os.environ["VIDEOENGING_COMPONENT_ARCHIVE"]) as legacy, \
                zipfile.ZipFile(stream, "w") as wrapper:
            for rel in cfg["files"]:
                info = legacy.getinfo(cfg["base"] + rel)
                self.assertLessEqual(info.file_size, cfg["lock"]["bytes"])
                wrapper.writestr("fixture/" + rel, legacy.read(info))
        raw = stream.getvalue()
        with tempfile.TemporaryDirectory() as t, patch.object(o, "build_opener") as opener:
            downloads = Path(t) / "下载 cache"
            downloads.mkdir()
            root = Path(t) / "候选 slot"
            filename = f'{group}-{item["ref"]}.zip'
            part = downloads / (filename + ".part")
            part.write_bytes(raw[:16])
            response = io.BytesIO(raw[16:])
            response.status = 206
            response.headers = {"Content-Range": f"bytes 16-{len(raw)-1}/{len(raw)}"}
            response.geturl = lambda: item["url"]
            opener.return_value.open.return_value = response
            source = o._acquire(downloads, item, True)
            request = opener.return_value.open.call_args.args[0]
            self.assertEqual(request.get_header("Range"), "bytes=16-")
            self.assertEqual(o._acquire(downloads, item, False), source)
            opener.return_value.open.assert_called_once()
            rows = list(o._zip_members(source, group))
            name, data = rows[-1]
            damaged = (name, bytes([data[0] ^ 1]) + data[1:])
            with self.assertRaisesRegex(ValueError, "differs"):
                o._publish(root, group, rows[:-1] + [damaged])
            self.assertFalse(root.exists())
            o._publish(root, group, rows)
            before = {name: (root / name).stat().st_mtime_ns for name, _ in rows}
            o._publish(root, group, rows)
            self.assertEqual(before, {name: (root / name).stat().st_mtime_ns for name, _ in rows})
            self.assertEqual(o._digest(o._on_disk(root, group), group), cfg["lock"])

    def test_bad_source(self):
        for remote in ["http://github.com/x", "https://github.com:433/x",
                       "https://user@github.com/a", "https://github.com.evil.test/x"]:
            with self.assertRaises(ValueError):
                o._url_ok(remote)
        for item in [*o.META["sources"], o.META["llama"], o.META["cpython"]]:
            self.assertEqual(o._url_ok(item["url"]), item["url"])

    def test_reject_path_escape(self):
        for name in ["../file", "C:temp", "test\\file", "con.txt", "/test", "file:stream"]:
            with self.assertRaises(ValueError):
                o._path(Path.cwd(), name)

    def test_no_online_fallback(self):
        with tempfile.TemporaryDirectory() as t, patch.object(o, "build_opener") as opener:
            base = Path(t)
            with self.assertRaises(FileNotFoundError):
                o.prepare(base / "root", base / "downloads", python_only=True)
            opener.assert_not_called()
            with self.assertRaises(ValueError):
                o.prepare(base / "root", base / "root/downloads", python_only=True)

    def test_forged_archive(self):
        with tempfile.TemporaryDirectory() as t, patch.object(o, "build_opener") as opener:
            base = Path(t)
            test = {"url": "https://github.com/fixture.zip", "bytes": 3, "sha256": "0" * 64}
            (base / "fixture.zip").write_bytes(b"abc")
            with self.assertRaises(ValueError):
                o._acquire(base, test, True)
            opener.assert_not_called()

    def test_corrupt_group_unpublished(self):
        with tempfile.TemporaryDirectory() as t:
            with self.assertRaises(ValueError):
                o._publish(Path(t), "cpython", [("python.exe", b"payload")])
            self.assertEqual([], list(Path(t).iterdir()))

    def test_ambiguous_archive(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as z:
            z.writestr("first/llama.dll", b"first")
            z.writestr("second/llama.dll", b"second")
        with self.assertRaisesRegex(ValueError, "Unexpected upstream ZIP entry"):
            list(o._zip_members(stream, o.LLAMA))

    def test_local_crt_shadowing(self):
        with tempfile.TemporaryDirectory() as t, patch.object(o, "_system_vc") as vc:
            root = Path(t) / "root"
            conflict = root / o._members(o.VC)[0]
            conflict.parent.mkdir(parents=True)
            conflict.write_text("different", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "conflicts"):
                o.prepare(root, Path(t) / "downloads")
            vc.assert_not_called()

    def test_paths_and_locks(self):
        o._check_lock()
        all_paths = [path for group in o.TARGETS for path in o._members(group)]
        self.assertEqual(6354, len(all_paths))
        self.assertEqual(len(all_paths), len(set(path.casefold() for path in all_paths)))

    @unittest.skipUnless(os.environ.get("VIDEOENGING_ORIGIN_ARCHIVE"), "Optional qualified runtime")
    def test_enrolled_archive(self):
        with zipfile.ZipFile(os.environ["VIDEOENGING_ORIGIN_ARCHIVE"]) as bundle:
            for name, info in o.TARGETS.items():
                rows = ((n, bundle.read(n)) for n in o._members(name))
                self.assertEqual(info["lock"], o._digest(rows, name))


if __name__ == "__main__":
    unittest.main()

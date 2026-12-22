using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using Map = System.Collections.Generic.Dictionary<string, object>;

namespace Videoenging.Launcher
{
    // Offline tests. Supply the published Windows archive and a scratch parent.
    internal static class UpdatesTests
    {
        const string Version = "1.6.6-rc.23";
        const string Revision = "direct.11";
        const string Commit = "ca9cf90c995d1e3790f778dafead07c9ef9fbc1f";
        const string Digest = "ad791ecf177be33ffcae6df634a2bca89f76df825d9f5edf676746c74c6813bb";
        const string Manifest = "2122eaf5bf899a95138ca1a3ad11dcf570a5022afadb41b62572346cfde12dfa";
        const string Repo = "https://github.com/axajn01-glitch/videoenging-community";
        static readonly CancellationToken None = CancellationToken.None;
        static int checks;

        static void Check(bool passed, string label)
        {
            if (!passed) throw new InvalidOperationException(label);
            checks++;
        }

        static void Reject<T>(Action action, string label) where T : Exception
        {
            try { action(); }
            catch (T) { checks++; return; }
            throw new InvalidOperationException("accepted " + label);
        }

        static string Sha(byte[] bytes)
        {
            using (var h = SHA256.Create())
                return BitConverter.ToString(h.ComputeHash(bytes)).Replace("-", "").ToLowerInvariant();
        }

        static Map Item(string name, string tag, string digest, int size)
        {
            return new Map {
                {"name", name}, {"browser_download_url", Updates.ReleaseUrl(tag) + name},
                {"state", "uploaded"}, {"digest", "sha256:" + digest}, {"size", size}
            };
        }

        static Map Release(string version, string revision, bool draft, bool preview)
        {
            string tag = "v" + version + "-" + revision;
            var win = Item(Updates.WindowsName(version, revision), tag, Digest, 4661216);
            return new Map {
                {"tag_name", tag}, {"draft", draft}, {"prerelease", preview},
                {"html_url", Repo + "/releases/tag/" + tag}, {"assets", new object[] {win}}
            };
        }

        static byte[] Serialize(object obj)
        {
            return Encoding.UTF8.GetBytes(new JavaScriptSerializer().Serialize(obj));
        }

        static void Listings(byte[] index)
        {
            Check(Updates.Compare(Version, "direct.11", Version, "direct.9") > 0, "numeric revision");
            Check(Updates.Compare(Version, Revision, "1.6.6-rc.8", "direct.70") > 0, "numeric RC");
            Check(Updates.Compare("1.6.10-rc.1", "direct.1", Version, Revision) > 0, "numeric patch");
            Check(Updates.Compare("1.7.0-rc.1", "direct.1", Version, Revision) > 0, "new minor");
            Check(Updates.Compare("1.7.0-rc.1", "direct.1", "2.0.0-rc.1", Revision) < 0, "new major");
            Check(Updates.Compare(Version, Revision, Version, Revision) == 0, "same release");
            Reject<InvalidDataException>(() => Updates.Compare(Version, "direct.01", Version, Revision), "leading zero");
            Reject<InvalidDataException>(() => Updates.Compare(Version, "direct.11\n", Version, Revision), "suffix");
            var stable = Release("1.7.0-rc.1", "direct.1", false, false);
            var draft = Release(Version, "direct.99", true, true);
            var current = Release(Version, Revision, false, true);
            var previous = Release(Version, "direct.7", false, true);
            previous["tag_name"] = "v1.6.6-rc.23";
            var newer = Release(Version, "direct.12", false, true);
            byte[] listing = Serialize(new[] { current, draft, stable, previous });
            Check(Updates.SelectRelease(listing, Version, Revision) == null, "must not downgrade");
            Check(Updates.SelectRelease(Serialize(new[] { previous }), Version, "direct.6") == null, "legacy tag");
            Check((string)Updates.SelectRelease(listing, Version, "direct.7")["tag_name"] ==
                  (string)current["tag_name"], "upgrade from direct.7");
            Check((string)Updates.SelectRelease(Serialize(new[] { newer, current }), Version, "direct.7")["tag_name"] ==
                  (string)newer["tag_name"], "independent of API order");
            newer["html_url"] = "https://github.com/untrusted";
            Reject<InvalidDataException>(() => Updates.SelectRelease(Serialize(new[] { newer }), Version, Revision), "foreign tag");
            string tag = (string)current["tag_name"];
            var assets = new List<Map>();
            foreach (var row in Encoding.UTF8.GetString(index).Split(new[] { '\n' }, StringSplitOptions.RemoveEmptyEntries))
            {
                var cols = row.Split(new[] { "  " }, StringSplitOptions.None);
                assets.Add(Item(cols[1], tag, cols[0], cols[0] == Digest ? 4661216 : 100));
            }
            var sums = Item("SHA256-DIRECT.txt", tag, Sha(index), index.Length);
            assets.Add(sums);
            current["assets"] = assets.ToArray();
            var info = Updates.Resolve(current, Commit, url => index);
            Check(info.Sha256 == Digest && info.Bytes == 4661216 && info.Commit == Commit, "asset identity");
            Reject<InvalidDataException>(() => Updates.Resolve(current, Commit, url => new byte[index.Length]), "altered checksum file");
            Reject<InvalidDataException>(() => Updates.Resolve(current, "main", url => index), "unresolved tag");
            var changed = (byte[])index.Clone();
            changed[0] = (byte)'a';
            sums["digest"] = "sha256:" + Sha(changed);
            Reject<InvalidDataException>(() => Updates.Resolve(current, Commit, url => changed), "index and release digests differ");
            sums["digest"] = "sha256:" + Sha(index);
            current["assets"] = assets.Concat(new[] { sums }).ToArray();
            Reject<InvalidDataException>(() => Updates.Resolve(current, Commit, url => index), "duplicate asset");
            current["assets"] = assets.Skip(1).ToArray();
            Reject<InvalidDataException>(() => Updates.Resolve(current, Commit, url => index), "missing guide");
            current["assets"] = assets.ToArray();
            sums["browser_download_url"] = "https://example.invalid/SHA256-DIRECT.txt";
            Reject<InvalidDataException>(() => Updates.Resolve(current, Commit, url => index), "wrong asset host");
            foreach (var url in new[] { "http://release-assets.githubusercontent.com/", "https://github.com.evil.invalid/",
                "https://guest@github.com/", "https://release-assets.githubusercontent.com:444/",
                "https://github.com/other/releases/download/", "https://api.github.com/repos/other" })
                Check(!Updates.Allowed(new Uri(url), false) && !Updates.Allowed(new Uri(url), true), "restricted source");
            Check(Updates.Allowed(new Uri(info.Url), false), "asset url");
            Check(Updates.Allowed(new Uri("https://release-assets.githubusercontent.com/binary"), false), "asset redirect");
            Reject<OperationCanceledException>(() => Updates.Check(Version, Revision, new CancellationToken(true)), "canceled update check");
        }

        static void Resume()
        {
            var part = new MemoryStream();
            byte[] prefix = { 1, 2, 3 }, tail = { 4, 5, 6 };
            part.Write(prefix, 0, prefix.Length);
            Reject<InvalidDataException>(() => Updates.Receive(part, new MemoryStream(tail), 206, "bytes 2-4/6", 3, 3, 6, null, None), "bad range");
            Reject<InvalidDataException>(() => Updates.Receive(part, new MemoryStream(tail), 206, "bytes 3-5/7", 3, 3, 6, null, None), "bad total");
            Reject<InvalidDataException>(() => Updates.Receive(part, new MemoryStream(tail), 206, "bytes 3-5/6", 4, 3, 6, null, None), "bad length");
            Check(part.ToArray().SequenceEqual(prefix), "invalid response wrote prefix");
            Reject<EndOfStreamException>(() => Updates.Receive(part, new MemoryStream(new byte[] {4}), 206, "bytes 3-5/6", 3, 3, 6, null, None), "early EOF");
            Check(part.Length == 4 && part.ToArray()[3] == 4, "saved interrupted bytes");
            long done = 0;
            Updates.Receive(part, new MemoryStream(new byte[] {5,6}), 206, "bytes 4-5/6", 2, 4, 6, (n, t) => done = n, None);
            Check(done == 6 && part.ToArray().SequenceEqual(prefix.Concat(tail)), "resume from saved range");
            Reject<OperationCanceledException>(() => Updates.Receive(part, new MemoryStream(tail), 200, "", 3, 6, 3, null, new CancellationToken(true)), "canceled");
            Check(part.Length == 6, "cancel preserves prefix");
            Updates.Receive(part, new MemoryStream(tail), 200, "", 3, 6, 3, null, None);
            Check(part.ToArray().SequenceEqual(tail), "full response cannot append");
            Reject<InvalidDataException>(() => Updates.Receive(part, new MemoryStream(tail), 200, "", -1, 0, 2, null, None), "oversized body");
        }

        static void Media(string archive, string scratch)
        {
            byte[] bytes = File.ReadAllBytes(archive);
            var info = Updates.Verify(bytes, Digest, Commit);
            Check(info.Tag == "v1.6.6-rc.23-direct.11" && info.ManifestSha256 == Manifest, "pinned installation media");
            Reject<InvalidDataException>(() => Updates.Verify(bytes, Digest, new string('a',40)), "wrong commit");
            Reject<InvalidDataException>(() => Updates.Verify(bytes, new string('a',64), Commit), "wrong zip SHA");
            foreach (string file in new[] { "/root", "a/./b", "a/.hidden", "x\\escape", "a//b", "NUL.txt", "file ",
                "file.py:zone", "../drive", "C:/outside", "x/aux", "x/con", "x/Lpt2.LOG" })
                Reject<InvalidDataException>(() => Updates.SafeName(file), "Windows path " + file);
            var changed = (byte[])bytes.Clone();
            changed[30] = (byte)'/';
            Reject<InvalidDataException>(() => Updates.Verify(changed, Sha(changed), Commit), "local header mismatch");
            changed = bytes.Concat(new byte[] { 0 }).ToArray();
            Reject<InvalidDataException>(() => Updates.Verify(changed, Sha(changed), Commit), "trailing data");
            string folder = Directory.CreateDirectory(Path.Combine(scratch, "ve-update-" + Guid.NewGuid().ToString("N"))).FullName;
            string part = Path.Combine(folder, Digest + ".part");
            try
            {
                File.WriteAllBytes(part, bytes);
                DateTime stamp = File.GetLastWriteTimeUtc(part);
                // A complete .part must verify locally. No network interface is required.
                var cached = Updates.Download(info, folder, null, None);
                Check(cached.SequenceEqual(bytes) && stamp == File.GetLastWriteTimeUtc(part), "full offline checkpoint");
                var wrong = new UpdateInfo(Version, "direct.12", Digest, Commit, bytes.Length, info.NoticesSha256);
                Reject<InvalidDataException>(() => Updates.Download(wrong, folder, null, None), "tag mismatch");
                wrong = new UpdateInfo(Version, Revision, Digest, Commit, bytes.Length, new string('f', 64));
                Reject<InvalidDataException>(() => Updates.Download(wrong, folder, null, None), "notice mismatch");
                Reject<OperationCanceledException>(() => Updates.Download(info, folder, null, new CancellationToken(true)), "canceled download");
                Check(File.ReadAllBytes(part).SequenceEqual(bytes), "preserved checkpoint");
            }
            finally
            {
                File.Delete(part);
                Directory.Delete(folder);
            }
        }

        static int Main(string[] args)
        {
            try
            {
                if (args.Length != 2) throw new ArgumentException("Usage: UpdatesTests.exe <direct.11 Windows ZIP> <scratch folder>");
                Listings(File.ReadAllBytes(Path.Combine(Path.GetDirectoryName(args[0]), "SHA256-DIRECT.txt")));
                Resume();
                Media(args[0], args[1]);
                Console.WriteLine("Update checks passed: " + checks);
                return 0;
            }
            catch (Exception ex) { Console.Error.WriteLine(ex); return 1; }
        }
    }
}

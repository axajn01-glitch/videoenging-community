// Preview-only client. GitHub publishes the digest of each release asset. Never
// execute a redirected response, a local checksum file or a directory as an update.
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Net;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using Microsoft.Win32.SafeHandles;
using Map = System.Collections.Generic.Dictionary<string, object>;

namespace Videoenging.Launcher
{
    public sealed class UpdateInfo
    {
        public readonly string Version, Revision, Tag, Sha256, Commit, Url, NoticesSha256;
        public readonly long Bytes;
        public string ManifestSha256 { get; internal set; }

        internal UpdateInfo(string version, string revision, string sha, string commit, long bytes, string notices)
        {
            Version = version;
            Revision = revision;
            Tag = "v" + version + "-" + revision;
            Sha256 = sha;
            Commit = commit;
            Bytes = bytes;
            NoticesSha256 = notices;
            Url = Updates.ReleaseUrl(Tag) + Updates.WindowsName(version, revision);
        }
    }

    public static class Updates
    {
        const string Repo = "axajn01-glitch/videoenging-community";
        const string Api = "https://api.github.com/repos/" + Repo;
        const string Web = "https://github.com/" + Repo;
        const string Prefix = "VIDEOENGINE-Windows-x64/";
        const int MaxZip = 32 * 1024 * 1024;
        static readonly UTF8Encoding Utf8 = new UTF8Encoding(false, true);
        static readonly Regex Tag = new Regex(@"\Av(?<ver>([1-9][0-9]{0,7})\.(0|[1-9][0-9]{0,7})\.(0|[1-9][0-9]{0,7})-rc\.([1-9][0-9]{0,7}))-(?<rev>direct\.([1-9][0-9]{0,7}))\z");

        internal static string ReleaseUrl(string tag) { return Web + "/releases/download/" + tag + "/"; }
        internal static string WindowsName(string version, string revision)
        {
            return "videoenging-" + version + "-" + revision + "-windows-x64.zip";
        }

        static void Require(bool ok, string message)
        {
            if (!ok) throw new InvalidDataException(message);
        }

        static Match ParseVersion(string version, string revision)
        {
            Match m = Tag.Match("v" + version + "-" + revision);
            Require(m.Success && m.Groups["ver"].Value == version && m.Groups["rev"].Value == revision,
                    "无法识别测试版版本号。");
            return m;
        }

        public static int Compare(string aVersion, string aRevision, string bVersion, string bRevision)
        {
            Match a = ParseVersion(aVersion, aRevision), b = ParseVersion(bVersion, bRevision);
            // The five unnamed captures are major, minor, patch, RC and direct revision.
            for (int i = 1; i <= 5; i++)
            {
                int result = Int32.Parse(a.Groups[i].Value, CultureInfo.InvariantCulture)
                    .CompareTo(Int32.Parse(b.Groups[i].Value, CultureInfo.InvariantCulture));
                if (result != 0) return result;
            }
            return 0;
        }

        static object Json(byte[] bytes)
        {
            return new JavaScriptSerializer { MaxJsonLength = 8 * 1024 * 1024, RecursionLimit = 48 }
                .DeserializeObject(Utf8.GetString(bytes));
        }

        static string Sha(byte[] bytes)
        {
            using (var hasher = SHA256.Create())
                return BitConverter.ToString(hasher.ComputeHash(bytes)).Replace("-", "").ToLowerInvariant();
        }

        static long Number(object value)
        {
            Require(value is int || value is long, "长度记录无效。");
            return Convert.ToInt64(value);
        }

        static bool Digest(string hash) { return hash != null && Regex.IsMatch(hash, @"\A[a-f0-9]{64}\z"); }

        internal static Map SelectRelease(byte[] data, string version, string revision)
        {
            ParseVersion(version, revision);
            Map found = null;
            foreach (Map release in (object[])Json(data))
            {
                if (!Object.Equals(release["draft"], false) || !Object.Equals(release["prerelease"], true)) continue;
                string tag = (string)release["tag_name"];
                Match m = Tag.Match(tag);
                // In particular v1.6.6-rc.23 (direct.7) cannot supersede the qualified direct.11.
                if (!m.Success) continue;
                string v = m.Groups["ver"].Value, r = m.Groups["rev"].Value;
                if (Compare(v, r, version, revision) <= 0) continue;
                Require((string)release["html_url"] == Web + "/releases/tag/" + tag, "更新地址不属于指定项目。");
                if (!((object[])release["assets"]).Cast<Map>().Any(a => (string)a["name"] == WindowsName(v, r)))
                    continue;
                version = v;
                revision = r;
                found = release;
            }
            return found;
        }

        static string TagCommit(string tag, CancellationToken token)
        {
            Map obj = (Map)((Map)Json(Fetch(Api + "/git/ref/tags/" + tag, 65536, token)))["object"];
            for (int i = 0; i < 3; i++)
            {
                string id = (string)obj["sha"];
                Require(Regex.IsMatch(id, @"\A[a-f0-9]{40}\z"), "更新标签缺少源码提交。");
                if ((string)obj["type"] == "commit") return id;
                Require((string)obj["type"] == "tag", "更新标签没有指向提交。");
                obj = (Map)((Map)Json(Fetch(Api + "/git/tags/" + id, 65536, token)))["object"];
            }
            throw new InvalidDataException("更新标签引用异常。");
        }

        internal static UpdateInfo Resolve(Map release, string commit, Func<string, byte[]> fetchIndex)
        {
            string tag = (string)release["tag_name"];
            Match m = Tag.Match(tag);
            Require(m.Success && Regex.IsMatch(commit, @"\A[a-f0-9]{40}\z"), "无法核实更新标签。");
            string version = m.Groups["ver"].Value, revision = m.Groups["rev"].Value;
            string name = WindowsName(version, revision);
            string source = name.Replace("windows-x64.zip", "source.zip");
            string notices = "videoenging-" + version + "-notices.zip";
            const string index = "SHA256-DIRECT.txt";
            var required = new[] { name, source, notices, "DIRECT-INSTALL.md", index };
            var hashes = new Dictionary<string, string>(StringComparer.Ordinal);
            var sizes = new Dictionary<string, long>(StringComparer.Ordinal);
            foreach (Map a in (object[])release["assets"])
            {
                string key = (string)a["name"];
                if (!required.Contains(key)) continue;
                string digest = a["digest"] as string;
                long bytes = Number(a["size"]);
                Require(!hashes.ContainsKey(key) && (string)a["state"] == "uploaded" &&
                    (string)a["browser_download_url"] == ReleaseUrl(tag) + key &&
                    bytes > 0 && bytes <= (key == index ? 4096 : MaxZip) &&
                    digest != null && digest.StartsWith("sha256:", StringComparison.Ordinal) &&
                    Digest(digest.Substring(7)), "更新附件不完整或来源不符。");
                hashes.Add(key, digest.Substring(7));
                sizes.Add(key, bytes);
            }
            Require(hashes.Count == required.Length, "缺少更新附件或校验表。");
            byte[] raw = fetchIndex(ReleaseUrl(tag) + index);
            Require(raw.Length == sizes[index] && Sha(raw) == hashes[index], "更新校验表的 SHA-256 不符。");
            var lines = new HashSet<string>(required.Take(4).Select(n => hashes[n] + "  " + n));
            using (var reader = new StringReader(Utf8.GetString(raw)))
            {
                string line;
                while ((line = reader.ReadLine()) != null)
                    Require(lines.Remove(line), "更新附件与校验表不一致。");
            }
            Require(lines.Count == 0, "更新校验表有缺项。");
            return new UpdateInfo(version, revision, hashes[name], commit, sizes[name], hashes[notices]);
        }

        // Run off the UI thread. Ordinary start-up needs one anonymous metadata
        // request; look up the tag and checksum table only for a newer version.
        public static UpdateInfo Check(string currentVersion, string currentRevision, CancellationToken token)
        {
            ParseVersion(currentVersion, currentRevision);
            using (var budget = CancellationTokenSource.CreateLinkedTokenSource(token))
            {
                budget.CancelAfter(12000);
                try
                {
                    var list = Fetch(Api + "/releases?per_page=100", 8 * 1024 * 1024, budget.Token);
                    Map release = SelectRelease(list, currentVersion, currentRevision);
                    if (release == null) return null;
                    string commit = TagCommit((string)release["tag_name"], budget.Token);
                    return Resolve(release, commit, url => Fetch(url, 4096, budget.Token));
                }
                catch (Exception)
                {
                    token.ThrowIfCancellationRequested();
                    if (budget.IsCancellationRequested) throw new TimeoutException("检查更新超时，保留当前版本。");
                    throw;
                }
            }
        }

        internal static bool Allowed(Uri uri, bool api)
        {
            if (uri.Scheme != Uri.UriSchemeHttps || uri.Port != 443 || uri.UserInfo != "" || uri.Fragment != "")
                return false;
            if (api) return uri.Host == "api.github.com" &&
                uri.AbsoluteUri.StartsWith(Api + "/", StringComparison.Ordinal);
            return (uri.Host == "github.com" && uri.AbsoluteUri.StartsWith(Web + "/releases/download/", StringComparison.Ordinal))
                || uri.Host == "release-assets.githubusercontent.com"
                || uri.Host == "objects.githubusercontent.com" || uri.Host == "github-releases.githubusercontent.com";
        }

        static HttpWebResponse Connect(HttpWebRequest request, CancellationToken token)
        {
            // WinHTTP proxy discovery and a stalled CONNECT exchange can outlive
            // HttpWebRequest.Timeout. Wait independently; late results never own a file.
            Task<WebResponse> response = request.GetResponseAsync();
            int completed = WaitHandle.WaitAny(new[] { ((IAsyncResult)response).AsyncWaitHandle, token.WaitHandle },
                                               request.Timeout);
            if (completed == 0) return (HttpWebResponse)response.GetAwaiter().GetResult();
            if (!token.IsCancellationRequested) ThreadPool.QueueUserWorkItem(_ => request.Abort());
            response.ContinueWith(t =>
            {
                if (t.Status == TaskStatus.RanToCompletion) t.Result.Dispose();
                else if (t.IsFaulted) t.Exception.Handle(failure => true);
            }, TaskScheduler.Default);
            token.ThrowIfCancellationRequested();
            throw new WebException("连接更新来源超时。", WebExceptionStatus.Timeout);
        }

        static void Request(string url, long offset, CancellationToken token, Action<HttpWebResponse> read)
        {
            if ((int)ServicePointManager.SecurityProtocol != 0)
                ServicePointManager.SecurityProtocol |= SecurityProtocolType.Tls12;
            bool api = url.StartsWith(Api + "/", StringComparison.Ordinal);
            Uri uri = new Uri(url);
            for (int hop = 0; hop < 5; hop++)
            {
                token.ThrowIfCancellationRequested();
                Require(Allowed(uri, api), "更新请求超出指定来源。");
                var req = (HttpWebRequest)WebRequest.Create(uri);
                req.UserAgent = "videoenging-preview-launcher/1";
                req.Accept = api ? "application/vnd.github+json" : "application/octet-stream";
                req.Headers[HttpRequestHeader.AcceptEncoding] = "identity";
                req.AllowAutoRedirect = false;
                req.Timeout = req.ReadWriteTimeout = 12000;
                if (offset > 0) req.AddRange(offset);
                using (token.Register(() => ThreadPool.QueueUserWorkItem(_ => req.Abort())))
                {
                    HttpWebResponse response;
                    try { response = Connect(req, token); }
                    catch (WebException e)
                    {
                        if (e.Response != null) e.Response.Close();
                        token.ThrowIfCancellationRequested();
                        throw;
                    }
                    using (response)
                    {
                        int status = (int)response.StatusCode;
                        if (status == 301 || status == 302 || status == 303 || status == 307 || status == 308)
                        {
                            uri = new Uri(uri, response.Headers["Location"]);
                            continue;
                        }
                        Require(String.IsNullOrEmpty(response.ContentEncoding) ||
                                String.Equals(response.ContentEncoding, "identity", StringComparison.OrdinalIgnoreCase),
                                "更新响应使用了非预期的编码。");
                        read(response);
                        return;
                    }
                }
            }
            throw new InvalidDataException("更新来源重定向次数过多。");
        }

        static byte[] Fetch(string url, int limit, CancellationToken token)
        {
            using (var output = new MemoryStream())
            {
                Request(url, 0, token, response =>
                {
                    Require((int)response.StatusCode == 200 && response.ContentLength <= limit, "更新信息大小或状态异常。");
                    using (var stream = response.GetResponseStream())
                    {
                        byte[] buffer = new byte[32768];
                        int count;
                        while ((count = stream.Read(buffer, 0, buffer.Length)) > 0)
                        {
                            token.ThrowIfCancellationRequested();
                            Require(output.Length + count <= limit, "更新信息超出大小限制。");
                            output.Write(buffer, 0, count);
                        }
                    }
                    Require(response.ContentLength < 0 || response.ContentLength == output.Length, "未完整接收更新信息。");
                });
                return output.ToArray();
            }
        }

        // A .part path never selects a destination; it is keyed only by the
        // authenticated asset digest. Guard against links before any write.
        [StructLayout(LayoutKind.Explicit, Size = 52)]
        struct FileInfoNative
        {
            [FieldOffset(0)] internal uint Attributes;
            [FieldOffset(40)] internal uint LinkCount;
        }
        [DllImport("kernel32.dll")]
        static extern bool GetFileInformationByHandle(SafeFileHandle file, out FileInfoNative info);

        static FileStream OpenPart(string file)
        {
            for (DirectoryInfo dir = new FileInfo(file).Directory; dir != null; dir = dir.Parent)
                Require(dir.Exists && (dir.Attributes & FileAttributes.ReparsePoint) == 0, "更新缓存路径无效。");
            bool exists = File.Exists(file);
            if (exists)
                Require((File.GetAttributes(file) & FileAttributes.ReparsePoint) == 0, "更新缓存文件被重定向。");
            FileStream stream = new FileStream(file, exists ? FileMode.Open : FileMode.CreateNew, FileAccess.ReadWrite, FileShare.None);
            FileInfoNative info;
            if (GetFileInformationByHandle(stream.SafeFileHandle, out info) &&
                (info.Attributes & 0x400) == 0 && info.LinkCount == 1) return stream;
            stream.Dispose();
            throw new InvalidDataException("无法确认更新断点为独立文件。");
        }

        internal static void Receive(Stream part, Stream data, int status, string range, long contentLength,
                                     long start, long total, Action<long, long> progress, CancellationToken token)
        {
            bool resume = status == 206;
            if (resume)
            {
                string expected = String.Format(CultureInfo.InvariantCulture, "bytes {0}-{1}/{2}", start, total - 1, total);
                Require(start > 0 && start == part.Length && expected == range, "服务器返回了错误的续传范围，原断点已保留。");
            }
            else
            {
                Require(status == 200 && String.IsNullOrEmpty(range), "更新响应无效。");
                start = 0;
            }
            Require(contentLength < 0 || contentLength == total - start, "更新响应字节数不符。");
            part.Position = start;
            byte[] block = new byte[65536];
            int count;
            while (true)
            {
                token.ThrowIfCancellationRequested();
                count = data.Read(block, 0, block.Length);
                if (count == 0) break;
                Require(part.Position + count <= total, "更新文件超出记录的大小。");
                // A complete 200 replacement must never be appended to a prefix.
                if (!resume && part.Position == 0) part.SetLength(0);
                part.Write(block, 0, count);
                if (progress != null) progress(part.Position, total);
            }
            if (part.Position != total) throw new EndOfStreamException("更新下载中断，已保存断点。");
        }

        public static byte[] Download(UpdateInfo next, string cacheDir, Action<long, long> progress, CancellationToken token)
        {
            if (next == null) throw new ArgumentNullException("next");
            Require(Digest(next.Sha256) && next.Bytes > 0 && next.Bytes <= MaxZip, "更新文件清单无效。");
            string file = Path.Combine(Path.GetFullPath(cacheDir), next.Sha256 + ".part");
            bool restart = false;
            int bad = 0;
            for (int attempt = 0; ; attempt++)
            {
                token.ThrowIfCancellationRequested();
                try
                {
                    using (var part = OpenPart(file))
                    {
                        if (part.Length < next.Bytes)
                        {
                            long offset = restart ? 0 : part.Length;
                            restart = false;
                            Request(next.Url, offset, token, response =>
                            {
                                using (var data = response.GetResponseStream())
                                    Receive(part, data, (int)response.StatusCode, response.Headers["Content-Range"],
                                            response.ContentLength, offset, next.Bytes, progress, token);
                            });
                            part.Flush(true);
                        }
                        token.ThrowIfCancellationRequested();
                        if (part.Length == next.Bytes)
                        {
                            part.Position = 0;
                            byte[] zip = new BinaryReader(part).ReadBytes((int)next.Bytes);
                            if (Sha(zip) == next.Sha256)
                            {
                                var identity = Verify(zip, next.Sha256, next.Commit);
                                Require(identity.Tag == next.Tag && identity.NoticesSha256 == next.NoticesSha256,
                                        "安装清单与更新标签或许可附件不符。");
                                next.ManifestSha256 = identity.ManifestSha256;
                                return zip;
                            }
                        }
                    }
                    File.Move(file, file + ".damaged-" + Guid.NewGuid().ToString("N"));
                    if (++bad == 2) throw new InvalidDataException("两次更新文件校验失败，已保留当前版本。");
                }
                catch (WebException e)
                {
                    token.ThrowIfCancellationRequested();
                    var response = e.Response as HttpWebResponse;
                    int status = response == null ? 0 : (int)response.StatusCode;
                    restart = status == 416 && !restart;
                    if (attempt >= 3 || e.Status == WebExceptionStatus.TrustFailure ||
                        e.Status == WebExceptionStatus.SecureChannelFailure ||
                        (status > 0 && !restart && status != 408 && status != 429 && status < 500)) throw;
                }
                catch (IOException e)
                {
                    token.ThrowIfCancellationRequested();
                    if (attempt >= 3 || (!(e is EndOfStreamException) && !(e.InnerException is WebException)
                                         && !(e.InnerException is System.Net.Sockets.SocketException))) throw;
                }
                if (token.WaitHandle.WaitOne(1000 << attempt)) token.ThrowIfCancellationRequested();
            }
        }

        internal static void SafeName(string name)
        {
            Require(name.Length <= 180 && !name.Contains("\\") && !name.Contains(":") &&
                    name.IndexOfAny(new[] { '"', '*', '?', '<', '>', '|' }) < 0 &&
                    !name.Any(Char.IsControl), "安装包路径无效。");
            foreach (string node in name.Split('/'))
                Require(node.Length > 0 && node.Trim(' ', '.') == node &&
                        !Regex.IsMatch(node, @"\A(?:CON|AUX|PRN|NUL|COM[1-9¹²³]|LPT[1-9¹²³]) *(?:\.|\z)",
                                       RegexOptions.IgnoreCase | RegexOptions.CultureInvariant),
                        "不允许的安装包文件名。");
        }

        // build_direct.py emits single-volume regular files without comments,
        // descriptors, extra records or directory entries. Never extract here.
        static Dictionary<string, byte[]> ReadZip(byte[] data, string prefix)
        {
            Require(data.Length >= 22 && data.Length <= MaxZip && BitConverter.ToUInt32(data, data.Length - 22) == 0x06054b50 &&
                    BitConverter.ToUInt16(data, data.Length - 2) == 0, "安装包大小或格式异常。");
            var result = new Dictionary<string, byte[]>(StringComparer.Ordinal);
            var names = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            using (var archive = new ZipArchive(new MemoryStream(data, false), ZipArchiveMode.Read, false, Utf8))
            {
                Require(archive.Entries.Count > 0 && archive.Entries.Count <= 1024, "安装包成员数量异常。");
                long budget = MaxZip;
                int offset = 0, directoryBytes = 0;
                foreach (var member in archive.Entries)
                {
                    string full = member.FullName;
                    Require(full.StartsWith(prefix, StringComparison.Ordinal) && names.Add(full), "安装目录错误或路径冲突。");
                    string path = full.Substring(prefix.Length);
                    SafeName(path);
                    int size = Utf8.GetByteCount(full);
                    Require(member.Length >= 0 && member.Length <= budget && member.CompressedLength <= MaxZip &&
                            (uint)member.ExternalAttributes == 0x81A40000u &&
                            offset + 30 + size <= data.Length && BitConverter.ToUInt32(data, offset) == 0x04034b50 &&
                            (BitConverter.ToUInt16(data, offset + 6) & ~0x800) == 0 &&
                            (BitConverter.ToUInt16(data, offset + 8) == 0 || BitConverter.ToUInt16(data, offset + 8) == 8) &&
                            BitConverter.ToUInt32(data, offset + 18) == member.CompressedLength &&
                            BitConverter.ToUInt32(data, offset + 22) == member.Length &&
                            BitConverter.ToUInt16(data, offset + 26) == size && BitConverter.ToUInt16(data, offset + 28) == 0 &&
                            Utf8.GetString(data, offset + 30, size) == full, "安装包成员大小、属性或头记录无效。");
                    offset += 30 + size + (int)member.CompressedLength;
                    directoryBytes += 46 + size;
                    budget -= member.Length;
                    using (var input = member.Open())
                    {
                        byte[] bytes = new BinaryReader(input).ReadBytes((int)member.Length);
                        Require(bytes.Length == member.Length && input.ReadByte() == -1, "安装包成员解压失败。");
                        result.Add(path, bytes);
                    }
                }
                Require(offset + directoryBytes + 22 == data.Length &&
                        BitConverter.ToUInt32(data, data.Length - 6) == offset, "安装包布局与发行格式不符。");
            }
            return result;
        }

        static bool Pinned(string name)
        {
            return name.StartsWith("third_party/", StringComparison.Ordinal) ||
                name.StartsWith("benchmark/", StringComparison.Ordinal) ||
                (name.StartsWith("installer/licenses/", StringComparison.Ordinal) &&
                 !name.StartsWith("installer/licenses/DELIVERY/", StringComparison.Ordinal)) ||
                name == "LICENSE" || name == "installer/SetupLauncher.cs" ||
                name == "installer/direct/origins.json" || name == "installer/direct/wheels.lock.json" ||
                name == "installer/build_runtime.lock.json" || name == "installer/ffmpeg-upstream.json" ||
                name == "installer/download_ranges.json" || name == "installer/runtime-inventory.json" ||
                name == "installer/models.json";
        }

        static long Package(Map item, string role, string format, string name, Dictionary<string, byte[]> files)
        {
            byte[] bytes = files[name];
            Require(item.Count == 6 && (string)item["role"] == role && (string)item["file"] == name &&
                    (string)item["format"] == format && Number(item["bytes"]) == bytes.Length &&
                    (string)item["sha256"] == Sha(bytes), "应用或运行组件清单校验失败。");
            return Number(item["expanded_bytes"]);
        }

        // expectedSha256 and expectedCommit must come from the embedded build
        // constants or verified GitHub metadata, never from the ZIP itself.
        public static UpdateInfo Verify(byte[] zip, string expectedSha256, string expectedCommit)
        {
            Require(zip != null && zip.Length <= MaxZip && Digest(expectedSha256) && Sha(zip) == expectedSha256 &&
                Regex.IsMatch(expectedCommit ?? "", @"\A[a-f0-9]{40}\z"), "安装包 SHA-256 或提交记录无效。");
            var outer = ReadZip(zip, Prefix);
            string names = "[\"" + String.Join("\", \"", outer.Keys.OrderBy(x => x, StringComparer.Ordinal)) + "\"]";
            Require(Sha(Utf8.GetBytes(names)) == "6fc0674eefdd6289ac1ece41f948f0e7873c6103001d019e2ce01f3ea886834f" &&
                Sha(outer["Setup.exe"]) == "3f566baedd6251fe9289a2e356c97dd2da53e3937beff9b31b4aeeda10400aa0",
                "安装包结构已改变，请从项目发布页获取兼容启动器。");
            var manifest = (Map)Json(outer["manifest.json"]);
            string version = (string)manifest["version"], revision = (string)manifest["delivery_revision"];
            string notices = (string)manifest["notices_sha256"];
            ParseVersion(version, revision);
            Require(manifest.Count == 7 && Number(manifest["schema"]) == 1 && (string)manifest["channel"] == "preview" &&
                (string)manifest["source_commit"] == expectedCommit && Digest(notices), "安装包通道、版本或源码提交不符。");
            var packages = (object[])manifest["packages"];
            Require(packages.Length == 2 && Package((Map)packages[1], "runtime", "direct-v1", "runtime-plan.json", outer)
                == 9207261103L, "运行组件不兼容。");
            long appSize = Package((Map)packages[0], "app", "zip", "app.zip", outer);
            var app = ReadZip(outer["app.zip"], "");
            Require(appSize == app.Values.Sum(b => (long)b.Length), "应用文件总量不符。");
            foreach (string path in outer.Keys.Except(new[] { "Setup.exe", "manifest.json", "app.zip", "runtime-plan.json" }))
                Require(app.ContainsKey(path) && outer[path].SequenceEqual(app[path]), "应用与安装器内容不一致。");

            // Contract of direct.11: unchanged models, workflows, dependencies
            // and license originals. Recompute only after an explicit review.
            string pins = String.Concat(app.Keys.Where(Pinned).OrderBy(x => x, StringComparer.Ordinal)
                .Select(n => Sha(app[n]) + "  " + n + "\n"));
            Require(Sha(Utf8.GetBytes(pins)) == "8b388b36e44d037684ca7466403e73e4fa407416b3bb2e5b6c7f5ec0eac7fe7a",
                    "此版本更改了模型、许可或组件清单，请使用相应版本的启动器。");
            var plan = (Map)Json(outer["runtime-plan.json"]);
            var files = (Map)plan["files"];
            string[] helpers = outer.Keys.Where(n => n.StartsWith("installer/direct/", StringComparison.Ordinal) ||
                                                        n == "installer/licenses/DIRECT.txt").ToArray();
            Require((string)plan["format"] == "direct-v1" && files.Count == helpers.Length &&
                    helpers.All(n => files.ContainsKey(n) && Sha(outer[n]) == (string)files[n]),
                    "运行组件计划与安装器不符。");
            string licenses = "installer/licenses/DELIVERY/";
            string records = Sha(outer[licenses + "COMPONENTS.csv"]) + "  COMPONENTS.csv\n" +
                             Sha(outer[licenses + "README.md"]) + "  README.md\n" +
                             notices + "  videoenging-" + version + "-notices.zip\n";
            Require(records == Utf8.GetString(outer[licenses + "SHA256.txt"]), "许可索引不符。");
            return new UpdateInfo(version, revision, expectedSha256, expectedCommit, zip.Length, notices)
                { ManifestSha256 = Sha(outer["manifest.json"]) };
        }
    }
}

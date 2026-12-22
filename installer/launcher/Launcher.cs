// Windows x64, .NET Framework. Ship one EXE; do not require a global Python or a .NET SDK.
using System;
using System.IO;
using System.IO.Compression;
using System.Text;
using System.Collections.Generic;
using System.Diagnostics;
using System.Reflection;
using System.Threading;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Windows.Forms;

namespace Videoenging.Launcher {
    internal sealed class Bundle {
        internal byte[] Bytes;
        internal UpdateInfo Info;
        internal Bundle(byte[] raw, string sha, string commit) {
            Info = Updates.Verify(raw, sha, commit);
            Bytes = raw;
        }
    }

    internal static class Store {
        internal const string BaseSha = "ad791ecf177be33ffcae6df634a2bca89f76df825d9f5edf676746c74c6813bb";
        internal const string BaseCommit = "ca9cf90c995d1e3790f778dafead07c9ef9fbc1f";
        internal const string BaseManifest = "2122eaf5bf899a95138ca1a3ad11dcf570a5022afadb41b62572346cfde12dfa";
        internal static readonly Assembly Self = typeof(Store).Assembly;
        internal static readonly string Root = Path.Combine(
            Environment.GetEnvironmentVariable("LOCALAPPDATA") ?? Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "videoenging-launcher", "preview");
        static readonly byte[] Purpose = Encoding.ASCII.GetBytes("videoenging-community/preview/direct-v1");
        internal static string Hash(byte[] bytes) {
            using (var sha = SHA256.Create()) return BitConverter.ToString(sha.ComputeHash(bytes)).Replace("-", "").ToLowerInvariant();
        }
        static byte[] Resource(string name) {
            using (Stream s = Self.GetManifestResourceStream(name)) {
                if (s == null) throw new InvalidDataException("启动器缺少内置资源。");
                using (var mem = new MemoryStream()) { s.CopyTo(mem); return mem.ToArray(); }
            }
        }
        internal static Bundle Embedded() {
            var b = new Bundle(Resource("Release.zip"), BaseSha, BaseCommit);
            if (b.Info.ManifestSha256 != BaseManifest) throw new InvalidDataException("内置安装清单与版本不一致。");
            return b;
        }
        internal static void Plain(string file) {
            var p = Path.GetFullPath(file);
            while (!String.IsNullOrEmpty(p)) {
                try {
                    if ((File.GetAttributes(p) & FileAttributes.ReparsePoint) != 0)
                        throw new IOException("启动器目录包含重定向，请选择本地普通目录。");
                } catch (FileNotFoundException) {} catch (DirectoryNotFoundException) {}
                p = Path.GetDirectoryName(p);
            }
        }
        internal static string DirectoryFor(string path) {
            Plain(path); Directory.CreateDirectory(path); Plain(path); return path;
        }
        internal static void Write(string file, byte[] data) {
            Plain(file);
            var tmp = file + "." + Guid.NewGuid().ToString("N") + ".part";
            using (var stream = new FileStream(tmp, FileMode.CreateNew, FileAccess.Write, FileShare.None)) {
                stream.Write(data, 0, data.Length); stream.Flush(true);
            }
            if (File.Exists(file)) File.Replace(tmp, file, null, true);
            else File.Move(tmp, file);
        }

        // Never infer a trusted download from a filename or editable JSON.
        // Protect the identity received from GitHub for offline restart with the same user.
        internal static string Catalog { get { return Path.Combine(Root,"selected.dat"); } }
        internal static string DownloadRoot { get { return DirectoryFor(Path.Combine(Root,"packages")); } }
        static int Order(UpdateInfo a, UpdateInfo b) {
            return Updates.Compare(a.Version,a.Revision,b.Version,b.Revision);
        }
        internal static void SaveBundle(Bundle bundle) {
            string target = Path.Combine(DownloadRoot, bundle.Info.Sha256 + ".zip");
            if (!File.Exists(target) || !Same(target,bundle.Bytes)) Write(target,bundle.Bytes);
        }
        internal static void Select(Bundle candidate) {
            if (Order(candidate.Info,Current().Info) <= 0) throw new InvalidDataException("不允许切换到旧的安装包。");
            SaveBundle(candidate);
            Stage(candidate); // Verify the new folder before changing the offline selection.
            string record = candidate.Info.Sha256 + "\n" + candidate.Info.Commit;
            var sealedIdentity=ProtectedData.Protect(Encoding.ASCII.GetBytes(record), Purpose, DataProtectionScope.CurrentUser);
            Write(Path.Combine(DownloadRoot,candidate.Info.ManifestSha256+".dat"),sealedIdentity);
            Write(Catalog,sealedIdentity);
        }
        internal static Bundle Current() {
            var baseBundle = Embedded();
            if (!File.Exists(Catalog)) return baseBundle;
            try {
                var saved=LoadSelection(Catalog);
                return Order(saved.Info,baseBundle.Info)>0 ? saved : baseBundle;
            } catch(Exception ex) {
                // Never execute an untrusted or partial cache. Keep the original
                // and allow a fresh check using the exact embedded distribution.
                Trace.TraceWarning("Cached installation unavailable: "+ex.Message);
                return baseBundle;
            }
        }
        internal static Bundle LoadSelection(string catalog) {
            Plain(catalog);
            if (new FileInfo(catalog).Length > 4096) throw new InvalidDataException("本地版本记录异常。");
            var fields = Encoding.ASCII.GetString(ProtectedData.Unprotect(
                File.ReadAllBytes(catalog), Purpose, DataProtectionScope.CurrentUser)).Split('\n');
            if (fields.Length!=2 || !System.Text.RegularExpressions.Regex.IsMatch(fields[0],"^[a-f0-9]{64}$"))
                throw new InvalidDataException("本地版本记录不完整。");
            var zip = Path.Combine(DownloadRoot, fields[0]+".zip");
            Plain(zip);
            if (!File.Exists(zip) || new FileInfo(zip).Length > 32*1024*1024) throw new InvalidDataException("新版安装包缓存异常。");
            return new Bundle(File.ReadAllBytes(zip),fields[0],fields[1]);
        }
        static bool Same(string path, byte[] content) {
            var f = new FileInfo(path);
            if (!f.Exists || f.Length!=content.Length || (f.Attributes & FileAttributes.ReparsePoint)!=0) return false;
            return Hash(File.ReadAllBytes(path))==Hash(content);
        }
        static bool Matches(string dir,string prefix,Dictionary<string,byte[]> map,ref int seen) {
            foreach (var path in Directory.EnumerateFileSystemEntries(dir)) {
                var attr=File.GetAttributes(path);
                if ((attr & FileAttributes.ReparsePoint)!=0) return false;
                string key=prefix+Path.GetFileName(path);
                if ((attr & FileAttributes.Directory)!=0) {
                    if (!Matches(path,key+"/",map,ref seen)) return false;
                } else {
                    byte[] content;
                    if (!map.TryGetValue(key,out content) || !Same(path,content)) return false;
                    ++seen;
                }
            }
            return true;
        }
        static bool Valid(string dir,Dictionary<string,byte[]> map) {
            int count=0;
            return Directory.Exists(dir) && Matches(dir,"",map,ref count) && count==map.Count;
        }
        static Dictionary<string,byte[]> Inventory(Bundle b) {
            var map=new Dictionary<string,byte[]>(StringComparer.Ordinal);
            using (var zip=new ZipArchive(new MemoryStream(b.Bytes,false),ZipArchiveMode.Read)) {
                foreach (var entry in zip.Entries) {
                    if (!entry.FullName.StartsWith("VIDEOENGINE-Windows-x64/",StringComparison.Ordinal) ||
                        entry.FullName.Contains("\\") || entry.FullName.Contains(":") ||
                        entry.FullName.Contains("/../") || entry.FullName.Contains("/./") || entry.FullName.Contains("//"))
                        throw new InvalidDataException("安装介质路径无效。");
                    using(var input=entry.Open()) using(var mem=new MemoryStream()) {
                        input.CopyTo(mem); map.Add(entry.FullName,mem.ToArray());
                    }
                }
            }
            foreach(string name in new[]{"Host.ps1","Shell.ps1","Import.ps1","setup.ps1"})
                map.Add("launcher/"+name,Resource(name));
            // The original UI resolves its child worker relative to its own file, so the
            // adjacent wrapper can extend the source selection without modifying the media.
            map.Add("launcher/setup-ui.ps1",map["VIDEOENGINE-Windows-x64/installer/setup-ui.ps1"]);
            byte[] self=File.ReadAllBytes(Self.Location);
            map.Add("launcher/videoenging.exe",self);
            return map;
        }
        internal static void Validate(string releaseDir,string manifest) {
            var b=Current();
            Plain(releaseDir);
            var dir=Path.GetDirectoryName(releaseDir);
            if (b.Info.ManifestSha256!=manifest || Path.GetFileName(releaseDir)!="VIDEOENGINE-Windows-x64" ||
                !Valid(dir,Inventory(b))) throw new InvalidDataException("安装文件已改变，请重新打开启动器自动恢复。");
        }
        internal static string Stage(Bundle b) {
            var map=Inventory(b);
            string folder=Path.Combine(Root,"r",Hash(map["launcher/videoenging.exe"]).Substring(0,16)+"-"+b.Info.Sha256.Substring(0,16));
            Plain(folder);
            if (!Valid(folder,map)) {
                DirectoryFor(Path.GetDirectoryName(folder));
                string staging=DirectoryFor(folder+".new-"+Guid.NewGuid().ToString("N").Substring(0,10));
                foreach(var item in map) {
                    var path=Path.GetFullPath(Path.Combine(staging,item.Key.Replace('/','\\')));
                    if (!path.StartsWith(staging+"\\",StringComparison.OrdinalIgnoreCase))
                        throw new InvalidDataException("内容超出安装目录。");
                    Directory.CreateDirectory(Path.GetDirectoryName(path));
                    using (var f=new FileStream(path,FileMode.CreateNew,FileAccess.Write,FileShare.None))
                        f.Write(item.Value,0,item.Value.Length);
                }
                if (!Valid(staging,map)) throw new IOException("无法核对启动器文件。");
                if (Directory.Exists(folder)) {
                    string suffix=Guid.NewGuid().ToString("N").Substring(0,10);
                    try { Directory.Move(folder,folder+".prior-"+suffix); }
                    catch(IOException) { folder=folder+".restored-"+suffix; }
                    catch(UnauthorizedAccessException) { folder=folder+".restored-"+suffix; }
                }
                Directory.Move(staging,folder);
            }
            return folder;
        }
    }

    public sealed class Feed : IDisposable {
        readonly object gate=new object();
        readonly UpdateInfo current;
        CancellationTokenSource pending;
        UpdateInfo next;
        Bundle staged;
        string state="idle",message="启动器已就绪";
        long done,total;
        public string State { get { lock(gate) return state; } }
        public string Message { get { lock(gate) return message; } }
        public string NextVersion { get { lock(gate) return next==null?"":next.Version+" · "+next.Revision; } }
        public long Done { get { return Interlocked.Read(ref done); } }
        public long Total { get { return Interlocked.Read(ref total); } }
        public string Version { get { return current.Version; } }
        public string Revision { get { return current.Revision; } }
        public string Manifest { get { return current.ManifestSha256; } }
        public Feed(string manifest) {
            var active=Store.Current();
            if (active.Info.ManifestSha256!=manifest) throw new InvalidDataException("启动器与安装包版本不匹配。");
            current=active.Info;
        }
        public static void ValidateMedia(string folder,string manifest) { Store.Validate(folder,manifest); }
        public static string VerifiedMedia(string manifest) {
            if(!System.Text.RegularExpressions.Regex.IsMatch(manifest??"", "^[a-f0-9]{64}$")) return null;
            var b=manifest==Store.BaseManifest ? Store.Embedded() : Store.LoadSelection(Path.Combine(Store.DownloadRoot,manifest+".dat"));
            if(b.Info.ManifestSha256!=manifest) return null;
            return Path.Combine(Store.Stage(b),"VIDEOENGINE-Windows-x64");
        }
        public void Check() { Begin(false); }
        public void Download() { Begin(true); }
        void Begin(bool download) {
            lock(gate) {
                if (pending!=null || (download && next==null) || state=="ready") return;
                state=download?"downloading":"checking";
                message=download?"正在获取新版安装包":"正在检查更新";
                pending=new CancellationTokenSource();
                Interlocked.Exchange(ref done,0); Interlocked.Exchange(ref total,download?next.Bytes:0);
                var token=pending.Token;
                ThreadPool.QueueUserWorkItem(delegate { Work(download,token); });
            }
        }
        void Work(bool download,CancellationToken token) {
            string finalState, text;
            try {
                if (!download) {
                    var found=Updates.Check(current.Version,current.Revision,token);
                    token.ThrowIfCancellationRequested();
                    lock(gate) next=found;
                    finalState=found==null?"current":"available";
                    text=found==null?"已是最新预览版":"有新的安装包";
                } else {
                    var data=Updates.Download(next,Store.DownloadRoot,delegate(long received,long size) {
                        Interlocked.Exchange(ref done,received); Interlocked.Exchange(ref total,size);
                    },token);
                    var verified=new Bundle(data,next.Sha256,next.Commit);
                    token.ThrowIfCancellationRequested();
                    Store.SaveBundle(verified);
                    lock(gate) staged=verified;
                    finalState="ready"; text="新版已校验，可切换";
                }
            } catch(Exception e) {
                if(token.IsCancellationRequested) { finalState=download?"available":"offline"; text="已停止，仍可使用本地版"; }
                else {
                    finalState=download?"failed":"offline";
                    text=download?"下载未完成，可重试":"未能查新，可使用本地版";
                    if (e is InvalidDataException || e is CryptographicException) {
                        finalState="failed"; text="版本校验未通过，已保留原版";
                    }
                }
            }
            lock(gate) { pending.Dispose();pending=null;state=finalState;message=text; }
        }
        public void UseReady() {
            lock(gate) {
                if (state!="ready" || staged==null) throw new InvalidOperationException("新版尚未完成下载。");
                Store.Select(staged);
            }
        }
        public void Cancel() { lock(gate) if(pending!=null) pending.Cancel(); }
        public void Dispose() { Cancel(); }
    }

    internal static class Program {
        [STAThread]
        static int Main() {
            Application.EnableVisualStyles();
            try {
                using (var mutex = new Mutex(false,@"Local\videoenging-preview-launcher-"+WindowsIdentity.GetCurrent().User.Value)) {
                    bool owned=false;
                    try {
                        try { owned=mutex.WaitOne(0); } catch(AbandonedMutexException) { owned=true; }
                        if (!owned) {
                            MessageBox.Show("启动器已经打开，请回到原窗口继续。","videoenging"); return 2;
                        }
                        Store.DirectoryFor(Store.Root);
                        string session=Store.DirectoryFor(Path.Combine(Store.Root,"sessions",Guid.NewGuid().ToString("N")));
                        for (;;) {
                            Bundle b=Store.Current();
                            string path=Store.Stage(b);
                            string engine=Path.Combine(Environment.SystemDirectory,@"WindowsPowerShell\v1.0\powershell.exe");
                            string host=Path.Combine(path,"launcher","Host.ps1");
                            var args="-NoLogo -NoProfile -NonInteractive -STA -ExecutionPolicy Bypass -File \""+host+
                                "\" -SessionDirectory \""+session+"\" -Manifest "+b.Info.ManifestSha256;
                            var start=new ProcessStartInfo(engine,args) {WorkingDirectory=path,UseShellExecute=false,CreateNoWindow=true};
                            start.EnvironmentVariables.Remove("PSModulePath");
                            using(var viewer=Process.Start(start)) {
                                viewer.WaitForExit();
                                if (viewer.ExitCode!=17) return viewer.ExitCode;
                                if (Store.Current().Info.Sha256==b.Info.Sha256) throw new InvalidOperationException("未能切换安装介质。");
                            }
                        }
                    } finally { if (owned) mutex.ReleaseMutex(); }
                }
            } catch(Exception ex) {
                MessageBox.Show("启动器未能打开。已保留现有安装、项目和下载记录。\n\n"+ex.Message,
                    "videoenging · 启动器",MessageBoxButtons.OK,MessageBoxIcon.Error);
                return 1;
            }
        }
    }
}

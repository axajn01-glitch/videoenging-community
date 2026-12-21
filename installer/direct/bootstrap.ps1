# Windows PowerShell 5.1+. Returns the staged CPython path, and never activates it.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string] $Root,
    [Parameter(Mandatory)][string] $Downloads,
    [switch] $Online,
    [scriptblock] $OnProgress,
    [scriptblock] $CheckPause
)
$ErrorActionPreference = 'Stop'
$expected = 'f606681b2327210e2e7edf8c33f5260ea05d50f0c5b546f7c9fd535b21ec627a'
$size = 25675651
$filename = 'cpython-3.11.15+20260602-x86_64-pc-windows-msvc-install_only_stripped.tar.gz'
$source = 'https://github.com/astral-sh/python-build-standalone/releases/download/20260602/cpython-3.11.15%2B20260602-x86_64-pc-windows-msvc-install_only_stripped.tar.gz'

function Test-VEPlainDirectory([string]$Path) {
    $node = [IO.DirectoryInfo]::new([IO.Path]::GetFullPath($Path))
    if ($null -eq $node.Parent) { throw '需要单独的安装暂存目录。' }
    while ($null -ne $node) {
        if ($node.Exists -and ($node.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw '直接下载与安装暂存区不能穿过重定向目录。'
        }
        $node = $node.Parent
    }
}

function Test-VEArchive([IO.Stream]$Stream) {
    if ($Stream.Length -ne $size) { throw 'Python 上游归档大小不符，未执行。' }
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        $Stream.Position = 0
        $hash = [BitConverter]::ToString($sha.ComputeHash($Stream)).Replace('-', '')
        if ($hash -ne $expected) { throw 'Python 上游归档 SHA-256 不符，未执行。' }
    } finally { $sha.Dispose() }
}

function Assert-VEPrivatePartial([IO.FileStream]$Stream) {
    # Check the handle before any write. A hard link can otherwise redirect an
    # append into a preserved archive without the ReparsePoint attribute.
    if (!('VideoEngine.PrivatePart' -as [type])) {
        Add-Type -TypeDefinition @'
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;
namespace VideoEngine {
    public static class PrivatePart {
        [StructLayout(LayoutKind.Explicit, Size=52)]
        struct Info {
            [FieldOffset(0)] public uint Attributes;
            [FieldOffset(40)] public uint Links;
        }
        [DllImport("kernel32.dll")]
        static extern bool GetFileInformationByHandle(SafeFileHandle file, out Info info);
        public static bool Check(SafeFileHandle file) {
            Info info;
            return GetFileInformationByHandle(file, out info) && info.Links == 1
                && (info.Attributes & 0x400) == 0;
        }
    }
}
'@
    }
    if (![VideoEngine.PrivatePart]::Check($Stream.SafeFileHandle)) { throw 'Python 下载断点不是独立文件。' }
}

function Request-VEInterpreter([long]$Offset) {
    $uri = [Uri]$source
    for ($redirect = 0; $redirect -lt 5; $redirect++) {
        if ($uri.Scheme -ne 'https' -or $uri.Port -ne 443 -or $uri.UserInfo -or
                $uri.Host -notin @('github.com','release-assets.githubusercontent.com','objects.githubusercontent.com')) {
            throw 'Python 下载地址不属于指定上游。'
        }
        $req = [Net.HttpWebRequest]::Create($uri)
        $req.AllowAutoRedirect = $false
        $req.Timeout = 45000
        $req.ReadWriteTimeout = 45000
        $req.UserAgent = 'videoenging-direct-setup/1'
        $req.Headers['Accept-Encoding'] = 'identity'
        if ($Offset) { $req.AddRange($Offset) }
        $response = $req.GetResponse()
        if ([int]$response.StatusCode -notin @(301,302,303,307,308)) { return $response }
        try { $uri = [Uri]::new($uri, [string]$response.Headers['Location']) }
        finally { $response.Dispose() }
    }
    throw '上游连续重定向，未取得 Python。'
}

function Receive-VEInterpreter($Response,[IO.FileStream]$Output,[long]$Offset,$Meter) {
    if ([int]$Response.StatusCode -eq 200) {
        $Offset = 0
    } elseif ([int]$Response.StatusCode -ne 206 -or !$Offset -or
            $Response.Headers['Content-Range'] -cne "bytes $Offset-$($size-1)/$size") {
        throw 'Python 下载响应的续传区间不符，已保留原断点。'
    }
    if (($Response.ContentLength -ge 0 -and $Response.ContentLength -ne $size-$Offset) -or
            $Response.Headers['Content-Encoding'] -notin @($null,'','identity')) {
        throw 'Python 下载响应不符合安装清单。'
    }
    $inputStream = $Response.GetResponseStream()
    $buffer = New-Object byte[] 131072
    $sample = [Diagnostics.Stopwatch]::StartNew()
    $speed = [Diagnostics.Stopwatch]::StartNew()
    $start = $Offset
    if ($OnProgress) { & $OnProgress 'download' $Offset $size $Meter.net }
    $Output.Position = $Offset
    while ($true) {
        if ($CheckPause) { & $CheckPause }
        try { $count = $inputStream.Read($buffer, 0, $buffer.Length) }
        catch [IO.IOException] { throw [Net.WebException]::new('Python 下载连接已断开。') }
        if (!$count) { break }
        if ($Output.Position + $count -gt $size) { throw 'Python 下载超出规定大小。' }
        # If Range was ignored, overwrite from byte zero. A short replay must
        # never leave a mixture of bytes from two different representations.
        if ($Output.Length -gt $Output.Position) { $Output.SetLength($Output.Position) }
        $Output.Write($buffer, 0, $count)
        $Meter.net += $count
        if ($OnProgress -and ($sample.ElapsedMilliseconds -ge 450 -or $Output.Position -eq $size)) {
            & $OnProgress 'download' $Output.Position $size $Meter.net
            $sample.Restart()
        }
        if ($Meter.monitor -and $speed.Elapsed.TotalSeconds -ge 30 -and $Output.Position -lt $size) {
            if (($Output.Position-$start) -lt 65536*$speed.Elapsed.TotalSeconds) {
                $Meter.monitor = $false
                throw [Net.WebException]::new('Python 下载速度持续偏低。')
            }
            $start = $Output.Position
            $speed.Restart()
        }
    }
    if ($Output.Position -ne $size) { throw [Net.WebException]::new('Python 下载提前中断。') }
}

function Get-VEInterpreterArchive([string]$Target,$Meter) {
    $part = $Target + '.part'
    $delays = @(1,2,4,8,15,30) + @(60)*9
    $attempt = 0
    $repaired = $false
    $restart = $false
    while ($true) {
        if ($CheckPause) { & $CheckPause }
        foreach ($path in @($Target,$part)) {
            if (![IO.File]::Exists($path)) { continue }
            if ([IO.File]::GetAttributes($path) -band [IO.FileAttributes]::ReparsePoint) {
                throw 'Python 下载文件不能是链接。'
            }
            $stream = [IO.File]::OpenRead($path)
            try {
                if ($path -eq $part -and $stream.Length -lt $size) { continue }
                try { Test-VEArchive $stream; $valid = $true }
                catch {
                    if (!$Online -or $_.Exception.Message -notmatch '归档.*不符') { throw }
                    $valid = $false
                }
            } finally { $stream.Dispose() }
            if ($valid) {
                if ($path -eq $part) { [IO.File]::Move($part,$Target) }
                return
            }
            [IO.File]::Move($path,(Join-Path $Downloads ('damaged-'+[Guid]::NewGuid().ToString('N'))))
            if ($repaired) { throw 'Python 两次校验失败，已隔离异常文件。' }
            $repaired = $true
            if ($OnProgress) { & $OnProgress 'repair' 0 $size $Meter.net }
        }
        if (!$Online) { throw '离线缓存中没有锁定的 Python 3.11.15 归档。' }
        $out = [IO.File]::Open($part,'OpenOrCreate','ReadWrite','None')
        try {
            Assert-VEPrivatePartial $out
            $offset = if ($restart) { 0 } else { $out.Length }
            try {
                $response = Request-VEInterpreter $offset
                try { Receive-VEInterpreter $response $out $offset $Meter }
                finally { $response.Dispose() }
            } catch [Net.WebException] {
                $failure = $_.Exception
                $code = 0
                if ($failure.Response) {
                    $code = [int]$failure.Response.StatusCode
                    $failure.Response.Dispose()
                }
                $restart = ($code -eq 416 -and $offset)
                if ($failure.Status -in @('TrustFailure','SecureChannelFailure') -or
                        ($code -and !$restart -and $code -notin @(408,429,500,502,503,504))) { throw }
                if ($attempt -ge $delays.Count) { throw '网络持续不可用。已保存下载进度，请在恢复后继续安装。' }
                if ($OnProgress) { & $OnProgress 'retry' $out.Length $size $Meter.net }
                for ($wait = $delays[$attempt]; $wait -gt 0; $wait--) {
                    if ($CheckPause) { & $CheckPause }
                    Start-Sleep -Seconds 1
                }
                $attempt++
            }
        } finally { $out.Dispose() }
    }
}

if (![Environment]::Is64BitProcess) { throw '请使用 x64 Windows PowerShell。' }
$Root = [IO.Path]::GetFullPath($Root)
$Downloads = [IO.Path]::GetFullPath($Downloads)
Test-VEPlainDirectory $Root
Test-VEPlainDirectory $Downloads
[void][IO.Directory]::CreateDirectory($Downloads)
$archive = Join-Path $Downloads $filename
$tar = Join-Path ([Environment]::SystemDirectory) 'tar.exe'
if (![IO.File]::Exists($tar)) { throw '需要系统自带 tar.exe 才能解压 Python。' }
$meter = @{net=0L;monitor=$true}
$protocol = [Net.ServicePointManager]::SecurityProtocol
try {
    [Net.ServicePointManager]::SecurityProtocol = $protocol -bor [Net.SecurityProtocolType]::Tls12
    Get-VEInterpreterArchive $archive $meter
} finally { [Net.ServicePointManager]::SecurityProtocol = $protocol }
if ([IO.File]::GetAttributes($archive) -band [IO.FileAttributes]::ReparsePoint) {
    throw 'Python 下载文件不能是链接。'
}
$locked = [IO.File]::Open($archive,'Open','Read','Read')
try {
    if ($OnProgress) { & $OnProgress 'check' 0 0 $meter.net }
    Test-VEArchive $locked
    $tempPath = Join-Path $Downloads ('.python-' + [Guid]::NewGuid().ToString('N'))
    if (Test-Path -LiteralPath $tempPath) { throw '临时目录已被占用。' }
    [void][IO.Directory]::CreateDirectory($tempPath)
    try {
        # Windows tar only sees the SHA-256 pinned original archive.
        if ($OnProgress) { & $OnProgress 'unpack' 0 0 $meter.net }
        for ($try = 0; $try -lt 3; $try++) {
            if ($CheckPause) { & $CheckPause }
            & $tar '-xf' $archive '-C' $tempPath
            if ($LASTEXITCODE -eq 0) { break }
            if ($try -eq 2) { throw 'Python 原始归档无法解压。' }
            Test-VEArchive $locked
            Start-Sleep -Seconds (1 + $try)
        }
        $temporary = Join-Path $tempPath 'python\python.exe'
        $module = Join-Path $PSScriptRoot 'origins.py'
        if (![IO.File]::Exists($temporary)) { throw 'Python 上游目录结构与锁定版本不匹配。' }
        if ($OnProgress) { & $OnProgress 'check' 0 0 $meter.net }
        $report = & $temporary -I -S -B -X utf8 $module --python-only --repair --root $Root --downloads $Downloads
        if ($LASTEXITCODE -ne 0 -or !$report) { throw '锁定解释器文件组核对失败，未激活。' }
        $parsed = $report | ConvertFrom-Json
        if ($parsed.cpython.sha256 -ne '43aaa9c7c1aeb5fd4d6063a341b02543a3220b402b59136ba61da3ec2cb211f6') {
            throw 'Python 解压结果与原发行锁不一致。'
        }
    } finally {
        $directory = [IO.DirectoryInfo]::new($tempPath)
        if ($directory.Exists -and $directory.Parent.FullName -eq [IO.DirectoryInfo]::new($Downloads).FullName -and
                $directory.Name -match '^\.python-[a-f0-9]{32}$' -and !($directory.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            Remove-Item -LiteralPath $directory.FullName -Force -Recurse
        }
    }
} finally { $locked.Dispose() }
$python = Join-Path $Root 'h3-first-frame\runtime\venv\Scripts\python.exe'
if (![IO.File]::Exists($python)) { throw '候选解释器缺失。' }
$python

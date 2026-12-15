# Windows PowerShell 5.1+. Returns the staged CPython path, and never activates it.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string] $Root,
    [Parameter(Mandatory)][string] $Downloads,
    [switch] $Online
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

function Get-VEInterpreterArchive([string]$Target) {
    if ([IO.File]::Exists($Target)) { return }
    if (!$Online) { throw '离线缓存中没有锁定的 Python 3.11.15 归档。' }
    $uri = [Uri]$source
    $temp = $Target + '.' + [Guid]::NewGuid().ToString('N') + '.part'
    $created = $false
    $protocol = [Net.ServicePointManager]::SecurityProtocol
    try {
        [Net.ServicePointManager]::SecurityProtocol = $protocol -bor [Net.SecurityProtocolType]::Tls12
        for ($attempt = 0; $attempt -lt 5; $attempt++) {
            if ($uri.Scheme -ne 'https' -or $uri.Port -ne 443 -or $uri.UserInfo -or
                  $uri.Host -notin @('github.com','release-assets.githubusercontent.com','objects.githubusercontent.com')) {
                throw 'Python 下载地址不属于指定上游。'
            }
            $req = [Net.HttpWebRequest]::Create($uri)
            $req.AllowAutoRedirect = $false
            $req.Timeout = 60000
            $req.ReadWriteTimeout = 60000
            $req.UserAgent = 'videoenging-direct-setup/1'
            $response = $req.GetResponse()
            try {
                if ([int]$response.StatusCode -in @(301,302,303,307,308)) {
                    $uri = [Uri]::new($uri, [string]$response.Headers['Location'])
                    continue
                }
                if ([int]$response.StatusCode -ne 200 -or $response.ContentLength -gt $size) {
                    throw 'Python 下载响应不符合安装清单。'
                }
                $out = [IO.File]::Open($temp, 'CreateNew', 'ReadWrite', 'None')
                $created = $true
                try {
                    $inputStream = $response.GetResponseStream()
                    $buffer = New-Object byte[] 1048576
                    while (($count = $inputStream.Read($buffer, 0, $buffer.Length)) -gt 0) {
                        if ($out.Length + $count -gt $size) { throw 'Python 下载超出规定大小。' }
                        $out.Write($buffer, 0, $count)
                    }
                    Test-VEArchive $out
                } finally { $out.Dispose() }
                [IO.File]::Move($temp, $Target)
                $created = $false
                return
            } finally { $response.Dispose() }
        }
        throw '上游连续重定向，未取得 Python。'
    } finally {
        [Net.ServicePointManager]::SecurityProtocol = $protocol
        if ($created -and [IO.File]::Exists($temp)) { [IO.File]::Delete($temp) }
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
Get-VEInterpreterArchive $archive
if ([IO.File]::GetAttributes($archive) -band [IO.FileAttributes]::ReparsePoint) {
    throw 'Python 下载文件不能是链接。'
}
$locked = [IO.File]::Open($archive,'Open','Read','Read')
try {
    Test-VEArchive $locked
    $tempPath = Join-Path $Downloads ('.python-' + [Guid]::NewGuid().ToString('N'))
    if (Test-Path -LiteralPath $tempPath) { throw '临时目录已被占用。' }
    [void][IO.Directory]::CreateDirectory($tempPath)
    try {
        # Windows tar only sees the SHA-256 pinned original archive.
        & $tar '-xf' $archive '-C' $tempPath
        if ($LASTEXITCODE -ne 0) { throw 'Python 原始归档无法解压。' }
        $temporary = Join-Path $tempPath 'python\python.exe'
        $module = Join-Path $PSScriptRoot 'origins.py'
        if (![IO.File]::Exists($temporary)) { throw 'Python 上游目录结构与锁定版本不匹配。' }
        $report = & $temporary -I -S -B -X utf8 $module --python-only --root $Root --downloads $Downloads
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

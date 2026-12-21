# Offline Windows PowerShell 5.1 regression. Supply an independently trusted
# digest before loading any code from the ZIP. No setup worker or GPU calls.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Package,
    [Parameter(Mandatory)][ValidatePattern('^[0-9a-fA-F]{64}$')][string]$Sha256,
    [switch]$UseSource,
    [string]$ScratchParent,
    [string]$Output
)
$ErrorActionPreference='Stop'
$script:Utf8=[Text.UTF8Encoding]::new($false)
$tests=[Collections.Generic.List[string]]::new()
$gaps=[Collections.Generic.List[string]]::new()
function Assert-MediaCheck($Condition,$Name) {
    if (!$Condition) { throw "Failed: $Name" }
    $tests.Add($Name)
}
function Assert-MediaRejected([scriptblock]$Action,$Pattern,$Name) {
    $failure=$null
    try { & $Action | Out-Null } catch { $failure=$_.Exception.Message }
    Assert-MediaCheck ($failure -and $failure -match $Pattern) "$Name (expected $Pattern)"
}
if ($PSVersionTable.PSEdition -ne 'Desktop' -or ![Environment]::Is64BitProcess -or ('VideoEngine.InstallProbe' -as [type])) {
    throw 'Run in a fresh x64 Windows PowerShell 5.1 process.'
}
# The short root case must stay below the 250-character native DLL warning
# threshold even in a deep checkout. No redirection of real user settings.
$leaf='qa-'+[guid]::NewGuid().ToString('n').Substring(0,12)
$candidates=@([IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../../.videoengine')))
if ($ScratchParent) {
    $candidates=@((Resolve-Path -LiteralPath $ScratchParent).ProviderPath)
} elseif ($candidates[0].Length -gt 64) {
    $candidates+=@([IO.Path]::GetTempPath(),[Environment]::GetEnvironmentVariable('TEMP','User'))
}
$parent=$null
foreach ($candidate in $candidates) {
    if (!$candidate -or ![IO.Path]::IsPathRooted($candidate)) { continue }
    $path=[IO.DirectoryInfo]::new($candidate).FullName.TrimEnd('\')
    if ($path -match '^[A-Za-z]:\\.' -and $path.Length -le 64) { $parent=$path; break }
}
if (!$parent) { throw 'Use -ScratchParent with a short, writable local scratch directory (64 characters or less).' }
$root=Join-Path $parent $leaf
$ReleaseDirectory=Join-Path $root 'VIDEOENGINE-Windows-x64'
$InstallDirectory=Join-Path $root '中文 测试'
$SessionDirectory=Join-Path $root 'logs'
$registry=Join-Path $root 'registry'
$scoped=@{VIDEOENGINE_REGISTRY_DIR=$registry;VIDEOENGINE_PROGRAMS_DIR=(Join-Path $root 'menu');
    VIDEOENGINE_DESKTOP_DIR=(Join-Path $root 'desk');VIDEOENGINE_NO_BROWSER='1'}
$saved=@{}
Add-Type -AssemblyName System.IO.Compression.FileSystem
$archive=(Resolve-Path -LiteralPath $Package).ProviderPath
if (Test-Path -LiteralPath $root) { throw 'Unexpected existing fixture' }
[void][IO.Directory]::CreateDirectory($root)
try {
    foreach ($k in $scoped.Keys) {
        $saved[$k]=[Environment]::GetEnvironmentVariable($k,'Process')
        [Environment]::SetEnvironmentVariable($k,$scoped[$k],'Process')
    }
    $file=[IO.File]::OpenRead($archive)
    try {
        $hasher = [Security.Cryptography.SHA256]::Create()
        try { $hash = [BitConverter]::ToString($hasher.ComputeHash($file)).Replace('-','') }
        finally { $hasher.Dispose() }
        Assert-MediaCheck ($hash -eq $Sha256) 'Trusted ZIP digest'
        [IO.Compression.ZipFile]::ExtractToDirectory($archive,$root)
    } finally { $file.Dispose() }
    $installer=Join-Path $ReleaseDirectory 'installer'
    if ($UseSource) {
        foreach ($name in @('setup-core.ps1','preflight.ps1')) {
            [IO.File]::Copy((Join-Path $PSScriptRoot "../$name"),(Join-Path $installer $name),$true)
        }
    }
    . (Join-Path $installer 'setup-core.ps1')
    . (Join-Path $installer 'preflight.ps1')
    $release=Get-VERelease
    $app,$runtime=$release.Manifest.packages
    $plan=Read-VEDirectPlan $runtime
    Assert-MediaCheck ($release.Manifest.channel -ceq 'preview' -and $release.Manifest.source_commit -cmatch '^[0-9a-f]{40}$' -and
        $runtime.format -ceq 'direct-v1' -and $app.file -ceq 'app.zip' -and !$app.url) 'Preview direct plan and helper hashes'
    [void][IO.Directory]::CreateDirectory($SessionDirectory)
    # Prevent discovery of any home-directory models or legacy archives.
    Write-VEReport 'options.json' @{upstream_only=$true}

    # Model only hardware inventory. Real Windows filesystem paths, free
    # bytes, file attributes, locking and all installer decisions remain live.
    Add-Type -TypeDefinition @'
namespace VideoEngine {
    public static class InstallProbe {
        public static int Cuda() { return 13000; }
        public static object Memory() { return new { TotalPhysical=16L<<30, AvailablePhysical=12L<<30 }; }
        public static long FreeBytes(string path, out string volume, out string format) {
            volume = System.IO.Path.GetPathRoot(path);
            var drive = new System.IO.DriveInfo(volume);
            format = drive.DriveFormat;
            return drive.AvailableFreeSpace;
        }
    }
}
'@
    function Get-VEGpuInventory {
        [pscustomobject]@{Name='fixture';Capability='8.6';TotalMiB=8192;FreeMiB=6144;Readable=$true;Uuid='GPU-fixture'}
    }
    $short=Get-VEPreflight $InstallDirectory 0 1
    Assert-MediaCheck ($short.Ready -and !($short.SummaryLines -match 'NumPy DLL') -and
        !(Test-Path -LiteralPath $InstallDirectory)) 'Short Unicode root, no installation created'
    $long=Get-VEPreflight (Join-Path $root ('长'*62)) 0 1
    Assert-MediaCheck ($long.Ready -and ($long.SummaryLines -match 'NumPy DLL')) 'Long native path warning'
    $low=Get-VEPreflight $InstallDirectory 0 ([long]::MaxValue)
    Assert-MediaCheck (!$low.Ready -and ($low.Issues -match '还需释放')) 'Space refusal'
    $collision=Get-VEPreflight (Join-Path $ReleaseDirectory 'app.zip') 0 1
    Assert-MediaCheck (!$collision.Ready -and ($collision.Issues -match '已有文件重名')) 'Existing file collision'
    $estimate=Get-VEInstallPlan
    $budgetOk=if ($release.Manifest.delivery_revision -eq 'direct.11') {
        $estimate.InstallAction -eq 'Install' -and !$estimate.ExistingLauncher -and
        $estimate.DirectDownloadEstimate -eq 9534577555L -and $estimate.DownloadBytes -eq 80563235826L -and
        $estimate.RequiredFreeBytes -ge (12GB+4GB+2GB+9207261103L+70776463775L)
    } else { $estimate.DirectDownloadEstimate -ge 12GB }
    Assert-MediaCheck ($estimate.DirectPlan -ceq $runtime.sha256 -and $budgetOk -and
        $estimate.DownloadBytes -gt $estimate.DirectDownloadEstimate -and !$estimate.ModelSource) 'Offline plan and transfer budget'
    [void][IO.Directory]::CreateDirectory($InstallDirectory)
    $lock=Join-Path $InstallDirectory 'setup.lock'
    [IO.File]::WriteAllText($lock,'old')
    [IO.File]::SetAttributes($lock,'ReadOnly')
    try {
        Assert-MediaRejected { $handle=[IO.File]::Open($lock,'OpenOrCreate','ReadWrite','None'); $handle.Dispose() } 'denied|拒绝' 'Windows write denial'
        $blocked=Get-VEPreflight $InstallDirectory 0 1
        if (!$UseSource -and $release.Manifest.delivery_revision -ceq 'direct.3' -and $blocked.Ready) {
            $gaps.Add('direct.3 misses a read-only setup.lock during preflight')
        } else {
            Assert-MediaCheck (!$blocked.Ready -and ($blocked.Issues -match '无法写入')) 'Read-only lock refused in preflight'
            Assert-MediaRejected { Open-VEInstallLock $lock 'busy' } '写入权限' 'Permission diagnostic'
        }
    } finally { [IO.File]::SetAttributes($lock,'Normal') }
    if (Get-Command Open-VEInstallLock -CommandType Function -ErrorAction SilentlyContinue) {
        $held=Open-VEInstallLock $lock 'busy'
        try {
            Assert-MediaRejected { Open-VEInstallLock $lock 'busy' } '^busy$' 'Genuine sharing conflict'
            Assert-MediaCheck ((Get-VEPreflight $InstallDirectory 0 1).Ready) 'Preflight while holding own lock'
        } finally { $held.Dispose() }
    }
    Assert-MediaCheck ([IO.File]::ReadAllText($lock) -ceq 'old' -and
        !@(Get-ChildItem -LiteralPath $root -Filter '.ve-write-*' -Recurse -Force).Count) 'Old lock retained, no write probes left'

    # Mutate only the isolated copy. No online switch or runtime installer.
    $appPath=Join-Path $ReleaseDirectory $app.file
    $bytes=[IO.File]::ReadAllBytes($appPath)
    $bytes[0]=$bytes[0] -bxor 1
    [IO.File]::WriteAllBytes($appPath,$bytes)
    Assert-MediaRejected { Expand-VEPackage $release $app } 'SHA-256' 'Same-size application corruption'
    $bytes[0]=$bytes[0] -bxor 1
    [IO.File]::WriteAllBytes($appPath,$bytes)
    Expand-VEPackage $release $app
    Assert-MediaCheck (Test-VEPackageComplete $release $app) 'Application deployed and all members checked'
    $downloads=Initialize-VEDirectCache $release $runtime
    $bootstrap=Join-Path $installer 'direct/bootstrap.ps1'
    Assert-MediaRejected { & $bootstrap -Root $release.Cache -Downloads $downloads } '离线缓存' 'Offline acquisition stops without CPython'
    $name=[regex]::Match([IO.File]::ReadAllText($bootstrap),"(?m)^\x24filename = '(cpython-[\w.+-]+\.tar\.gz)'").Groups[1].Value
    if (!$name) { throw 'Unexpected interpreter filename' }
    [IO.File]::WriteAllText((Join-Path $downloads $name),'incomplete')
    Assert-MediaRejected { & $bootstrap -Root $release.Cache -Downloads $downloads } '归档大小不符' 'Truncated CPython refused before extraction'
    Assert-MediaCheck (!(Test-VEPackageComplete $release $runtime) -and !(Test-Path -LiteralPath $release.Cache)) 'No runtime completion or model tree'
    function Get-VEChannelService { [pscustomobject]@{identity=@{busy=$true}} }
    Assert-MediaRejected { Assert-VEUpgradeHandoff @{version='fixture'} $release.Sha256 } '仍有任务' 'Busy service fixture prevents handoff'

    # Invoke the pinned daily launcher in an isolated root with a mismatched
    # receipt. It must take the preview switch lock and stop before launching.
    $launcher=Join-Path $InstallDirectory 'VIDEOENGINE.exe'
    [IO.File]::Copy((Join-Path $ReleaseDirectory 'Setup.exe'),$launcher)
    Assert-MediaCheck ((Get-VEFileHash $launcher) -ceq '3f566baedd6251fe9289a2e356c97dd2da53e3937beff9b31b4aeeda10400aa0') 'Pinned launcher'
    $entry=Join-Path $InstallDirectory 'installer'
    [void][IO.Directory]::CreateDirectory($entry)
    foreach ($name in @('open.ps1','channels.ps1')) { [IO.File]::Copy((Join-Path $installer $name),(Join-Path $entry $name)) }
    $active=Join-Path $InstallDirectory 'active.json'
    Write-VEChannelJson $active @{channel='preview';slot=('versions/'+$release.Sha256.Substring(0,24));manifest=$release.Sha256;version=$release.Manifest.version}
    $before=Get-VEFileHash $active
    Write-VEChannelJson (Join-Path $release.Slot 'install-receipt.json') @{manifest=('0'*64);root=$release.Slot;version=$release.Manifest.version}
    Assert-MediaRejected { Resolve-VEDailyRelease $InstallDirectory 'preview' } '收据与激活记录不一致' 'Mismatched receipt rejected'
    $child=Start-Process -FilePath $launcher -WorkingDirectory $InstallDirectory -WindowStyle Hidden -PassThru
    try {
        if (!$child.WaitForExit(20000)) { $child.Kill(); throw 'Fixture launcher timeout' }
        Assert-MediaCheck ($child.ExitCode -eq 1 -and [IO.File]::Exists((Join-Path $registry 'preview-switch.lock')) -and
            !(Test-Path -LiteralPath (Join-Path $InstallDirectory 'launch.lock')) -and
            !(Test-Path -LiteralPath (Join-Path $registry 'preview.json')) -and (Get-VEFileHash $active) -ceq $before) 'Daily launcher refused broken activation'
    } finally { $child.Dispose() }
    $result=[ordered]@{passed=($gaps.Count -eq 0);checked=$tests;gaps=$gaps;at=[DateTime]::UtcNow.ToString('o')
        mode=$(if ($UseSource) {'source-over-media'} else {'package'});powershell=$PSVersionTable.PSVersion.ToString()
        package_sha256=$Sha256;manifest=$release.Sha256;source_commit=$release.Manifest.source_commit;revision=$release.Manifest.delivery_revision
        runtime_plan=$runtime.sha256;app=$app.sha256;core=(Get-VEFileHash (Join-Path $installer 'setup-core.ps1'))
        preflight=(Get-VEFileHash (Join-Path $installer 'preflight.ps1'));download_estimate=$estimate.DownloadBytes
        scope='Offline Windows filesystem and launcher. Synthetic GPU, RAM, service and activation. No ACL matrix, full installation, live server, model or user acceptance.'}
} finally {
    foreach ($k in $saved.Keys) { [Environment]::SetEnvironmentVariable($k,$saved[$k],'Process') }
    $tmp=Get-Item -LiteralPath $root -Force
    if ($tmp.Parent.FullName -ne $parent -or $tmp.Name -cne $leaf -or ($tmp.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Refusing cleanup outside the test directory'
    }
    Remove-Item -LiteralPath $tmp.FullName -Recurse -Force
}
$json=$result|ConvertTo-Json -Depth 5
if ($Output) { [IO.File]::WriteAllText($ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Output),$json,$script:Utf8) }
$json
if (!$result.passed) { exit 2 }

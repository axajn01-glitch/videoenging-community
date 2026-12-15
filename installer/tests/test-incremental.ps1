# Windows PowerShell 5.1. Compare two pinned direct media and exercise the
# existing same-channel commit/restore path. No Setup, app, shortcuts or service.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$PreviousPackage,
    [Parameter(Mandatory)][ValidatePattern('^[A-Fa-f0-9]{64}$')][string]$PreviousSha256,
    [Parameter(Mandatory)][string]$Package,
    [Parameter(Mandatory)][ValidatePattern('^[A-Fa-f0-9]{64}$')][string]$Sha256,
    [string]$EngineDirectory
)
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
if (!$EngineDirectory) { $EngineDirectory=Split-Path $PSScriptRoot -Parent }
$source=(Resolve-Path -LiteralPath $EngineDirectory).ProviderPath
. (Join-Path $source 'setup-core.ps1')
$parent=[IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\')
$leaf='ve-delta-'+[guid]::NewGuid().ToString('n')
$tree=Join-Path $parent $leaf
$InstallDirectory=Join-Path $tree 'Preview App'
$script:checks=0
function Assert-Delta($ok,$label) {
    if (!$ok) { throw "Incremental check failed: $label" }
    $script:checks++
}
function Get-DeltaIndex($Zip,$Prefix) {
    $index=@{}
    foreach ($entry in $Zip.Entries) {
        $name=$entry.FullName
        if (!$name.StartsWith($Prefix,[StringComparison]::Ordinal) -or !$entry.Name) { throw "Unexpected media path: $name" }
        $name=$name.Substring($Prefix.Length)
        if ($index.ContainsKey($name)) { throw "Duplicate media path: $name" }
        $inputStream=$entry.Open()
        $h=[Security.Cryptography.SHA256]::Create()
        try { $index[$name]=[BitConverter]::ToString($h.ComputeHash($inputStream)).Replace('-','').ToLowerInvariant() }
        finally { $h.Dispose(); $inputStream.Dispose() }
    }
    return $index
}
function Read-DeltaMedia($File,$Expected,$Label) {
    $path=(Resolve-Path -LiteralPath $File).ProviderPath
    $ReleaseDirectory=Join-Path $tree $Label
    $prefix='VIDEOENGINE-Windows-x64/'
    $zip=[IO.Compression.ZipFile]::OpenRead($path)
    try {
        Assert-Delta ((Get-VEFileHash $path) -ceq $Expected.ToLowerInvariant()) "$Label media digest"
        $index=Get-DeltaIndex $zip $prefix
        [void][IO.Directory]::CreateDirectory((Join-Path $ReleaseDirectory 'installer'))
        # Run only repository code. Use the packaged open.ps1 and Setup.exe
        # strictly as data. The target installer performs both switches.
        foreach ($fileName in 'installer/setup-core.ps1','installer/channels.ps1') {
            $scriptFile=Join-Path $source (Split-Path $fileName -Leaf)
            if ($Label -eq 'after' -or $fileName -eq 'installer/channels.ps1') {
                Assert-Delta ((Get-VEFileHash $scriptFile) -ceq $index[$fileName]) "$Label $fileName does not match engine"
            }
            [IO.File]::Copy($scriptFile,(Join-Path $ReleaseDirectory $fileName))
        }
        foreach ($fileName in 'manifest.json','installer/open.ps1','Setup.exe','runtime-plan.json') {
            [IO.Compression.ZipFileExtensions]::ExtractToFile($zip.GetEntry($prefix+$fileName),(Join-Path $ReleaseDirectory $fileName))
        }
        $release=Get-VERelease
        $manifest=$release.Manifest
        Assert-Delta ($manifest.source_commit -cmatch '^[0-9a-f]{40}$' -and $manifest.packages.Count -eq 2 -and
            $manifest.packages[0].file -ceq 'app.zip' -and $manifest.packages[1].format -ceq 'direct-v1') "$Label direct source"
        foreach ($pkg in $manifest.packages) {
            Assert-Delta ($pkg.sha256 -ceq $index[$pkg.file] -and $pkg.bytes -eq $zip.GetEntry($prefix+$pkg.file).Length) "$Label $($pkg.file)"
        }
        $plan=Read-VEJson (Join-Path $ReleaseDirectory 'runtime-plan.json')
        foreach ($binding in $plan.files.PSObject.Properties) {
            Assert-Delta ($binding.Value -ceq $index[$binding.Name]) "$Label $($binding.Name)"
        }
        # Installer code can change while the pinned runtime is unchanged.
        # Only allow the list of helper-file hashes to differ in this test.
        $plan.PSObject.Properties.Remove('files')
        $runtime=$plan | ConvertTo-Json -Compress -Depth 24
        $appStream=$zip.GetEntry($prefix+'app.zip').Open()
        try {
            $app=[IO.Compression.ZipArchive]::new($appStream,'Read')
            try { $inner=Get-DeltaIndex $app '' } finally { $app.Dispose() }
        } finally { $appStream.Dispose() }
        Assert-Delta ($inner['installer/open.ps1'] -ceq $index['installer/open.ps1']) "$Label launcher inside app"
        $channel=Get-VEChannel $manifest
        $record=[pscustomobject]@{
            channel=$channel;root=$InstallDirectory;slot=('versions/'+(Split-Path $release.Slot -Leaf))
            manifest=$release.Sha256;version=$manifest.version;gpu_uuid='fixture';profile='fixture'
            workspace=(Join-Path $InstallDirectory 'workspace');recovery=(Join-Path $InstallDirectory 'recovery')
        }
        [void][IO.Directory]::CreateDirectory($release.Slot)
        Write-VEChannelJson (Join-Path $release.Slot 'install-receipt.json') @{
            fixture=$true;root=$release.Slot;manifest=$record.manifest;version=$record.version
        }
        return [pscustomobject]@{media=$ReleaseDirectory;record=$record;outer=$index;inner=$inner;runtime=$runtime;identity=[ordered]@{
            version=$manifest.version;revision=$manifest.delivery_revision;source_commit=$manifest.source_commit
            package_sha256=$Expected.ToLowerInvariant();manifest_sha256=$record.manifest;app_sha256=$index['app.zip']
            runtime_plan_sha256=$index['runtime-plan.json']
        }}
    } finally { $zip.Dispose() }
}
function Set-DeltaEntry($Target,$Prior) {
    $ReleaseDirectory=$Target.media
    . (Join-Path $ReleaseDirectory 'installer/setup-core.ps1')
    function Set-VEReleaseShortcuts($Release,$Prior,$Before) {
        $staged=Read-VEActivation $InstallDirectory $channel
        Assert-Delta ($staged.manifest -ceq $Target.record.manifest) 'target activation staged'
        $launchHash=Get-VEFileHash (Join-Path $InstallDirectory 'installer/open.ps1')
        Assert-Delta ($launchHash -ceq $Target.outer['installer/open.ps1']) 'target launcher staged'
        $script:shortcutCalls++
    }
    $r=$Target.record
    Publish-VEInstalledEntry $r $r $Prior
}
function Test-DeltaEntry($Expected) {
    $active=Resolve-VEDailyRelease $InstallDirectory $channel
    Assert-Delta ($active.manifest -ceq $Expected.record.manifest -and $active.version -ceq $Expected.record.version) 'channel and active receipt'
    Assert-Delta ((Get-VEWorkspaceIdentity $active).id -ceq $workspaceId) 'workspace identity'
    Assert-Delta ((Get-VEFileHash $project) -ceq $projectHash) 'workspace bytes'
    Assert-Delta ((Get-VEFileHash $otherChannel) -ceq $otherHash) 'other channel unchanged'
    foreach ($name in 'installer/open.ps1','installer/channels.ps1','Setup.exe') {
        $dest=if ($name -eq 'Setup.exe') { 'VIDEOENGINE.exe' } else { $name }
        Assert-Delta ((Get-VEFileHash (Join-Path $InstallDirectory $dest)) -ceq $Expected.outer[$name]) "installed $dest"
    }
}
if (Test-Path -LiteralPath $tree) { throw 'Unexpected existing temporary directory' }
$saved=@{}
try {
    foreach ($name in 'VIDEOENGINE_REGISTRY_DIR','VIDEOENGINE_PROGRAMS_DIR','VIDEOENGINE_DESKTOP_DIR') {
        $saved[$name]=[Environment]::GetEnvironmentVariable($name)
        [Environment]::SetEnvironmentVariable($name,(Join-Path $tree $name))
    }
    $registry=Get-VERegistryDirectory
    Assert-Delta ($registry -eq (Join-Path $tree 'VIDEOENGINE_REGISTRY_DIR')) 'private registry'
    [void][IO.Directory]::CreateDirectory($registry)
    $previous=Read-DeltaMedia $PreviousPackage $PreviousSha256 'before'
    $next=Read-DeltaMedia $Package $Sha256 'after'
    $channel=$previous.record.channel
    Assert-Delta ($channel -ceq $next.record.channel -and $previous.record.slot -cne $next.record.slot) 'distinct slots in one channel'
    $changes=@{}
    foreach ($section in 'outer','inner') {
        $names=@($previous.$section.Keys)+@($next.$section.Keys) | Sort-Object -Unique
        $changes[$section]=@($names | Where-Object { $previous.$section[$_] -cne $next.$section[$_] })
    }
    Assert-Delta ($previous.runtime -ceq $next.runtime) 'runtime baseline changed; run component regression'
    foreach ($key in 'installer/direct/origins.json','installer/direct/wheels.lock.json','installer/build_runtime.lock.json',
            'installer/runtime-inventory.json','installer/models.json','installer/ffmpeg-upstream.json','Setup.exe') {
        Assert-Delta ($previous.outer[$key] -and $previous.outer[$key] -ceq $next.outer[$key]) "$key requires additional regression"
    }
    $changedLocks=@($changes.inner | Where-Object { $_ -match '(^|/)(models\.json|.*\.lock\.json|ffmpeg-upstream\.json)$' })
    Assert-Delta (!$changedLocks.Count) "app dependency changes: $changedLocks"
    $otherChannel=Join-Path $registry $(if ($channel -eq 'preview') { 'stable.json' } else { 'preview.json' })
    [IO.File]::WriteAllText($otherChannel,'unrelated fixture')
    $otherHash=Get-VEFileHash $otherChannel
    $workspaceId=[guid]::NewGuid().ToString('n')
    [void][IO.Directory]::CreateDirectory($previous.record.workspace)
    Write-VEChannelJson (Join-Path $previous.record.workspace 'workspace-id.json') @{id=$workspaceId}
    $project=Join-Path $previous.record.workspace 'project.txt'
    [IO.File]::WriteAllText($project,'isolated project marker')
    $projectHash=Get-VEFileHash $project
    $script:shortcutCalls=0
    Set-DeltaEntry $previous $null
    Test-DeltaEntry $previous
    $pointer=Join-Path $registry ($channel+'.json')
    $activePath=Join-Path $InstallDirectory 'active.json'
    $activeHash=Get-VEFileHash $activePath
    $pointerHash=Get-VEFileHash $pointer
    # A real Windows sharing violation at the last rename must restore
    # active.json and the earlier launcher bytes together.
    $held=[IO.File]::Open($pointer,'Open','Read','Read')
    $blocked=$false
    try { Set-DeltaEntry $next $previous.record }
    catch {
        $reason=$_.Exception.GetBaseException()
        if ($reason -isnot [IO.IOException] -or ($reason.HResult -band 65535) -notin 32,33) { throw }
        $blocked=$true
    }
    finally { $held.Dispose() }
    Assert-Delta ($blocked -and $script:shortcutCalls -eq 2) 'commit blocked after staging'
    Assert-Delta ((Get-VEFileHash $activePath) -ceq $activeHash -and (Get-VEFileHash $pointer) -ceq $pointerHash) 'transaction rolled back byte-for-byte'
    Test-DeltaEntry $previous
    Set-DeltaEntry $next $previous.record
    Test-DeltaEntry $next
    Set-DeltaEntry $previous $next.record
    Test-DeltaEntry $previous
    $left=@(Get-ChildItem -LiteralPath $tree -Recurse -File | Where-Object { $_.Name -match '(-pending\.json|\.stage|\.prior|\.tmp|\.backup)$' })
    Assert-Delta (!$left.Count) 'no transaction debris'
    [ordered]@{
        passed=$true;checks=$script:checks;channel=$channel;previous=$previous.identity;target=$next.identity
        changed=$changes;runtime_plan_changed=($previous.outer['runtime-plan.json'] -cne $next.outer['runtime-plan.json'])
        launcher_changed=($previous.outer['installer/open.ps1'] -cne $next.outer['installer/open.ps1'])
        setup_core_changed=($previous.outer['installer/setup-core.ps1'] -cne $next.outer['installer/setup-core.ps1'])
        scope='Pinned ZIP comparison, fixture receipts and workspace, locked final commit, forward and reverse entry switch'
        excluded='Runtime acquisition, install, hardware, actual launch, user data and UI'
    } | ConvertTo-Json -Depth 5
} finally {
    foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name,$saved[$name]) }
    if ([IO.Directory]::Exists($tree)) {
        $item=Get-Item -LiteralPath $tree
        if ($item.Name -ne $leaf -or $item.Parent.FullName -ne $parent -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'Invalid cleanup path' }
        Remove-Item -LiteralPath $item.FullName -Recurse -Force
    }
}

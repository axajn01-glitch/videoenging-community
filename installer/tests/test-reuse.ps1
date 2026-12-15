# Tiny local fixtures only. No Setup.exe, network, user workspace or service is used.
$ErrorActionPreference='Stop'
$script:Utf8=[Text.UTF8Encoding]::new($false)
. (Join-Path $PSScriptRoot '../setup-core.ps1')
$parent=[IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\')
$name='ve-reuse-'+[guid]::NewGuid().ToString('n')
$dir=Join-Path $parent $name
$env:VIDEOENGINE_REGISTRY_DIR=Join-Path $dir 'registry'
$env:VIDEOENGINE_PROGRAMS_DIR=Join-Path $dir 'links'
$env:VIDEOENGINE_DESKTOP_DIR=Join-Path $dir 'desktop'
$InstallDirectory=Join-Path $dir 'install'
$ReleaseDirectory=Join-Path $dir 'media'
$SessionDirectory=Join-Path $dir 'session'
$script:checks=0
function Check-Reuse($ok,$label) {
    if (!$ok) { throw "Failed: $label" }
    $script:checks++
}
function Write-Fixture($path,$text) {
    [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($path))
    [IO.File]::WriteAllText($path,$text,$script:Utf8)
}
if ([IO.Directory]::Exists($dir)) { throw 'Existing fixture path' }
try {
    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $zipPath=Join-Path $dir 'tiny.zip'
    [void][IO.Directory]::CreateDirectory($dir)
    $z=[IO.Compression.ZipFile]::Open($zipPath,'Create')
    try {
        $entry=$z.CreateEntry('large.dll')
        $s=$entry.Open()
        try { $s.WriteByte(65) } finally { $s.Dispose() }
    } finally { $z.Dispose() }
    $runtime=@{role='runtime';file='runtime.zip';sha256=(Get-VEFileHash $zipPath);bytes=(Get-Item $zipPath).Length;expanded_bytes=1}
    $fixtureApp=Join-Path $dir 'fixture-app'
    Write-Fixture (Join-Path $fixtureApp 'videoengine/app.py') 'fixture'
    $appFile=Join-Path $ReleaseDirectory 'app.zip'
    [void][IO.Directory]::CreateDirectory($ReleaseDirectory)
    [IO.Compression.ZipFile]::CreateFromDirectory($fixtureApp,$appFile)
    $app=@{role='app';file='app.zip';sha256=(Get-VEFileHash $appFile);bytes=(Get-Item $appFile).Length;expanded_bytes=7}
    $manifest=@{schema=1;version='1.0';packages=@($app,$runtime)}
    $mediaFile=Join-Path $ReleaseDirectory 'manifest.json'
    Write-Fixture $mediaFile ($manifest|ConvertTo-Json -Depth 6)
    $old=Get-VERelease
    $proof=Join-Path $old.Slot 'selfcheck/verified.json'
    $clip=Join-Path $old.Slot 'selfcheck/shot.mp4'
    Write-Fixture $clip 'fixture-token'
    Write-Fixture $proof (@{state='passed';video_sha256=(Get-VEFileHash $clip)}|ConvertTo-Json)
    $active=@{slot=('versions/'+$old.Sha256.Substring(0,24));manifest=$old.Sha256;version='1.0'}
    $activeFile=Join-Path $InstallDirectory 'active.json'
    Write-Fixture $activeFile ($active|ConvertTo-Json)
    $receipt=@{manifest=$old.Sha256;root=$old.Slot;version='1.0';selfcheck=$proof;license_acceptance=@{accepted=$true;manifest=$old.Sha256}}
    Write-Fixture (Join-Path $old.Slot 'install-receipt.json') ($receipt|ConvertTo-Json)
    Write-Fixture (Join-Path $InstallDirectory 'VIDEOENGINE.exe') 'fixture'
    foreach ($p in @('installer/open.ps1','installer/channels.ps1')) {
        Write-Fixture (Join-Path $InstallDirectory $p) 'fixture'
        Write-Fixture (Join-Path $ReleaseDirectory $p) 'fixture'
    }
    foreach ($p in @('app/videoengine/app.py','state/service-ports.json','cache/h3-first-frame/runtime/venv/Scripts/python.exe')) {
        Write-Fixture (Join-Path $old.Slot $p) 'fixture'
    }
    Write-Fixture (Join-Path $ReleaseDirectory 'Setup.exe') 'mismatch'
    Check-Reuse (!(Get-VEInstalledEntry)) 'launcher mismatch'
    Write-Fixture (Join-Path $ReleaseDirectory 'Setup.exe') 'fixture'
    Check-Reuse ((Get-VEInstalledEntry).Manifest -eq $old.Sha256) 'same verified installation'
    $channels=Join-Path $InstallDirectory 'installer/channels.ps1'
    Write-Fixture $channels 'changed'
    Check-Reuse (!(Get-VEInstalledEntry)) 'changed entry script rejected'
    Write-Fixture $channels 'fixture'
    $source=Join-Path $old.App 'videoengine/app.py'
    Write-Fixture $source 'changed'
    Check-Reuse (!(Get-VEInstalledEntry)) 'same-size application change rejected'
    $blocked=$false
    try { Expand-VEPackage $old $app } catch { $blocked=$_.Exception.Message -match '未覆盖' }
    Check-Reuse ($blocked -and [IO.File]::ReadAllText($source) -ceq 'changed') 'existing slot left intact'
    Write-Fixture $source 'fixture'
    Write-Fixture $clip 'changed'
    Check-Reuse (!(Get-VEInstalledEntry)) 'invalid clip'
    Write-Fixture $clip 'fixture-token'
    $active.manifest=$old.Sha256.Substring(0,24)+('e'*40)
    Write-Fixture $activeFile ($active|ConvertTo-Json)
    Check-Reuse (!(Get-VEInstalledEntry)) 'manifest suffix mismatch'
    $active.manifest=$old.Sha256
    Write-Fixture $activeFile ($active|ConvertTo-Json)
    $manifest.version='2.0'
    Write-Fixture $mediaFile ($manifest|ConvertTo-Json -Depth 6)
    $new=Get-VERelease
    Check-Reuse (!(Get-VEInstalledEntry)) 'new version needs full install'
    $marker=Join-Path $old.Slot ('state/'+$runtime.sha256+'.ok')
    Check-Reuse (!(Get-VERuntimePeer $new $runtime)) 'unverified previous slot'
    Write-Fixture $marker $runtime.sha256
    Check-Reuse ((Get-VERuntimePeer $new $runtime) -eq $old.Cache) 'same runtime'
    Check-Reuse (!(Get-VERuntimePeer $old $runtime)) 'skip same slot'
    $stored=Join-Path $old.Slot ('packages/'+$runtime.sha256+'.zip')
    [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($stored))
    [IO.File]::Copy($zipPath,$stored)
    Check-Reuse ((Get-VEArchive $new $runtime) -eq $stored) 'reuse exact archive in place'
    Check-Reuse (![IO.Directory]::Exists((Join-Path $new.Slot 'packages'))) 'no second archive'
    $option=Join-Path $SessionDirectory 'options.json'
    Write-Fixture $option '{"upstream_only":true}'
    Check-Reuse (!(Find-VEArchiveCache $new $runtime) -and !(Get-VERuntimePeer $new $runtime)) 'upstream-only mode'
    Write-Fixture $option '{"upstream_only":false}'
    $bytes=[IO.File]::ReadAllBytes($stored)
    $bytes[0]=0
    [IO.File]::WriteAllBytes($stored,$bytes)
    Check-Reuse (!(Find-VEArchiveCache $new $runtime)) 'bad cached archive'
    $src=Join-Path $old.Cache 'large.dll'
    $out=Join-Path $dir 'shared.dll'
    $foreign=Join-Path $InstallDirectory 'versions-backup/large.dll'
    Write-Fixture $foreign 'A'
    Check-Reuse (!(Test-VEPrivateComponent $foreign)) 'exclude look-alike versions directory'
    $z=[IO.Compression.ZipFile]::OpenRead($zipPath)
    try {
        Write-Fixture $src 'B'
        Check-Reuse (!(New-VEVerifiedRuntimeLink $src $z.Entries[0] $out) -and ![IO.File]::Exists($out)) 'reject altered DLL'
        Write-Fixture $src 'A'
        $linked=New-VEVerifiedRuntimeLink $src $z.Entries[0] $out
        if ($linked) {
            Check-Reuse ([IO.File]::ReadAllText($out) -eq 'A') 'publish verified DLL'
            [IO.File]::Delete($out)
            Check-Reuse ([IO.File]::ReadAllText($src) -eq 'A') 'original retained'
        } else {
            Check-Reuse (![IO.File]::Exists($out)) 'safe fallback on restricted volume'
        }
        Check-Reuse (@([IO.Directory]::GetFiles($dir,'*.link-*')).Count -eq 0) 'no orphan link'
    } finally { $z.Dispose() }
    Write-Output "Reuse checks passed: $script:checks; link published: $linked"
} finally {
    $item=Get-Item -LiteralPath $dir
    if ($item.Name -ne $name -or $item.Parent.FullName -ne $parent -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'Unexpected fixture path' }
    Remove-Item -LiteralPath $item.FullName -Recurse -Force
}

# Isolated metadata and small text fixtures. Never run any fixture executable or use a real shortcut.
$ErrorActionPreference='Stop'
$script:Utf8=[Text.UTF8Encoding]::new($false)
. (Join-Path $PSScriptRoot '../setup-core.ps1')
$parent=[IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\')
$leaf='ve-activate-'+[guid]::NewGuid().ToString('n')
$tree=Join-Path $parent $leaf
if (Test-Path -LiteralPath $tree) { throw 'Unexpected fixture root' }
$script:checks=0
function Confirm-EntryResult($ok,$label) {
    if (!$ok) { throw "Failed: $label" }
    $script:checks++
}
function Set-EntryFixture($file,$text) {
    [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($file))
    [IO.File]::WriteAllText($file,$text,$script:Utf8)
}
function New-EntryFixture($root,$hash,$version,$previous) {
    $slot='versions/'+$hash.Substring(0,24)
    $workspace=if ($previous) {$previous.workspace} else {Join-Path $root 'workspace'}
    $rec=if ($previous) {$previous.recovery} else {Join-Path $root 'recovery'}
    $path=Join-Path $root $slot
    $item=[pscustomobject]@{channel='stable';root=$root;slot=$slot;manifest=$hash;version=$version;profile='test';gpu_uuid='gpu';workspace=$workspace;recovery=$rec}
    Set-EntryFixture (Join-Path $path 'install-receipt.json') (@{root=$path;manifest=$hash;version=$version}|ConvertTo-Json)
    return $item
}
$env:VIDEOENGINE_REGISTRY_DIR=Join-Path $tree 'registry'
$env:VIDEOENGINE_DESKTOP_DIR=Join-Path $tree 'desktop'
$env:VIDEOENGINE_PROGRAMS_DIR=Join-Path $tree 'programs'
$ReleaseDirectory=Join-Path $tree 'media'
$root=Join-Path $tree 'initial'
try {
    [void][IO.Directory]::CreateDirectory($env:VIDEOENGINE_REGISTRY_DIR)
    $old=New-EntryFixture $root ('a'*64) 'one' $null
    $new=New-EntryFixture $root ('b'*64) 'two' $old
    $activeFile=Join-Path $root 'active.json'
    $regFile=Join-Path $env:VIDEOENGINE_REGISTRY_DIR 'stable.json'
    $files=@('installer/open.ps1','installer/channels.ps1','VIDEOENGINE.exe')
    Set-EntryFixture $activeFile ($old|ConvertTo-Json)
    Set-EntryFixture $regFile ($old|ConvertTo-Json)
    foreach ($f in $files) { Set-EntryFixture (Join-Path $root $f) ('old-'+$f) }
    $oldBytes=Get-VEFileHash $activeFile
    Assert-VEUnchangedEntry $old (Find-VEPreviousRelease $root stable)
    foreach ($case in @('changed','replaced','missing','appeared')) {
        $other=$old.PSObject.Copy()
        $other.workspace=Join-Path $tree 'other'
        $blocked=$false
        try {
            switch ($case) {
                'changed' { Assert-VEUnchangedEntry $old $other }
                'replaced' { Assert-VEUnchangedEntry $old $new }
                'missing' { Assert-VEUnchangedEntry $old $null }
                'appeared' { Assert-VEUnchangedEntry $null $new }
            }
        } catch { $blocked=$_.Exception.Message -match '工作区' }
        Confirm-EntryResult $blocked $case
    }
    $selected=Join-Path $old.recovery 'active.json'
    $restored=Join-Path $tree 'restored'
    Set-EntryFixture $selected (@{home=$restored;id=('a'*32)}|ConvertTo-Json)
    $initialIdentity=Get-VEWorkspaceIdentity $old
    Assert-VEUnchangedEntry $old $old $initialIdentity
    foreach ($variant in @(@{home=$old.workspace;id=('a'*32)},@{home=$restored;id=('b'*32)})) {
        Set-EntryFixture $selected ($variant|ConvertTo-Json)
        $blocked=$false
        try { Assert-VEUnchangedEntry $old $old $initialIdentity } catch { $blocked=$_.Exception.Message -match '工作区' }
        Confirm-EntryResult $blocked 'restore location or identity changed during install'
    }
    [IO.File]::Delete($selected)
    $blocked=$false
    try { Publish-VEInstalledEntry $new $new $old } catch { $blocked=$true }
    Confirm-EntryResult $blocked 'missing installer fails before replace'
    foreach ($f in $files) {
        Confirm-EntryResult ([IO.File]::ReadAllText((Join-Path $root $f)) -ceq ('old-'+$f)) "preflight keeps $f"
    }
    Set-EntryFixture (Join-Path $ReleaseDirectory 'Setup.exe') 'new-launcher'
    $script:injectFailure=$true
    function Set-VEReleaseShortcuts($Release,$Prior,$Before) {
        $path=Join-Path $env:VIDEOENGINE_PROGRAMS_DIR 'fake-link.txt'
        $Before[$path]=if ([IO.File]::Exists($path)) { ,[IO.File]::ReadAllBytes($path) } else { $null }
        Set-EntryFixture $path $Release.root
        if ($script:injectFailure) { throw 'fixture fault after link' }
    }
    $link=Join-Path $env:VIDEOENGINE_PROGRAMS_DIR 'fake-link.txt'
    Set-EntryFixture $link 'previous'
    $blocked=$false
    try { Publish-VEInstalledEntry $new $new $old } catch { $blocked=$_.Exception.Message -eq 'fixture fault after link' }
    Confirm-EntryResult $blocked 'failure at activation'
    foreach ($f in $files) {
        Confirm-EntryResult ([IO.File]::ReadAllText((Join-Path $root $f)) -ceq ('old-'+$f)) "restored $f"
    }
    Confirm-EntryResult ((Get-VEFileHash $activeFile) -ceq $oldBytes) 'original activation bytes'
    Confirm-EntryResult ((Read-VEChannelRelease 'stable').manifest -ceq $old.manifest) 'old channel'
    Confirm-EntryResult ([IO.File]::ReadAllText($link) -ceq 'previous') 'original link'
    $restore=(Get-Command Restore-VEEntryFile).ScriptBlock
    function Restore-VEEntryFile($Path,$Original) {
        if ($Path -eq $activeFile) { throw 'fixture locked activation' }
        & $restore $Path $Original
    }
    try {
        $blocked=$false
        try { Publish-VEActivation $new $new $old } catch { $blocked=$_.Exception.Message -match 'fixture locked activation' }
        Confirm-EntryResult $blocked 'secondary rollback failure reported'
        Confirm-EntryResult ([IO.File]::ReadAllText($link) -ceq 'previous') 'secondary failure did not skip remaining entry'
        $pending=Join-Path $env:VIDEOENGINE_REGISTRY_DIR 'stable-pending.json'
        Confirm-EntryResult ([IO.File]::Exists($pending)) 'journal retained on activation rollback failure'
        Confirm-EntryResult ((Resolve-VEDailyRelease $root stable).manifest -ceq $old.manifest) 'earlier receipt selectable after interrupted rollback'
        Set-EntryFixture $activeFile ($old|ConvertTo-Json)
        [IO.File]::Delete($pending)
    } finally { Set-Item Function:\Restore-VEEntryFile -Value $restore }
    $second=Join-Path $tree 'second'
    $cross=New-EntryFixture $second ('c'*64) 'three' $old
    $blocked=$false
    try { Publish-VEInstalledEntry $cross $cross $old } catch { $blocked=$_.Exception.Message -eq 'fixture fault after link' }
    Confirm-EntryResult $blocked 'failed cross-root commit'
    foreach ($f in $files+@('active.json')) {
        Confirm-EntryResult (![IO.File]::Exists((Join-Path $second $f))) "no new entry $f"
    }
    $script:injectFailure=$false
    Publish-VEInstalledEntry $new $new $old
    Confirm-EntryResult ((Find-VEPreviousRelease $root 'stable').manifest -ceq $new.manifest) 'new release selectable'
    Confirm-EntryResult ([IO.File]::ReadAllText((Join-Path $root 'VIDEOENGINE.exe')) -ceq 'new-launcher') 'launcher verified'
    Publish-VEInstalledEntry $cross $cross $new
    $selected=Read-VEActivation $second 'stable'
    Confirm-EntryResult ($selected.workspace -eq $old.workspace -and $selected.recovery -eq $old.recovery) 'cross-root fallback'
    Confirm-EntryResult ((Find-VEPreviousRelease $second 'stable').root -eq $second) 'cross-root committed'
    Confirm-EntryResult (@(Get-ChildItem -LiteralPath $tree -Recurse -File | Where-Object {$_.Extension -in '.prior','.stage','.tmp','.backup'}).Count -eq 0) 'no duplicate entry files'
    Write-Output "Entry activation checks passed: $script:checks"
} finally {
    $fixture=Get-Item -LiteralPath $tree -ErrorAction Stop
    if ($fixture.Name -ne $leaf -or $fixture.Parent.FullName -ne $parent -or ($fixture.Attributes -band [IO.FileAttributes]::ReparsePoint)) {throw 'Invalid fixture path'}
    Remove-Item -LiteralPath $fixture.FullName -Recurse -Force
}

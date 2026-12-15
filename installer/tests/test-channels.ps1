# Only tiny scratch records, private links and mocked service responses.
# No installation, service, model or external request.
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot '../channels.ps1')
$parent=[IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\')
$leaf='ve-channels-'+[guid]::NewGuid().ToString('n')
$dir=Join-Path $parent $leaf
$script:checks=0
function Assert-ChannelTest($Ok,$Label) {
    if (!$Ok) { throw "Failed: $Label" }
    $script:checks++
}
function Assert-ChannelBlocked($Action,$Pattern) {
    $reason=$null
    try { &$Action | Out-Null } catch { $reason=$_.Exception.Message }
    Assert-ChannelTest ($reason -and $reason -match $Pattern) "Expected $Pattern, got $reason"
}
function New-ChannelFixture($Root,$Digit,$Channel='stable',$Original=$null) {
    $slot='versions/'+($Digit*24)
    $target=Join-Path $Root $slot
    [void][IO.Directory]::CreateDirectory($target)
    $work=Join-Path $Root 'workspace'
    $recovery=Join-Path $Root 'recovery'
    if ($Original) { $work=$Original.workspace; $recovery=$Original.recovery }
    $release=[pscustomobject]@{manifest=($Digit*64);version="v$Digit";root=$Root;channel=$Channel;slot=$slot;
        workspace=$work;recovery=$recovery;gpu_uuid='GPU-fixture';profile='default'}
    Write-VEChannelJson (Join-Path $target 'install-receipt.json') @{root=$target;manifest=$release.manifest;version=$release.version}
    [IO.File]::WriteAllText((Join-Path $Root 'VIDEOENGINE.exe'),'token')
    return $release
}
function Invoke-WebRequest($Uri,$Method,$ContentType,$Body,$TimeoutSec,$MaximumRedirection,[switch]$UseBasicParsing) {
    if ($Uri -notmatch '^http://127\.0\.0\.1:294[12]/api/release(/retire)?$' -or $MaximumRedirection -ne 0) {throw 'Unexpected request'}
    if ($Method -eq 'Post') {
        if ($script:busy) { throw 'busy' }
        $script:lastTransfer=[Text.Encoding]::UTF8.GetString($Body)|ConvertFrom-Json
        $answer=$script:transfer
    } else { $answer=$script:status }
    return [pscustomobject]@{StatusCode=200;Content=($answer|ConvertTo-Json -Depth 5)}
}
if ([IO.Directory]::Exists($dir)) {throw 'Existing fixture path'}
$env:VIDEOENGINE_REGISTRY_DIR=Join-Path $dir 'registry'
$env:VIDEOENGINE_PROGRAMS_DIR=Join-Path $dir 'programs'
$env:VIDEOENGINE_DESKTOP_DIR=Join-Path $dir 'desktop'
$stableFile=Join-Path $env:VIDEOENGINE_REGISTRY_DIR 'stable.json'
$runningFile=Join-Path $env:VIDEOENGINE_REGISTRY_DIR 'running-stable.json'
$base=Join-Path $dir 'v1'
$stableLink=Join-Path $env:VIDEOENGINE_PROGRAMS_DIR 'VIDEOENGINE.lnk'
$previewLink=Join-Path $env:VIDEOENGINE_PROGRAMS_DIR 'VIDEOENGINE 测试版.lnk'
$shell=New-Object -ComObject WScript.Shell
try {
    foreach ($folder in @($env:VIDEOENGINE_REGISTRY_DIR,$env:VIDEOENGINE_PROGRAMS_DIR,$env:VIDEOENGINE_DESKTOP_DIR)) {
        [void][IO.Directory]::CreateDirectory($folder)
    }
    foreach ($file in @('channels.ps1','open.ps1')) {
        $tokens=$errors=$null
        [void][Management.Automation.Language.Parser]::ParseFile((Join-Path $PSScriptRoot "../$file"),[ref]$tokens,[ref]$errors)
        Assert-ChannelTest ($errors.Count -eq 0) "PowerShell parses $file"
    }
    $old=New-ChannelFixture $base 'a'
    $active=Join-Path $base 'active.json'
    Write-VEChannelJson $active $old
    $daily=Resolve-VEDailyRelease $base 'stable'
    Assert-ChannelTest ((Read-VEChannelRelease 'stable').manifest -ceq $old.manifest) 'restore missing registry'
    Assert-ChannelTest ($daily.workspace -eq $old.workspace) 'original workspace'
    $wrong=$old.PSObject.Copy()
    $wrong.manifest=('a'*24)+('b'*40)
    Assert-ChannelBlocked { Assert-VEChannelBinding $wrong } '不一致'
    $wrong=$old.PSObject.Copy()
    $wrong.workspace=Join-Path $base 'empty'
    Assert-ChannelBlocked { Assert-VEChannelBinding $wrong } '工作区'
    $wrong=$old.PSObject.Copy()
    $wrong.gpu_uuid='GPU-other'
    Assert-ChannelBlocked { Assert-VEChannelBinding $wrong } '硬件'
    $new=New-ChannelFixture $base 'b'
    Write-VEChannelJson $active $new
    Assert-ChannelBlocked { Resolve-VEDailyRelease $base 'stable' } '不一致'
    $pending=Join-Path $env:VIDEOENGINE_REGISTRY_DIR 'stable-pending.json'
    Write-VEChannelJson $pending @{previous=$old.manifest;next=$new.manifest;root=$base}
    Assert-ChannelTest ((Resolve-VEDailyRelease $base 'stable').manifest -ceq $old.manifest) 'interruption before registry commit'
    Write-VEChannelJson $active $old
    [IO.File]::Delete($pending)

    $restored=Join-Path $dir 'restored'
    [void][IO.Directory]::CreateDirectory($old.recovery)
    $selection=Join-Path $old.recovery 'active.json'
    $wid='c'*32
    Write-VEChannelJson $selection @{home=$restored;id=$wid}
    Assert-ChannelTest ((Get-VEWorkspaceIdentity $old).path -eq $restored) 'honor restored workspace'
    $me=Get-Process -Id $PID
    $r=@{process=$PID;started=$me.StartTime.ToUniversalTime().Ticks.ToString();port=2941;version=$old.version;channel='stable';manifest=$old.manifest}
    $script:status=@{managed=$true;running=@{channel='stable';manifest=$old.manifest;version=$old.version};current=$true;retired=$false;workspace=$restored;workspace_id=$wid}
    $state=Join-Path $base 'server.json'
    Write-VEChannelJson $state $r
    Write-VEChannelJson $runningFile $r
    $script:status.managed=$false
    Assert-ChannelBlocked { Get-VEChannelService $old } '无法核对身份'
    $script:status.managed=$true
    $live=Get-VEChannelService $old
    Assert-ChannelBlocked { Request-VEReleaseHandoff $live $new } '无法确认空闲'
    Assert-ChannelTest ((Request-VEReleaseHandoff $live $old) -eq 'reuse') 'double-click reuses restored project'
    Assert-ChannelBlocked { Assert-VEUpgradeHandoff $old $new.manifest } '无法确认空闲'
    $script:status.busy='false'
    Assert-ChannelBlocked { Assert-VEUpgradeHandoff $old $new.manifest } '无法确认空闲'
    $script:status.busy=$true
    Assert-ChannelBlocked { Assert-VEUpgradeHandoff $old $new.manifest } '仍有任务'
    Assert-ChannelBlocked { Assert-VEUpgradeHandoff $old $old.manifest } '仍有任务'
    Assert-ChannelTest ((Request-VEReleaseHandoff (Get-VEChannelService $old) $old) -eq 'reuse') 'reopen while busy'
    $script:status.busy=$false
    Assert-ChannelTest ($null -eq (Assert-VEUpgradeHandoff $old $new.manifest)) 'upgrade while idle'
    Assert-ChannelBlocked { Assert-VEUpgradeHandoff $old $old.manifest } '仍在运行'
    $script:status.workspace=$old.workspace
    Assert-ChannelBlocked { Get-VEChannelService $old } '其他工作区'
    $script:status.workspace=$restored
    $script:status.workspace_id='d'*32
    Assert-ChannelBlocked { Get-VEChannelService $old } '其他工作区'
    $script:status.workspace_id=$wid
    $script:status.running.channel='preview'
    Assert-ChannelBlocked { Get-VEChannelService $old } '启动记录'
    $script:status.running.channel='stable'
    $script:status.current=$false
    Assert-ChannelBlocked { Request-VEReleaseHandoff (Get-VEChannelService $old) $old } '重复启动'
    $live=Get-VEChannelService $old
    $script:busy=$true
    Assert-ChannelBlocked { Request-VEReleaseHandoff $live $new } 'busy'
    $script:busy=$false
    $script:transfer=@{retired=$false;workspace_id=$wid}
    Assert-ChannelBlocked { Request-VEReleaseHandoff $live $new } '回执无效'
    $script:transfer=@{retired=$true;workspace_id='f'*32}
    Assert-ChannelBlocked { Request-VEReleaseHandoff $live $new } '回执无效'
    $script:transfer.workspace_id=$wid
    Assert-ChannelTest ((Request-VEReleaseHandoff $live $new) -eq 'handed-off' -and
        $script:lastTransfer.target -ceq $new.manifest -and $script:lastTransfer.workspace -eq $old.workspace) 'handoff uses original requested workspace'
    $script:status.retired=$true
    Assert-ChannelTest (!(Get-VEChannelService $old)) 'retired service has yielded'
    $script:status.retired=$false
    $r.manifest='e'*64
    Write-VEChannelJson $state $r
    Assert-ChannelBlocked { Get-VEChannelService $old } '两份启动记录'
    $r.manifest=$old.manifest
    $r.port=2942
    Write-VEChannelJson $state $r
    Assert-ChannelBlocked { Get-VEChannelService $old } '多个同渠道'
    [IO.File]::Delete($state)
    [IO.File]::Delete($runningFile)
    [IO.File]::Delete($selection)
    $mark=Join-Path $old.workspace 'workspace-id.json'
    [void][IO.Directory]::CreateDirectory($old.workspace)
    Write-VEChannelJson $mark @{id=$wid}
    Assert-ChannelTest ((Get-VEWorkspaceIdentity $old).id -ceq $wid) 'match marker without recovery selection'
    Assert-ChannelBlocked { Assert-VEServiceWorkspace ([pscustomobject]@{channel='stable';workspace=$old.workspace;id=('f'*32)}) $old } '其他工作区'
    [IO.File]::Delete($mark)
    $old | Add-Member -NotePropertyName initialized -NotePropertyValue $true
    Assert-ChannelBlocked { Get-VEWorkspaceIdentity $old } '空工作区'
    Write-VEChannelJson $selection @{home=$restored;id=$wid}

    $moved=New-ChannelFixture (Join-Path $dir 'moved') 'c' 'stable' $old
    Publish-VEActivation $moved $moved $old
    Assert-ChannelTest ((Resolve-VEDailyRelease $base 'stable').root -eq $moved.root) 'launch across roots'
    Assert-ChannelTest ((Read-VEActivation $moved.root 'stable').recovery -eq $old.recovery) 'retain recovery location'
    $preview=New-ChannelFixture (Join-Path $dir 'preview') 'd' 'preview'
    Publish-VEActivation $preview $preview $null
    Assert-ChannelTest ($shell.CreateShortcut($stableLink).TargetPath -eq (Join-Path $moved.root 'VIDEOENGINE.exe')) 'stable link isolated'
    Assert-ChannelTest ($shell.CreateShortcut($previewLink).TargetPath -eq (Join-Path $preview.root 'VIDEOENGINE.exe')) 'preview link isolated'
    [IO.File]::Delete($stableFile)
    Assert-ChannelTest ((Resolve-VEDailyRelease $moved.root 'stable').workspace -eq $old.workspace) 'restore across roots'
    [IO.File]::Delete($stableFile)
    $desktopLink=Join-Path $env:VIDEOENGINE_DESKTOP_DIR 'VIDEOENGINE.lnk'
    $desk=$shell.CreateShortcut($desktopLink)
    $desk.TargetPath=Join-Path $base 'VIDEOENGINE.exe'
    $desk.Save()
    Assert-ChannelBlocked { Find-VEPreviousRelease $moved.root 'stable' } '不同的安装位置'
    [IO.File]::Delete($desktopLink)
    $other=New-ChannelFixture (Join-Path $dir 'independent') 'e'
    Write-VEChannelJson (Join-Path $other.root 'active.json') $other
    Assert-ChannelBlocked { Find-VEPreviousRelease $other.root 'stable' } '不同工作区'
    $link=$shell.CreateShortcut($stableLink)
    $link.TargetPath=Join-Path $dir 'offline\VIDEOENGINE.exe'
    $link.Save()
    Assert-ChannelBlocked { Find-VEPreviousRelease $base 'stable' } '不可用'
    Assert-ChannelTest (!(Test-VERecord $stableFile)) 'no registry after conflict'
    Write-VEChannelJson $stableFile $moved
    function Set-VEReleaseShortcuts($Release,$Prior,$Before) {
        throw 'fixture switch failure'
    }
    $next=New-ChannelFixture $moved.root 'f' 'stable' $moved
    Assert-ChannelBlocked { Publish-VEActivation $next $next $moved } 'fixture switch failure'
    Assert-ChannelTest ((Resolve-VEDailyRelease $moved.root 'stable').manifest -ceq $moved.manifest) 'failed publication restored prior'
    Assert-ChannelTest (!(Test-VERecord $pending)) 'transaction marker retired'
    Write-Output "Channel checks passed: $script:checks"
} finally {
    $item=Get-Item -LiteralPath $dir
    if ($item.Name -ne $leaf -or $item.Parent.FullName -ne $parent -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {throw 'Unexpected fixture path'}
    Remove-Item -LiteralPath $item.FullName -Recurse -Force
}

#requires -Version 5.1
# Actual STA WinForms. Only feed, file selection, installed identity and child
# process boundaries are simulated. No external requests or production paths.
$ErrorActionPreference='Stop'
$script:Utf8=[Text.UTF8Encoding]::new($false)
$installer=(Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../..')).Path
. (Join-Path $installer 'setup-core.ps1')
. (Join-Path $installer 'setup-ui.ps1')
. (Join-Path $installer 'launcher/Shell.ps1')
Add-Type -AssemblyName System.Windows.Forms,System.Drawing
[Windows.Forms.Application]::EnableVisualStyles()
$parent=[IO.Path]::GetTempPath().TrimEnd('\')
$fixture=Join-Path $parent ('ve-shell-'+[guid]::NewGuid().ToString('n'))
$ReleaseDirectory=Join-Path $fixture 'fixture'
$InstallDirectory=Join-Path $fixture '中文 安装'
$SessionDirectory=Join-Path $fixture 'logs'
[void][IO.Directory]::CreateDirectory($SessionDirectory)
$script:LauncherVersion='1.0.0'
$script:ImportPath=''
$script:Installed=$null
$script:RestartLauncher=$false
$script:AutoRefresh=$false
$script:RestoreUpstream=$false
$script:workers=0
$script:Feed=[pscustomobject]@{State='current';Message='fixture';Attempts=0;Revision='direct.11';Done=0;Total=0;NextVersion='1.6.6-rc.23 · direct.12'}
$script:Feed|Add-Member ScriptMethod Check { $this.State='checking' }
$script:Feed|Add-Member ScriptMethod Download { $this.Attempts++; $this.State='downloading' }
$script:Feed|Add-Member ScriptMethod Cancel { $this.State='offline' }
$script:checks=0
function Confirm($value,$description) {
    if (!$value) { throw $description }
    $script:checks++
}
function Get-VERelease {
    @{Manifest=@{version='1.6.6-rc.23';delivery_revision='direct.11';channel='preview';packages=@(@{format='direct-v1'})}}
}
function Get-VELauncherInstalled { $script:expectedEntry }
function Set-VELauncherImportPath([string]$Path) { $script:ImportPath=$Path }
function Save-VELauncherSelection([string]$Destination) { $script:saved=$Destination }
function Start-Process($FilePath,$ArgumentList,$WindowStyle,[switch]$PassThru) {
    $script:lastInvocation=$FilePath
    if ($PassThru) {
        $script:workers++
        $child=[pscustomobject]@{Handle=1;HasExited=$false;ExitCode=1}
        $child|Add-Member ScriptMethod Dispose {}
        return $child
    }
}
function End-Probe($Ui) {
    $Ui.Timer.Stop()
    $Ui.Worker=$null
    $Ui.Browse.Enabled=$Ui.Upstream.Enabled=$Ui.Recheck.Enabled=$true
    Set-VEPlanView $Ui $script:plan
    Update-VELauncherShell
}
function Test-VECanvas($Ui) {
    $side=$Ui.Launcher
    $form=$Ui.Form
    Confirm ($Ui.Path.FindForm() -eq $form -and $form.AcceptButton -eq $Ui.Button) 'Reparenting changed form/accept semantics'
    Confirm ($form.ClientSize -eq $side.Client) 'Unexpected client clipping'
    Confirm ($side.Pane.Left-$side.Panel.Left -eq 260) 'Sidebar overlap'
    if ($form.ClientSize.Width -ge 1000 -and $form.ClientSize.Height -ge 632) {
        Confirm (!$side.Viewport.VerticalScroll.Visible -and !$side.Viewport.HorizontalScroll.Visible) 'Extra scroll bars'
    }
    foreach ($control in $side.Pane.Controls) {
        if ($control.Visible -and !$side.Pane.ClientRectangle.Contains($control.Bounds)) { throw ('Clipping '+$control.Text) }
    }
}
function Test-VEShellInput($u) {
    $side=$u.Launcher
    Confirm ($u.Phase -eq 'Inspect' -and $u.Worker -and !$u.Consent.Checked) 'No initial preflight'
    End-Probe $u
    Test-VECanvas $u
    Confirm (!$u.Button.Enabled -and !$u.Consent.Enabled) 'Consent bypassed'
    $script:plan.Ready=$false
    $script:plan.Issues=@('GPU 0 fixture：当前可用独立显存不足 3 GiB，请关闭占用显卡的应用并重新检测。')
    Set-VEPlanView $u $script:plan
    Update-VELauncherShell
    Confirm ($u.State.Text -eq '显存正忙，请先关闭占用显卡的应用，再重新检查。' -and !$u.Button.Enabled) 'Busy GPU action'
    $script:plan.Issues=@('标准模式需要支持 CUDA 13.0 的 NVIDIA 驱动。')
    Set-VEPlanView $u $script:plan
    Update-VELauncherShell
    Confirm ($u.State.Text -notmatch '显存正忙' -and !$u.Button.Enabled) 'Unrelated GPU error'
    $script:plan.Issues=@()
    $script:plan.Ready=$true
    Set-VEPlanView $u $script:plan
    $u.Viewer.Opacity=0
    $u.Details.PerformClick()
    Confirm ($u.Viewer.Visible -and $u.Log.Text.Contains('待联网下载')) 'Details'
    $u.Viewer.Close()
    $side.Updates.PerformClick()
    Update-VELauncherShell
    Confirm ($script:Feed.State -eq 'checking' -and $side.Updates.Text -eq '停止检查') 'Feed check'
    $side.Updates.PerformClick()
    Update-VELauncherShell
    Confirm ($script:Feed.State -eq 'offline' -and $u.Browse.Enabled) 'Offline must allow local use'
    $script:Feed.State='available'
    Update-VELauncherShell
    $side.Updates.PerformClick()
    $script:Feed.Done=1024
    $script:Feed.Total=4096
    Update-VELauncherShell
    Confirm ($script:Feed.State -eq 'downloading' -and $side.FeedInfo.Text.Contains((Format-VEAmount 1024)+' / '+(Format-VEAmount 4096))) 'Download counter'
    $side.Updates.PerformClick()
    $u.Territory.SelectedIndex=2
    $u.Consent.Checked=$true
    Set-VESideSource $fixture
    Confirm ($script:ImportPath -eq $fixture -and $u.Worker -and !$u.Consent.Checked -and !$u.Button.Enabled) 'Source change must inspect and reset consent'
    End-Probe $u
    Confirm ($side.Forget.Visible -and $side.SourceInfo.Text.Contains('fixture summary')) 'Import summary'
    $u.Upstream.Checked=$true
    End-Probe $u
    Confirm (!$side.Choose.Enabled -and $side.SourceInfo.Text.Contains('仅从上游')) 'Upstream override'
    Set-VESideSource ''
    Confirm (!$script:ImportPath -and $u.Worker) 'Clear import source'
    End-Probe $u
    $script:expectedEntry=$script:Installed=[pscustomobject]@{Version='1.6.6-rc.23';Revision='direct.7';Launcher=(Join-Path $InstallDirectory 'VIDEOENGINE.exe')}
    Update-VELauncherShell
    $side.Quick.PerformClick()
    Confirm ($script:lastInvocation -eq $script:expectedEntry.Launcher) 'Quick start verified launcher only'
    $script:lastInvocation=''
    $script:expectedEntry=$null
    $side.Quick.PerformClick()
    Confirm (!$script:lastInvocation -and !$script:Installed) 'Stale launcher identity'
    $u.Territory.SelectedIndex=2
    $u.Consent.Checked=$true
    $u.Button.PerformClick()
    $u.Timer.Stop()
    $script:Feed.State='ready'
    Update-VELauncherShell
    Test-VECanvas $u
    Confirm ($u.Worker -and $u.Pause.Visible -and !$side.Choose.Enabled -and !$side.Updates.Enabled) 'Running controls'
    $u.Pause.PerformClick()
    [IO.File]::WriteAllText((Join-Path $u.Session 'error.txt'),'安装已暂停。',$script:Utf8)
    $u.Worker.HasExited=$true
    Update-VEWorker
    Update-VELauncherShell
    Invoke-VESideUpdate
    Confirm ($u.Paused -and !$script:RestartLauncher -and !$side.Choose.Enabled) 'Cannot replace paused task'
    $u.Pause.PerformClick()
    $u.Timer.Stop()
    Confirm ($u.Worker -and !$u.Paused) 'Resume'
    $u.Worker.HasExited=$true
    Update-VEWorker
    Update-VELauncherShell
    Test-VECanvas $u
    Confirm ($u.Browse.Visible -and $u.Recheck.Enabled -and $side.Updates.Text -eq '使用新版') 'Recovery layout'
    $side.Updates.PerformClick()
    Confirm ($script:RestartLauncher -and $script:saved -eq $InstallDirectory) 'Restart with active selection'
}
function Test-VEAutomaticFeed($u) {
    $feed=$script:Feed
    $side=$u.Launcher
    Confirm ($u.Upstream.Checked -and $script:workers -eq 1 -and (Read-VEJson (Join-Path $u.Session 'options.json')).upstream_only) 'Restore upstream without extra Inspect'
    End-Probe $u
    Confirm (!$u.Button.Enabled -and !$u.Territory.Enabled -and $u.State.Text.Contains('正在检查新版')) 'Gate pending check'
    $side.Updates.PerformClick()
    Update-VELauncherShell
    Confirm (!$script:AutoRefresh -and $u.Territory.Enabled -and $u.Button.Text -eq '安装本地版') 'Stop check offers explicit local media'
    $side.Updates.PerformClick()
    Update-VELauncherShell
    Confirm ($script:AutoRefresh -and !$u.Territory.Enabled) 'Retry re-enables automatic check'
    $feed.State='current'
    Update-VELauncherShell
    Confirm ($u.Territory.Enabled -and $u.Button.Text -eq '立即安装') 'Current media released from gate'
    $u.Territory.SelectedIndex=2
    $u.Consent.Checked=$true
    $feed.State='available'
    Update-VELauncherShell
    Update-VELauncherShell
    Confirm ($feed.State -eq 'downloading' -and !$u.Consent.Checked -and !$u.Button.Enabled -and $feed.Attempts -eq 1) 'New package downloads once, stale consent cleared'
    $side.Updates.PerformClick()
    $feed.State='available'
    Update-VELauncherShell
    Update-VELauncherShell
    Confirm (!$script:AutoRefresh -and $feed.Attempts -eq 1 -and $u.Button.Text -eq '安装本地版') 'Automatic acquisition does not undo cancellation'
    $side.Updates.PerformClick()
    Update-VELauncherShell
    Confirm ($feed.State -eq 'downloading' -and $feed.Attempts -eq 2) 'Manual retry after cancel'
    $feed.State='failed'
    Update-VELauncherShell
    Confirm (!$u.Button.Enabled -and $side.Updates.Text -eq '重试获取新版' -and $u.State.Text.Contains('本地安装包 direct.11')) 'Failure identifies local revision'
    $side.Updates.PerformClick()
    Update-VELauncherShell
    $script:plan.InstallAction='Launch'
    $script:plan.ExistingLauncher=Join-Path $InstallDirectory 'VIDEOENGINE.exe'
    Set-VEPlanView $u $script:plan
    Update-VELauncherShell
    Confirm ($u.Button.Enabled -and $u.Button.Text -eq '启动软件') 'Existing launch available while checking'
    $script:plan.InstallAction='Install'
    $u.Recheck.PerformClick()
    $feed.State='ready'
    Update-VELauncherShell
    Confirm (!$script:RestartLauncher -and [IO.File]::Exists((Join-Path $u.Session 'pause.requested'))) 'Ready package stops old inspection safely'
    $side.Updates.PerformClick()
    End-Probe $u
    Confirm (!$script:RestartLauncher -and !$script:AutoRefresh -and $u.Worker -and $u.Phase -eq 'Inspect') 'Cancel switch re-inspects old media'
    End-Probe $u
    $script:AutoRefresh=$true
    $u.Paused=$true
    Update-VELauncherShell
    Confirm (!$script:RestartLauncher -and !$side.Updates.Enabled) 'Never automatically replace a paused task'
    $u.Paused=$false
    $u.Result=@{Ready=$true}
    Update-VELauncherShell
    Confirm (!$script:RestartLauncher) 'Never close a successful installation automatically'
    $u.Result=$null
    Update-VELauncherShell
    Confirm ($script:RestartLauncher -and $script:saved -eq $InstallDirectory) 'Switch once with preserved destination'
}
$script:plan=[pscustomobject]@{ExistingLauncher='';Ready=$true;Issues=@();InstallAction='Install';Channel='preview';ManifestHash='test';Version='test';DirectPlan='fixture';
    DirectNotice='fixture';Licenses=@(@{sha256='test1'},@{sha256='test2'});WorkingReserveBytes=2GB;ImportSummary=@{Summary='fixture summary'}}
$script:observer=New-Object Windows.Forms.Timer
$script:observer.Interval=150
$script:observer.Add_Tick({
    $script:observer.Stop()
    $u=$script:VeUi
    $u.Form.Opacity=0
    try { if ($script:secondPass) { Test-VEAutomaticFeed $u } else { Test-VEShellInput $u } }
    catch { $script:failure=$_.Exception.Message+' '+$_.ScriptStackTrace }
    finally { $u.Worker=$null; $u.Form.Close() }
})
try {
    $script:observer.Start()
    Show-VELauncherShell
    if ($script:failure) { throw $script:failure }
    Confirm $script:RestartLauncher 'Early close'
    $script:secondPass=$true
    $script:AutoRefresh=$true
    $script:RestoreUpstream=$true
    $script:RestartLauncher=$false
    $script:workers=0
    $script:saved=''
    $script:Feed.State='checking'
    $script:Feed.Attempts=0
    $script:observer.Start()
    Show-VELauncherShell
    if ($script:failure) { throw $script:failure }
    Confirm $script:RestartLauncher 'No automatic handoff'
    $script:AutoRefresh=$false
    $script:RestartLauncher=$false
    $small=New-VESetupWindow
    $u=$script:VeUi
    try {
        Add-VELauncherShell $u ([Drawing.Size]::new(980,570))
        $small.Opacity=0
        $small.Show()
        Test-VECanvas $u
        Confirm ($u.Launcher.Viewport.VerticalScroll.Visible -and $u.Launcher.Viewport.HorizontalScroll.Visible) 'Small screen viewport'
        Set-VELayout $u $true
        Test-VECanvas $u
        $view=$u.Launcher.Viewport
        $view.ScrollControlIntoView($u.Pause)
        $point=$view.PointToClient($u.Pause.PointToScreen([Drawing.Point]::new(130,36)))
        Confirm ($view.ClientRectangle.Contains($point)) 'Small screen button not reachable'
        Set-VELayout $u $false
        Test-VECanvas $u
    } finally {
        $u.Launcher.Timer.Dispose(); $u.Launcher.Art.Image.Dispose(); $u.Launcher.Tips.Dispose()
        $u.Timer.Dispose(); $u.Motion.Dispose(); $u.Viewer.Dispose(); $small.Dispose()
        foreach ($font in $u.Fonts.Values) { $font.Dispose() }
    }
    Write-Output "Launcher shell checks passed: $script:checks"
} finally {
    $script:observer.Dispose()
    if ([IO.Path]::GetDirectoryName($fixture) -eq $parent -and [IO.Path]::GetFileName($fixture) -cmatch '^ve-shell-[a-f0-9]{32}$' -and
        (Resolve-Path -LiteralPath $fixture).Path -eq $fixture) { Remove-Item -LiteralPath $fixture -Recurse -Force }
}

param([string]$Output=(Join-Path ([IO.Path]::GetTempPath()) 've-setup-ui.json'))
$ErrorActionPreference='Stop'
$installer=Split-Path -Parent $PSScriptRoot
$script:Utf8=[Text.UTF8Encoding]::new($false)
. (Join-Path $installer 'setup-core.ps1')
. (Join-Path $installer 'setup-ui.ps1')
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$fixture=Join-Path ([IO.Path]::GetTempPath()) ('ve-ui-test-'+[guid]::NewGuid().ToString('n'))
$SessionDirectory=Join-Path $fixture 'session'
$ReleaseDirectory=Join-Path $fixture 'media'
$InstallDirectory=Join-Path $fixture '中文 空格'
$env:VIDEOENGINE_REGISTRY_DIR=Join-Path $fixture 'registry'
$env:VIDEOENGINE_PROGRAMS_DIR=Join-Path $fixture 'programs'
$env:VIDEOENGINE_DESKTOP_DIR=Join-Path $fixture 'desktop'
[IO.Directory]::CreateDirectory((Join-Path $ReleaseDirectory 'installer/licenses'))|Out-Null
[IO.Directory]::CreateDirectory($SessionDirectory)|Out-Null
foreach($name in @('MiniMax-H3.txt','MiniMax-H3-Image.txt')){
    Copy-Item -LiteralPath (Join-Path $installer ('licenses/'+$name)) -Destination (Join-Path $ReleaseDirectory ('installer/licenses/'+$name))
}
foreach($pkg in @('app','runtime')){[IO.File]::WriteAllText((Join-Path $ReleaseDirectory ($pkg+'.zip')),'small media for inspect only')}
$packages=@(foreach ($pkg in @('app','runtime')){
    $path=Join-Path $ReleaseDirectory ($pkg+'.zip')
    @{role=$pkg;file=($pkg+'.zip');sha256=(Get-VEFileHash $path);bytes=(Get-Item $path).Length;expanded_bytes=100}
})
[IO.File]::WriteAllText((Join-Path $ReleaseDirectory 'manifest.json'),(@{schema=1;version='UI probe';packages=$packages}|ConvertTo-Json -Depth 5),$script:Utf8)
[IO.File]::WriteAllText((Join-Path $ReleaseDirectory 'installer/models.json'),'{"schema":1,"files":[]}', $script:Utf8)
[IO.File]::WriteAllText((Join-Path $ReleaseDirectory 'installer/ffmpeg-upstream.json'),'{"schema":1,"files":[],"installed_bytes":1,"installed_files":[]}', $script:Utf8)
function Test-VEInteractions($Ui) {
    # Only Inspect ran a real worker. Capture subsequent launch intents without
    # executing an installer, uninstaller, network request or user application.
    function script:Start-Process($FilePath,$ArgumentList,$WindowStyle,[switch]$PassThru) {
        $script:launch=$ArgumentList
        if ($PassThru) {
            $worker=[pscustomobject]@{Handle=1;HasExited=$false;ExitCode=1}
            $worker | Add-Member ScriptMethod Dispose {}
            return $worker
        }
    }
    $Ui.Viewer.Opacity=0
    $Ui.Details.PerformClick()
    if (!$Ui.Viewer.Visible -or !$Ui.Log.Text.Contains('待联网下载')) { throw 'Details unavailable' }
    $Ui.Viewer.Close()
    $plan=[pscustomobject]@{InstallAction='Launch';ExistingLauncher=(Join-Path $InstallDirectory 'VIDEOENGINE.exe')
        Ready=$false;CanUninstall=$true;Channel='preview';Version='UI probe';ManifestHash='fixture only'
        DownloadBytes=1GB;ReusedBytes=2GB;RequiredFreeBytes=4GB;Licenses=@(@{sha256='fixture A'},@{sha256='fixture B'})}
    Set-VEPlanView $Ui $plan
    if (!$Ui.Button.Enabled -or $Ui.Button.Text -ne '启动软件' -or !$Ui.Repair.Visible -or !$Ui.Uninstall.Visible) {throw 'Existing app actions missing'}
    $Ui.Uninstall.PerformClick()
    if ($script:launch -notmatch 'Uninstall-VIDEOENGINE.ps1' -or !$script:launch.Contains($InstallDirectory)) {throw 'Uninstall must match selected root'}
    $Ui.Timer.Stop()
    $Ui.Worker=$null
    Set-VEPlanView $Ui $plan
    $Ui.Repair.PerformClick()
    if ($Ui.Phase -ne 'Inspect' -or !(Read-VEJson (Join-Path $Ui.Session 'options.json')).repair) {throw 'Repair must inspect the target'}
    $Ui.Timer.Stop()
    $Ui.Worker=$null
    $Ui.RepairMode=$false
    $plan.Ready=$true
    $plan.Channel='stable'
    foreach ($pair in @(@('Update','更新软件'),@('Repair','检查与修复'),@('Resume','继续安装'))) {
        $plan.InstallAction=$pair[0]
        Set-VEPlanView $Ui $plan
        if ($Ui.Button.Text -ne $pair[1] -or $Ui.Button.Enabled -or $Ui.Uninstall.Visible) {throw 'Unexpected action or channel'}
    }
    $Ui.Territory.SelectedIndex=1
    if ($Ui.Consent.Enabled) {throw 'Excluded territory must be blocked'}
    $Ui.Territory.SelectedIndex=2
    $Ui.Consent.Checked=$true
    $Ui.Desktop.Checked=$true
    $Ui.Button.PerformClick()
    $opts=Read-VEJson (Join-Path $Ui.Session 'options.json')
    if (!$opts.desktop_shortcut -or $opts.install_vc -or !$Ui.Pause.Visible) {throw 'Worker options or pause button incorrect'}
    $Ui.Timer.Stop()
    $first=$Ui.Session
    $file=@{scope='models';state='download';net=1200000;index=1;count=3;name='sample';done=5000000;total=8000000;session_net=2300000}
    $view=Get-VETransferView $Ui $file 0
    $file.net+=1000000; $file.session_net+=1000000; $file.done+=1000000
    $next=Get-VETransferView $Ui $file 1
    if ($next.Eta -notmatch '00:00:02' -or $Ui.Received -ne 3300000 -or $next.Overall -match '100%') {throw 'T23 network data or ETA'}
    $file.index=2; $file.net=0; $file.done=0
    $again=Get-VETransferView $Ui $file 2
    if ($again.Percent -ne 0 -or $again.Overall -ne $next.Overall -or $Ui.Received -ne 3300000) {throw 'T23 incorrect stage or duplicate bytes'}
    $file.state='retry'
    Set-VETransferFrame $Ui $file
    if ($Ui.LiveNote.Text -notmatch '等待网络') {throw 'Missing recovery notice'}
    $Ui.Pause.PerformClick()
    if (![IO.File]::Exists((Join-Path $first 'pause.requested')) -or !$Ui.PausePending) {throw 'T15 pause not requested'}
    [IO.File]::WriteAllText((Join-Path $first 'error.txt'),'安装已暂停。',$script:Utf8)
    $Ui.Worker.HasExited=$true
    Update-VEWorker
    if (!$Ui.Paused -or $Ui.Pause.Text -ne '继续安装') {throw 'T15 pause acknowledgement missing'}
    $Ui.Pause.PerformClick()
    $Ui.Timer.Stop()
    if ($Ui.Session -eq $first -or $Ui.Paused -or $Ui.Received -ne 3300000 -or $Ui.Phase -ne 'Install') {throw 'T15 resume lost progress'}
    $Ui.Cancel.PerformClick()
    if (!$Ui.CancelPending -or ![IO.File]::Exists((Join-Path $Ui.Session 'pause.requested'))) {throw 'Cancel did not request safe stop'}
    $Ui.CancelPending=$Ui.PausePending=$false
    $Ui.Worker.HasExited=$true
    $Ui.Worker.ExitCode=0
    [IO.File]::WriteAllText((Join-Path $Ui.Session 'result.json'),'{"Ready":true}',$script:Utf8)
    Update-VEWorker
    if ($Ui.Result -or $Ui.Meter.Tag.Finished -or !$Ui.Recheck.Enabled) {throw 'T20 false completion on missing proof'}
    foreach ($scope in @('ffmpeg','deploy','selfcheck','activate','complete')) {
        $v=Get-VETransferView $Ui @{scope=$scope;state='check';name='sample';done=1;total=1;net=0} 3
        if (($v.Overall -match '100%') -ne ($scope -eq 'complete')) {throw 'T23 invalid completion indicator'}
    }
}

$script:observation=$null
$script:probeFailure=$null
$script:uiSince=Get-Date
$script:watcher=New-Object Windows.Forms.Timer
$script:watcher.Interval=150
$script:watcher.Add_Tick({
    $u=$script:VeUi
    if(!$u){ return }
    $form=$u.Path.FindForm()
    $form.Opacity=0
    if (!$u.Plan -and ((Get-Date)-$script:uiSince).TotalSeconds -lt 35) {return}
    try {
        if (!$u.Plan) { throw ('No preflight UI result: '+$u.State.Text+' '+$u.Log.Text) }
        $links=@($form.Controls | Where-Object {$_.GetType().Name -eq 'LinkLabel'})
        if($u.Consent.Checked -or $u.Button.Enabled -or $u.Result -or $links.Count -ne 2) {throw 'Unexpected GUI consent/control state'}
        if (!$u.Log.Text.Contains('待联网下载')) {throw 'GUI does not display preflight transfer estimate'}
        $script:observation=[ordered]@{passed=$true;engine='System.Windows.Forms real message loop; Windows PowerShell STA';
            checks=@('Default GUI automatically invoked production Inspect worker','Hardware result and estimated bytes reached GUI',
            'Two clickable license links rendered','Consent was unchecked','Install remained disabled without user consent');
            hardware_ready=$u.Plan.Ready;hardware_issues=$u.Plan.Issues;summary=$u.Log.Text;action='Inspect';network_downloads=0;
            scope='Synthetic tiny release inventory for initial installer window; no acceptance, model installation or GPU selfcheck.';at=(Get-Date).ToUniversalTime().ToString('o')}
        $script:watcher.Stop()
        Test-VEInteractions $u
        $script:observation.checks+=@('Details opened and closed','Existing launch, selected-root uninstall and repair intents',
            'Action, channel, territory and shortcut controls','T15 safe pause, resume and cancel controls',
            'T20 missing proof blocked completion','T23 ETA, received bytes, file switches and overall progress')
        $script:observation.scope='Real Windows Inspect with a tiny fixture. Subsequent worker responses and click destinations simulated locally. No user consent, live installation, removal, network download or GPU generation.'
    }catch{$script:probeFailure=$_.Exception.Message+' '+$_.ScriptStackTrace}
    finally{$script:watcher.Stop(); $u.Worker=$null; $form.Close()}
})
$script:watcher.Start()
Show-VESetup
$script:watcher.Dispose()
if($script:probeFailure){throw $script:probeFailure}
if(!$script:observation){throw 'Form closed without an observation'}
[IO.File]::WriteAllText($Output,($script:observation|ConvertTo-Json -Depth 7),$script:Utf8)
Write-Output 'WinForms inspect passed.'

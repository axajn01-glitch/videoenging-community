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
$InstallDirectory=Join-Path $fixture 'target'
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
    }catch{$script:probeFailure=$_.Exception.Message}
    finally{$script:watcher.Stop(); $form.Close()}
})
$script:watcher.Start()
Show-VESetup
$script:watcher.Dispose()
if($script:probeFailure){throw $script:probeFailure}
if(!$script:observation){throw 'Form closed without an observation'}
[IO.File]::WriteAllText($Output,($script:observation|ConvertTo-Json -Depth 7),$script:Utf8)
Write-Output 'WinForms inspect passed.'

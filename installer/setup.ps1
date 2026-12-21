param(
    [ValidateSet('Gui','Inspect','Install')][string]$Mode = 'Gui',
    [string]$InstallDirectory = (Join-Path $env:LOCALAPPDATA 'VIDEOENGINE'),
    [string]$ReleaseDirectory = (Split-Path -Parent $PSScriptRoot),
    [string]$SessionDirectory = (Join-Path ([IO.Path]::GetTempPath()) ('videoengine-setup-' + [guid]::NewGuid().ToString('N')))
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$script:Utf8 = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = $script:Utf8
$ReleaseDirectory = [IO.Path]::GetFullPath($ReleaseDirectory)
$InstallDirectory = [IO.Path]::GetFullPath($InstallDirectory)
[IO.Directory]::CreateDirectory($SessionDirectory) | Out-Null
try {
    . (Join-Path $PSScriptRoot 'setup-core.ps1')
    . (Join-Path $PSScriptRoot 'preflight.ps1')
    $channel=Get-VEChannel (Read-VEJson (Join-Path $ReleaseDirectory 'manifest.json'))
    if (!$PSBoundParameters.ContainsKey('InstallDirectory')) {
        if ($channel -eq 'preview') { $InstallDirectory=Join-Path $env:LOCALAPPDATA 'VIDEOENGINE-Preview' }
        # Reuse the legacy daily shortcut's root on first upgrade, even before a registry exists.
        $registered=Read-VEChannelRelease $channel
        if ($registered) { $InstallDirectory=$registered.root }
        $resume=Get-VEResumeRoot (Get-VERelease) $channel
        if ($resume) { $InstallDirectory=$resume }
        Restore-VERepairGap (Get-VERelease)
        $prior=Find-VEPreviousRelease $InstallDirectory $channel
        if ($prior -and !$resume) { $InstallDirectory=$prior.root }
    }
    if ($Mode -eq 'Gui') {
        . (Join-Path $PSScriptRoot 'setup-ui.ps1')
        Show-VESetup
    } elseif ($Mode -eq 'Inspect') {
        Restore-VERepairGap (Get-VERelease)
        $plan = Get-VEInstallPlan
        Write-VEReport 'result.json' $plan
        if (!$plan.Ready) { exit 2 }
    } else {
        Install-VERelease
    }
    exit 0
} catch {
    $failure = $_.Exception.Message
    if ($Mode -eq 'Gui') {
        Add-Type -AssemblyName System.Windows.Forms
        [void][Windows.Forms.MessageBox]::Show($failure, '视频引擎安装', 'OK', 'Error')
    } else {
        [IO.File]::WriteAllText((Join-Path $SessionDirectory 'error.txt'), $failure, $script:Utf8)
        [IO.File]::WriteAllText((Join-Path $SessionDirectory 'trace.txt'), $_.Exception.ToString()+[Environment]::NewLine+$_.ScriptStackTrace, $script:Utf8)
        [Console]::Error.WriteLine($failure)
    }
    exit 1
}

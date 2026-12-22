#requires -Version 5.1
param(
    [Parameter(Mandatory)][string]$SessionDirectory,
    [Parameter(Mandatory)][ValidatePattern('^[a-f0-9]{64}$')][string]$Manifest
)
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
$script:Utf8=[Text.UTF8Encoding]::new($false)
$script:Feed=$null
$script:RestartLauncher=$false
$script:ImportPath=''
$script:Installed=$null
$script:AutoRefresh=$true
$script:RestoreUpstream=$false
$ReleaseDirectory=Join-Path (Split-Path $PSScriptRoot -Parent) 'VIDEOENGINE-Windows-x64'
$InstallDirectory=Join-Path $env:LOCALAPPDATA 'VIDEOENGINE-Preview'
$selectionFile=Join-Path $SessionDirectory 'selection.json'

function Set-VELauncherImportPath([string]$Source) {
    if ($Source -and (![IO.Path]::IsPathRooted($Source) -or ![IO.Directory]::Exists($Source))) {
        throw '找不到所选来源。请连接移动硬盘或在 Windows 中打开共享目录。'
    }
    Write-VEChannelJson (Join-Path $SessionDirectory 'import.json') @{path=$Source;manifest=$Manifest}
    $script:ImportPath=$Source
}

function Save-VELauncherSelection([string]$Destination) {
    # Transfer these two choices to the next UI only. Do not carry consent across versions.
    $only=[bool]$script:VeUi.Upstream.Checked
    $from=if ($only) { '' } else { $script:ImportPath }
    Write-VEChannelJson $selectionFile @{destination=$Destination;source=$from;upstream=$only}
}

function Get-VELauncherInstalled {
    try {
        $prior=Read-VEChannelRelease 'preview'
        if (!$prior) { return }
        Assert-VEChannelBinding $prior
        $InstallDirectory=$prior.root
        $entry=Get-VEInstalledEntry
        if ($entry -and $entry.Manifest -ceq $Manifest -and $entry.Launcher -eq (Join-Path $prior.root 'VIDEOENGINE.exe')) {
            return [pscustomobject]@{Version=$entry.Version;Revision=$script:Feed.Revision;Launcher=$entry.Launcher}
        }
        # A newer, uninstalled package must not take away the launch option.
        # Verify against the previously accepted local media, never an arbitrary shortcut.
        if ($prior.manifest -ceq $Manifest) { return }
        $previous=[Videoenging.Launcher.Feed]::VerifiedMedia($prior.manifest)
        if (!$previous) { return }
        $ReleaseDirectory=$previous
        $entry=Get-VEInstalledEntry
        if ($entry -and $entry.Manifest -ceq $prior.manifest -and $entry.Launcher -eq (Join-Path $prior.root 'VIDEOENGINE.exe')) {
            $spec=Read-VEJson (Join-Path $previous 'manifest.json')
            return [pscustomobject]@{Version=$entry.Version;Revision=$spec.delivery_revision;Launcher=$entry.Launcher}
        }
    } catch { Write-VEStatus ('原工作台入口待核验。'+$_.Exception.Message) }
}

try {
    Add-Type -AssemblyName System.Windows.Forms,System.Drawing
    [Windows.Forms.Application]::EnableVisualStyles()
    $assembly=[Reflection.Assembly]::LoadFrom((Join-Path $PSScriptRoot 'videoenging.exe'))
    $script:LauncherVersion=$assembly.GetName().Version.ToString(3)
    $script:Feed=[Videoenging.Launcher.Feed]::new($Manifest)
    $script:Feed.Check()
    $installer=Join-Path $ReleaseDirectory 'installer'
    . (Join-Path $installer 'setup-core.ps1')
    . (Join-Path $installer 'preflight.ps1')
    . (Join-Path $PSScriptRoot 'setup-ui.ps1')
    $script:CheckOriginalConsent=(Get-Command Test-VECanConsent -CommandType Function).ScriptBlock
    function Test-VECanConsent($Ui) {
        if ($script:AutoRefresh -and $script:Feed.State -in @('checking','available','downloading','ready')) { return $false }
        return (& $script:CheckOriginalConsent $Ui)
    }
    . (Join-Path $PSScriptRoot 'Shell.ps1')
    $r=Get-VERelease
    if ($r.Sha256 -cne $Manifest -or $r.Manifest.channel -cne 'preview') { throw '启动器只接受经过核验的测试通道安装包。' }
    $registered=Read-VEChannelRelease 'preview'
    if ($registered) { $InstallDirectory=$registered.root }
    $resume=Get-VEResumeRoot $r 'preview'
    if ($resume) { $InstallDirectory=$resume }
    Restore-VERepairGap (Get-VERelease)
    $old=Find-VEPreviousRelease $InstallDirectory 'preview'
    if ($old -and !$resume) { $InstallDirectory=$old.root }
    if ([IO.File]::Exists($selectionFile)) {
        $previousSelection=Read-VEJson $selectionFile
        $script:AutoRefresh=$false
        $script:RestoreUpstream=($previousSelection.upstream -is [bool] -and $previousSelection.upstream)
        if ($previousSelection.destination -and [IO.Path]::IsPathRooted($previousSelection.destination)) {
            $InstallDirectory=$previousSelection.destination
        }
        if (!$script:RestoreUpstream -and $previousSelection.source -and [IO.Directory]::Exists($previousSelection.source)) {
            Set-VELauncherImportPath $previousSelection.source
        } else { Set-VELauncherImportPath '' }
    }
    Write-VEChannelJson (Join-Path $SessionDirectory 'launcher.json') @{
        manifest=$Manifest;commit=$r.Manifest.source_commit;launcher=$script:LauncherVersion;channel='preview'
    }
    $script:Installed=Get-VELauncherInstalled
    Show-VELauncherShell
    if ($script:RestartLauncher) {
        $script:Feed.UseReady()
        exit 17
    }
    exit 0
} catch {
    [IO.File]::WriteAllText((Join-Path $SessionDirectory 'host-error.txt'),($_.Exception.ToString()+[Environment]::NewLine+$_.ScriptStackTrace),$script:Utf8)
    [void][Windows.Forms.MessageBox]::Show(('无法打开启动器，已保留安装与项目。'+[Environment]::NewLine+$_.Exception.Message+[Environment]::NewLine+$SessionDirectory),'videoenging','OK','Error')
    exit 1
} finally { if ($script:Feed) { $script:Feed.Dispose() } }

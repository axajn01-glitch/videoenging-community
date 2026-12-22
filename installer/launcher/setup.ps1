#requires -Version 5.1
param(
    [Parameter(Mandatory)][ValidateSet('Inspect','Install')][string]$Mode,
    [Parameter(Mandatory)][string]$InstallDirectory,
    [Parameter(Mandatory)][string]$ReleaseDirectory,
    [Parameter(Mandatory)][string]$SessionDirectory
)
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
$script:Utf8=[Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding=$script:Utf8

function Register-VELauncherLink {
    # Separate entry. Never replace the stable launcher, desktop or preview application.
    $programs=Get-VEProgramsDirectory
    $file=Join-Path $programs 'videoenging 启动器（预览）.lnk'
    $target=Join-Path $PSScriptRoot 'videoenging.exe'
    $shell=New-Object -ComObject WScript.Shell
    try {
        if ([IO.File]::Exists($file)) {
            Assert-VEPlainTree $file
            $existing=$shell.CreateShortcut($file)
            $root=Join-Path $env:LOCALAPPDATA 'videoenging-launcher\preview\r'
            if ($existing.Arguments -or !$existing.TargetPath.StartsWith($root+'\',[StringComparison]::OrdinalIgnoreCase) -or
                !$existing.TargetPath.EndsWith('\launcher\videoenging.exe',[StringComparison]::OrdinalIgnoreCase)) {
                throw '已保留同名快捷方式。'
            }
            if ($existing.TargetPath -eq $target) { return }
        }
        [void][IO.Directory]::CreateDirectory($programs)
        $tmp=Join-Path $programs ([Guid]::NewGuid().ToString('n')+'.lnk')
        $link=$shell.CreateShortcut($tmp)
        $link.TargetPath=$target
        $link.WorkingDirectory=$PSScriptRoot
        $link.Description='videoenging · 启动、更新与修复预览版'
        $link.Save()
        if ($shell.CreateShortcut($tmp).TargetPath -ne $target) { throw '快捷方式回读不一致。' }
        if ([IO.File]::Exists($file)) { [IO.File]::Replace($tmp,$file,[NullString]::Value,$true) }
        else { [IO.File]::Move($tmp,$file) }
    } finally { [void][Runtime.InteropServices.Marshal]::ReleaseComObject($shell) }
}

function Assert-VELauncherVersion($Release) {
    $prior=Read-VEChannelRelease 'preview'
    if (!$prior -or $prior.manifest -ceq $Release.Sha256) { return }
    Assert-VEChannelBinding $prior
    $file=Join-Path (Join-Path $prior.root $prior.slot) 'state/install-task.json'
    $rev='direct.1'
    if ([IO.File]::Exists($file)) {
        $record=Read-VEJson $file
        if ($record.manifest -cne $prior.manifest) { throw '无法确认旧版本身份，已保留原安装。' }
        $rev=$record.revision
    }
    if ([Videoenging.Launcher.Updates]::Compare($prior.version,$rev,$Release.Manifest.version,$Release.Manifest.delivery_revision) -gt 0) {
        throw '已安装版本比此安装包更新。请先检查更新，或从开始菜单打开原工作台。'
    }
}

try {
    $ReleaseDirectory=[IO.Path]::GetFullPath($ReleaseDirectory)
    $InstallDirectory=[IO.Path]::GetFullPath($InstallDirectory)
    $parent=Split-Path $SessionDirectory -Parent
    if ($ReleaseDirectory -ne (Join-Path (Split-Path $PSScriptRoot -Parent) 'VIDEOENGINE-Windows-x64')) { throw '安装介质位置不符。' }
    [void][Reflection.Assembly]::LoadFrom((Join-Path $PSScriptRoot 'videoenging.exe'))
    $session=[IO.File]::ReadAllText((Join-Path $parent 'launcher.json'),$script:Utf8)|ConvertFrom-Json
    [Videoenging.Launcher.Feed]::ValidateMedia($ReleaseDirectory,$session.manifest)
    $installer=Join-Path $ReleaseDirectory 'installer'
    . (Join-Path $installer 'setup-core.ps1')
    . (Join-Path $installer 'preflight.ps1')
    $r=Get-VERelease
    if ($r.Manifest.channel -cne 'preview' -or $session.channel -cne 'preview' -or $session.manifest -cne $r.Sha256 -or
        $session.commit -cne $r.Manifest.source_commit) { throw '本次会话与安装清单不匹配。' }
    $launcherRoot=Join-Path $env:LOCALAPPDATA 'videoenging-launcher'
    if ($InstallDirectory -eq $launcherRoot -or $InstallDirectory.StartsWith($launcherRoot+'\',[StringComparison]::OrdinalIgnoreCase)) {
        throw '请选择独立于启动器缓存的安装目录。'
    }
    # Embedded at build time from the reviewed worker for this exact release.
    # Future compatible payloads keep their own preflight implementation.
    if ($r.Sha256 -ceq '2122eaf5bf899a95138ca1a3ad11dcf570a5022afadb41b62572346cfde12dfa') {
        # DIRECT11_BLOCK_COUNTER
    }
    Restore-VERepairGap $r
    Assert-VELauncherVersion $r
    $import=Join-Path $parent 'import.json'
    $summary=$null
    if ([IO.File]::Exists($import) -and !(Get-VEOptions).upstream_only) {
        $choice=Read-VEJson $import
        if ($choice.manifest -cne $r.Sha256) { throw '迁移来源与当前安装清单不匹配。' }
        if ($choice.path) {
            . (Join-Path $PSScriptRoot 'Import.ps1')
            $summary=Enable-VELauncherImport -Path $choice.path
        }
    }
    if ($Mode -eq 'Inspect') {
        $plan=Get-VEInstallPlan
        if ($summary) { $plan | Add-Member -NotePropertyName ImportSummary -NotePropertyValue $summary -Force }
        Write-VEReport 'result.json' $plan
        if (!$plan.Ready) { exit 2 }
    } else {
        Install-VERelease
        $result=Read-VEJson (Join-Path $SessionDirectory 'result.json')
        if ($result.Ready -isnot [bool] -or !$result.Ready -or (Read-VEActivation $InstallDirectory 'preview').manifest -cne $session.manifest) {
            throw '安装结果或激活身份不符，请查看详情。'
        }
        try { Register-VELauncherLink } catch { Write-VEStatus ('启动器快捷方式未写入，仍可使用下载的 EXE。'+$_.Exception.Message) }
    }
    exit 0
} catch {
    [IO.File]::WriteAllText((Join-Path $SessionDirectory 'error.txt'),$_.Exception.Message,$script:Utf8)
    [IO.File]::WriteAllText((Join-Path $SessionDirectory 'trace.txt'),($_.Exception.ToString()+[Environment]::NewLine+$_.ScriptStackTrace),$script:Utf8)
    exit 1
}

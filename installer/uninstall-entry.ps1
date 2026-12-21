#requires -Version 5.1
# Dot-sourced by setup and by the uninstaller. Use the user's Windows registration only.
function Get-VEUninstallLocation {
    $isolated = $env:VIDEOENGINE_REGISTRY_DIR -or $env:VIDEOENGINE_PROGRAMS_DIR
    if ($isolated -and (!$env:VIDEOENGINE_REGISTRY_DIR -or !$env:VIDEOENGINE_PROGRAMS_DIR)) {
        throw '测试目录不完整，已跳过卸载登记。'
    }
    $dir = if ($isolated) { $env:VIDEOENGINE_PROGRAMS_DIR } else { [Environment]::GetFolderPath('Programs') }
    $record = if ($isolated) { Join-Path $env:VIDEOENGINE_REGISTRY_DIR 'uninstall-preview.json' }
    $link = Join-Path $dir '卸载 videoenging 测试版.lnk'
    foreach ($item in @($dir,$link,$record,$env:VIDEOENGINE_REGISTRY_DIR)) {
        if ($item -and (Test-Path -LiteralPath $item) -and
            ([IO.File]::GetAttributes($item) -band [IO.FileAttributes]::ReparsePoint)) { throw '卸载入口存在重定向，已保留原文件。' }
    }
    [pscustomobject]@{
        Dir=$dir; Link=$link; Record=$record
        Key='Software\Microsoft\Windows\CurrentVersion\Uninstall\videoenging.preview'
        HostPath=(Join-Path ([Environment]::GetFolderPath('System')) 'WindowsPowerShell\v1.0\powershell.exe')
    }
}

function Get-VEUninstallRegistration($Location) {
    if ($Location.Record) {
        if ([IO.File]::Exists($Location.Record)) { return ([IO.File]::ReadAllText($Location.Record) | ConvertFrom-Json) }
        return
    }
    $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey($Location.Key)
    if ($null -ne $key) {
        try {
            $fields = @{}
            foreach ($name in $key.GetValueNames()) { $fields[$name] = $key.GetValue($name) }
            return [pscustomobject]$fields
        } finally { $key.Dispose() }
    }
}

function Get-VEUninstallArguments([string]$Root, [string]$Manifest) {
    if ($Manifest -cnotmatch '^[0-9a-f]{64}$' -or $Root -match '["\r\n]' -or
        ![IO.Path]::IsPathRooted($Root)) { throw '无效的卸载登记。' }
    $scriptPath = Join-Path $Root 'installer\Uninstall-VIDEOENGINE.ps1'
    return ('-NoProfile -NonInteractive -STA -ExecutionPolicy Bypass -File "'+$scriptPath+'" -FromWindows -ExpectedManifest '+$Manifest)
}

function Test-VEUninstallOwner($Location, $Entry, [string]$Root) {
    if (!$Entry -or $Entry.Channel -cne 'preview' -or $Entry.InstallLocation -ine $Root -or
        $Entry.Manifest -cnotmatch '^[a-f0-9]{64}$') { return $false }
    $expected = Get-VEUninstallArguments $Root $Entry.Manifest
    return $Entry.UninstallString -ieq ('"'+$Location.HostPath+'" '+$expected)
}

function Test-VEUninstallLink($Location, $Expected) {
    if (![IO.File]::Exists($Location.Link)) { return $false }
    $shell = New-Object -ComObject WScript.Shell
    $link = $null
    try {
        $link = $shell.CreateShortcut($Location.Link)
        return ($link.TargetPath -ieq $Location.HostPath -and $link.Arguments -ieq $Expected)
    } finally {
        if ($link) { [void][Runtime.InteropServices.Marshal]::ReleaseComObject($link) }
        [void][Runtime.InteropServices.Marshal]::ReleaseComObject($shell)
    }
}

function Register-VEUninstallEntryPoints([string]$Root, [string]$Manifest, [string]$Version, [string]$Channel) {
    if ($Channel -cne 'preview' -or !$Version) { throw '仅支持登记测试版。' }
    $location = Get-VEUninstallLocation
    $arguments = Get-VEUninstallArguments $Root $Manifest
    $prior = Get-VEUninstallRegistration $location
    if ($prior -and !(Test-VEUninstallOwner $location $prior $Root)) { throw '另一安装占用了卸载登记，已保留。' }
    $icon = Join-Path $Root 'VIDEOENGINE.exe'
    $shared = Join-Path $Root 'installer'
    $helper = Join-Path $shared 'uninstall-entry.ps1'
    $program = Join-Path $shared 'Uninstall-VIDEOENGINE.ps1'
    foreach ($item in @($Root,$shared,$icon,$helper,$program)) {
        if ([IO.File]::GetAttributes($item) -band [IO.FileAttributes]::ReparsePoint) { throw '卸载文件存在重定向。' }
    }
    $values = [ordered]@{
        DisplayName='videoenging 测试版'; DisplayVersion=$Version; Publisher='videoenging'
        InstallLocation=$Root; DisplayIcon=('"'+$icon+'",0'); Channel=$Channel; Manifest=$Manifest
        UninstallString=('"'+$location.HostPath+'" '+$arguments); NoModify=1; NoRepair=1
        HelperHash=(Get-FileHash -LiteralPath $helper -Algorithm SHA256).Hash
        ProgramHash=(Get-FileHash -LiteralPath $program -Algorithm SHA256).Hash
    }
    $oldArgs = if ($prior) { Get-VEUninstallArguments $Root $prior.Manifest } else { $arguments }
    $conflict = [IO.File]::Exists($location.Link) -and !(Test-VEUninstallLink $location $oldArgs)
    if ($location.Record) {
        [void][IO.Directory]::CreateDirectory($env:VIDEOENGINE_REGISTRY_DIR)
        [IO.File]::WriteAllText($location.Record, ($values | ConvertTo-Json))
    } else {
        $key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey($location.Key)
        try {
            foreach ($name in $values.Keys) { $key.SetValue($name, $values[$name]) }
        } finally { $key.Dispose() }
    }
    if ($conflict) { throw '已登记到 Windows 设置，同名开始菜单快捷方式已保留。' }
    [void][IO.Directory]::CreateDirectory($location.Dir)
    $shell = New-Object -ComObject WScript.Shell
    $link = $null
    try {
        $link = $shell.CreateShortcut($location.Link)
        $link.TargetPath = $location.HostPath
        $link.Arguments = $arguments
        $link.WorkingDirectory = [Environment]::GetFolderPath('System')
        $link.IconLocation = $icon+',0'
        $link.WindowStyle = 7
        $link.Save()
    } finally {
        if ($link) { [void][Runtime.InteropServices.Marshal]::ReleaseComObject($link) }
        [void][Runtime.InteropServices.Marshal]::ReleaseComObject($shell)
    }
}

function Remove-VEUninstallEntryPoints([string]$Root, [string]$Manifest) {
    $location = Get-VEUninstallLocation
    $entry = Get-VEUninstallRegistration $location
    if (!(Test-VEUninstallOwner $location $entry $Root) -or $entry.Manifest -cne $Manifest) { return }
    if (Test-VEUninstallLink $location (Get-VEUninstallArguments $Root $Manifest)) {
        [IO.File]::Delete($location.Link)
    }
    $shared = Join-Path $Root 'installer'
    if ([IO.Directory]::Exists($shared) -and
        !([IO.File]::GetAttributes($Root) -band [IO.FileAttributes]::ReparsePoint) -and
        !([IO.File]::GetAttributes($shared) -band [IO.FileAttributes]::ReparsePoint)) {
        $known = @{'Uninstall-VIDEOENGINE.ps1'=$entry.ProgramHash; 'uninstall-entry.ps1'=$entry.HelperHash}
        foreach ($name in $known.Keys) {
            $file = Join-Path $shared $name
            if ([IO.File]::Exists($file) -and !([IO.File]::GetAttributes($file) -band [IO.FileAttributes]::ReparsePoint) -and
                (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ceq $known[$name]) {
                [IO.File]::Delete($file)
            }
        }
        if (![IO.Directory]::GetFileSystemEntries($shared).Length) { [IO.Directory]::Delete($shared,$false) }
    }
    if ($location.Record) { [IO.File]::Delete($location.Record) }
    else { [Microsoft.Win32.Registry]::CurrentUser.DeleteSubKey($location.Key,$false) }
}

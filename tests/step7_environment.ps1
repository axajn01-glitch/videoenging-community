# Run in a separate process. No installer, shortcut, browser, or model is launched.
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '../installer/channels.ps1')
. (Join-Path $PSScriptRoot '../installer/environment.ps1')
$parent = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\')
$leaf = 've-env-' + [guid]::NewGuid().ToString('n')
$root = Join-Path $parent $leaf
if (Test-Path -LiteralPath $root) { throw 'Unexpected existing test path.' }
$saved = [Environment]::GetEnvironmentVariables('Process')
try {
    $state = Join-Path $root 'state'
    [void][IO.Directory]::CreateDirectory($state)
    $ports = '{"TEXT":55111,"MING":55112,"H3_IMAGE":55113,"H3":55114,"WAN":55115}'
    [IO.File]::WriteAllText((Join-Path $state 'service-ports.json'), $ports)
    $env:VIDEOENGINE_REGISTRY_DIR = Join-Path $root 'registry'
    $env:VIDEOENGINE_PROGRAMS_DIR = Join-Path $root 'programs'
    $env:VIDEOENGINE_DESKTOP_DIR = Join-Path $root 'desktop'
    $env:VIDEOENGINE_NO_BROWSER = '1'
    $registry = Get-VERegistryDirectory
    $programs = Get-VEProgramsDirectory
    $desktop = Get-VEDesktopDirectory
    foreach ($profileName in 'standard-cu130','compat6-cu128') {
        $env:VIDEOENGINE_RELEASE_MANIFEST = 'stale'
        $env:VIDEOENGINE_INSTALL_ROOT = 'stale'
        $env:VIDEOENGINE_COMFY_FILES = 'stale'
        $env:VIDEOENGINE_H3_PORT = '82'
        $env:PYTHONPATH = 'stale'
        Set-VEInstalledEnvironment (Join-Path $root 'cache') (Join-Path $root 'python.exe') 'GPU-fixture' $root -ExistingOnly -RuntimeProfile $profileName
        if ((Get-VERegistryDirectory) -ne $registry -or (Get-VEProgramsDirectory) -ne $programs -or
            (Get-VEDesktopDirectory) -ne $desktop -or $env:VIDEOENGINE_NO_BROWSER -ne '1') {
            throw 'Launcher or activation escaped the isolated environment.'
        }
        if ($env:VIDEOENGINE_RELEASE_MANIFEST -or $env:VIDEOENGINE_INSTALL_ROOT -or
            $env:VIDEOENGINE_COMFY_FILES -or $env:PYTHONPATH) { throw 'Stale runtime setting inherited.' }
        if ($env:VIDEOENGINE_H3_PORT -ne '55114' -or $env:VIDEOENGINE_PROFILE -ne $profileName -or
            $env:VIDEOENGINE_GPU_UUID -ne 'GPU-fixture') { throw 'Installed profile was not applied.' }
    }
    [pscustomobject]@{passed=$true; profiles=2; powershell=$PSVersionTable.PSVersion.ToString()} | ConvertTo-Json
} finally {
    foreach ($name in [Environment]::GetEnvironmentVariables('Process').Keys) {
        if (!$saved.ContainsKey($name)) { [Environment]::SetEnvironmentVariable($name,$null,'Process') }
    }
    foreach ($name in $saved.Keys) {
        if ([Environment]::GetEnvironmentVariable($name,'Process') -cne $saved[$name]) {
            [Environment]::SetEnvironmentVariable($name,$saved[$name],'Process')
        }
    }
    $item = Get-Item -LiteralPath $root
    if ($item.Parent.FullName -ne $parent -or $item.Name -ne $leaf -or
        ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'Unexpected test path.' }
    Remove-Item -LiteralPath $item.FullName -Recurse -Force
}

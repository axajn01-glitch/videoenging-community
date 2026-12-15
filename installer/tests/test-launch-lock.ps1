# Windows PowerShell 5.1. Exercise the real launcher in a disposable fake install.
param([string]$Launcher = (Join-Path $PSScriptRoot '../open.ps1'))
$ErrorActionPreference = 'Stop'
$parent = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\')
$name = 've-launch-lock-' + [guid]::NewGuid().ToString('n')
$root = Join-Path $parent $name
if (Test-Path -LiteralPath $root) { throw 'Existing fixture' }
try {
    [void][IO.Directory]::CreateDirectory((Join-Path $root 'installer'))
    [void][IO.Directory]::CreateDirectory((Join-Path $root 'slot/app/installer'))
    $entry = Join-Path $root 'installer/open.ps1'
    Copy-Item -LiteralPath $Launcher -Destination $entry
    [IO.File]::WriteAllText((Join-Path $root 'active.json'), '{"channel":"stable"}')
    [IO.File]::WriteAllText((Join-Path $root 'slot/app/installer/environment.ps1'), 'function Set-VEInstalledEnvironment {}')
    [IO.File]::WriteAllText((Join-Path $root 'installer/channels.ps1'), @'
function Get-VEChannel($record) { $record.channel }
function Get-VERegistryDirectory {
    [IO.File]::WriteAllText((Join-Path $base 'ready'), '')
    $base
}
function Resolve-VEDailyRelease($path) { @{root=$path;slot='slot';workspace=$path;recovery=$path} }
function Get-VERuntimeSlot($record,$path) { $path }
function Get-VEChannelService { @{record=@{port=2941}} }
function Request-VEReleaseHandoff {
    if (!$lock.CanRead -or !$switchLock.CanRead) { throw 'Both locks required for reuse' }
    'reuse'
}
function Start-Process { throw 'Unexpected launch' }
'@)
    $start = [Diagnostics.ProcessStartInfo]::new()
    $start.FileName = Join-Path $env:SystemRoot 'System32/WindowsPowerShell/v1.0/powershell.exe'
    $start.Arguments = '-NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + $entry + '"'
    $start.WorkingDirectory = $root
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $start.EnvironmentVariables['VIDEOENGINE_NO_BROWSER'] = '1'
    $ready = Join-Path $root 'ready'
    foreach ($file in 'stable-switch.lock','launch.lock') {
        [IO.File]::Delete($ready)
        $held = [IO.File]::Open((Join-Path $root $file),'OpenOrCreate','ReadWrite','None')
        $child = $null
        try {
            $child = [Diagnostics.Process]::Start($start)
            $watch = [Diagnostics.Stopwatch]::StartNew()
            while (![IO.File]::Exists($ready) -and !$child.HasExited -and $watch.ElapsedMilliseconds -lt 10000) {
                Start-Sleep -Milliseconds 20
            }
            if (![IO.File]::Exists($ready)) { throw "Fixture did not reach lock acquisition for $file" }
            if ($child.WaitForExit(350)) { throw "Launcher exited before release of $file" }
            $held.Dispose()
            if (!$child.WaitForExit(8000)) { throw "Launcher stalled after release of $file" }
            if ($child.ExitCode -ne 0 -or $child.StandardOutput.ReadToEnd().Trim() -cne 'http://127.0.0.1:2941/') {
                throw "Failed to reuse service after $file - $($child.StandardError.ReadToEnd())"
            }
            Write-Output "PASS: $file contention, then reuse"
        } finally {
            $held.Dispose()
            if ($child) {
                if (!$child.HasExited) { $child.Kill(); $child.WaitForExit() }
                $child.Dispose()
            }
        }
    }
} finally {
    if ([IO.Directory]::Exists($root)) {
        $path = (Get-Item -LiteralPath $root).FullName
        if ($path -ne (Join-Path $parent $name)) { throw 'Unexpected fixture path' }
        [IO.Directory]::Delete($path,$true)
    }
}

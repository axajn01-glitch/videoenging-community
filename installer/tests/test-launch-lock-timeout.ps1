# Exercise the actual launcher helper in isolation. Never run the entry point.
$ErrorActionPreference='Stop'
$path=Join-Path $PSScriptRoot '../open.ps1'
$errors=$null
$tree=[Management.Automation.Language.Parser]::ParseFile($path,[ref]$null,[ref]$errors)
if ($errors) { throw $errors[0] }
$helper=$tree.Find({
    param($node)
    $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Open-VELaunchLock'
},$true)
if (!$helper) { throw 'Launch lock helper missing' }
. ([scriptblock]::Create($helper.Extent.Text))
$file=[IO.Path]::GetTempFileName()
$holder=$null
try {
    [IO.File]::WriteAllText($file,'keep')
    $holder=Open-VELaunchLock $file
    $reason=$null
    $watch=[Diagnostics.Stopwatch]::StartNew()
    try { (Open-VELaunchLock $file 250).Dispose() } catch { $reason=$_.Exception.Message }
    $ms=$watch.ElapsedMilliseconds
    if ($reason -notmatch '稍候再打开' -or $ms -lt 240 -or $ms -gt 3000) {
        throw "Unexpected timeout: $ms ms, $reason"
    }
    if (!$holder.CanWrite) { throw 'Contender closed the owner' }
    $holder.Dispose()
    $holder=Open-VELaunchLock $file 0
    $holder.Dispose()
    if ([IO.File]::ReadAllText($file) -cne 'keep') { throw 'Lock file changed' }
    $cause=$null
    try { (Open-VELaunchLock (Join-Path $file 'bad.lock') 0).Dispose() }
    catch { $cause=$_.Exception.GetBaseException() }
    if ($cause -isnot [IO.IOException] -or $cause.HResult -in @(0x80070020,0x80070021)) {
        throw "Unexpected error for an invalid directory: $cause"
    }
    Write-Output "PASS timeout ($ms ms), owner, retry after close, contents, non-sharing error"
} finally {
    if ($holder) { $holder.Dispose() }
    [IO.File]::Delete($file)
}

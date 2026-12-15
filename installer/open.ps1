param()
$ErrorActionPreference = 'Stop'
$base = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot 'channels.ps1')
$lock = $null
$switchLock = $null
$server = $null
$registered = $false
$problem = $null
function Open-VELaunchLock([string]$Path, [int]$TimeoutMs=10000) {
    # Only another opener's sharing/lock violation is transient. Never remove
    # the lock file or skip the channel and service checks after a wait.
    $timer=[Diagnostics.Stopwatch]::StartNew()
    while ($true) {
        try { return [IO.File]::Open($Path,'OpenOrCreate','ReadWrite','None') }
        catch [IO.IOException] {
            if ($_.Exception.GetBaseException().HResult -notin @(0x80070020,0x80070021)) { throw }
            $remaining=$TimeoutMs-$timer.ElapsedMilliseconds
            if ($remaining -le 0) { throw '工作台正在启动或切换版本。请稍候再打开，无需删除锁文件。' }
            Start-Sleep -Milliseconds ([Math]::Min(125L,$remaining))
        }
    }
}
function Open-VEPage($Url) {
    if ($env:VIDEOENGINE_NO_BROWSER -ne '1') { Start-Process $Url }
    Write-Output $Url
}
try {
    $own=[IO.File]::ReadAllText((Join-Path $base 'active.json'))|ConvertFrom-Json
    $channel=Get-VEChannel $own
    $registry=Get-VERegistryDirectory
    [IO.Directory]::CreateDirectory($registry)|Out-Null
    $switchLock=Open-VELaunchLock (Join-Path $registry ($channel+'-switch.lock'))
    $release=Resolve-VEDailyRelease $base $channel
    $base=$release.root
    $lock=Open-VELaunchLock (Join-Path $base 'launch.lock')
    $slot=Join-Path $base $release.slot
    $app=Join-Path $slot 'app'
    $runtimeSlot=Get-VERuntimeSlot $release $slot
    $cache=Join-Path $runtimeSlot 'cache'
    $py=Join-Path $cache 'h3-first-frame/runtime/venv/Scripts/python.exe'
    $work=$release.workspace
    $recovery=$release.recovery
    . (Join-Path $app 'installer/environment.ps1')
    if ($release.profile) {
        Set-VEInstalledEnvironment $cache $py $release.gpu_uuid $runtimeSlot -ExistingOnly -RuntimeProfile $release.profile
    } else {
        Set-VEInstalledEnvironment $cache $py $release.gpu_uuid $runtimeSlot -ExistingOnly
    }
    $env:VIDEOENGINE_RELEASE_MANIFEST=$release.manifest
    $env:VIDEOENGINE_RELEASE_VERSION=$release.version
    $env:VIDEOENGINE_RELEASE_CHANNEL=$channel
    $env:VIDEOENGINE_REGISTRY_DIR=$registry
    $env:VIDEOENGINE_INSTALL_ROOT=$base
    $state=Join-Path $base 'server.json'
    $running=Join-Path $registry ('running-'+$channel+'.json')
    $previous=Get-VEChannelService $release
    if ($previous -and (Request-VEReleaseHandoff $previous $release) -eq 'reuse') {
        Open-VEPage ("http://127.0.0.1:"+$previous.record.port+'/')
        return
    }
    $available=[Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback,0)
    try { $available.Start(); $port=$available.LocalEndpoint.Port } finally { $available.Stop() }
    $argsLine='-B -m videoengine.app --port '+$port+' --data "'+$work+'" --recovery-dir "'+$recovery+'"'
    $log=Join-Path $base ('workbench-'+$release.manifest.Substring(0,12)+'.log')
    $stdout=Join-Path $base ('workbench-'+$release.manifest.Substring(0,12)+'.stdout.log')
    $server=Start-Process -FilePath $py -ArgumentList $argsLine -WorkingDirectory $app -WindowStyle Hidden -PassThru -RedirectStandardOutput $stdout -RedirectStandardError $log
    $started=$server.StartTime.ToUniversalTime().Ticks.ToString()
    $entry="http://127.0.0.1:$port/"
    $deadline=(Get-Date).AddMinutes(2)
    do {
        if ($server.HasExited) {
            $detail=(@(Get-Content -LiteralPath $log -Encoding UTF8 -Tail 4 -ErrorAction SilentlyContinue)) -join ' '
            throw "本地工作台启动失败。$detail"
        }
        $identity=Get-VEServiceIdentity $port
        if ($identity -and $identity.manifest -ceq $release.manifest -and $identity.current -and
            !$identity.retired -and $identity.version -ceq $release.version) {
            Assert-VEServiceWorkspace $identity $release
            $record=@{process=$server.Id;started=$started;port=$port;root=$base;slot=$release.slot;manifest=$release.manifest;
                      version=$release.version;channel=$channel;workspace=$work;profile=$release.profile;gpu_uuid=$release.gpu_uuid}
            Write-VEChannelJson $state $record
            $registered = $true
            Write-VEChannelJson $running $record
            Open-VEPage $entry
            return
        }
        Start-Sleep -Milliseconds 350
    } while ((Get-Date) -lt $deadline)
    throw "工作台未在两分钟内返回正确的版本与项目目录。请查看 $log"
} catch {
    # Retire only a failed child that this invocation created. Once server.json
    # is committed, even a browser launch error must leave the service reusable.
    $problem=$_.Exception.Message
    if ($server -and !$registered) {
        try {
            if (!$server.HasExited) {
                $server.Kill()
                [void]$server.WaitForExit(5000)
            }
        } catch { $problem+=" 本次启动的工作台未能自动退出，请检查进程 $($server.Id)。" }
    }
} finally {
    if ($server) { $server.Dispose() }
    if ($lock) { $lock.Dispose() }
    if ($switchLock) { $switchLock.Dispose() }
}
# A modal error may stay open indefinitely. Never show it under a lock.
if ($null -ne $problem) {
    if ($env:VIDEOENGINE_NO_BROWSER -eq '1') { [Console]::Error.WriteLine($problem); exit 1 }
    Add-Type -AssemblyName System.Windows.Forms
    [void][Windows.Forms.MessageBox]::Show($problem,'启动 VIDEOENGINE','OK','Error')
    exit 1
}

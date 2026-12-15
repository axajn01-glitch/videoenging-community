$ErrorActionPreference = 'Stop'

function New-VEDevelopmentRequest {
    # Only a refused loopback connection means we may start a new service.
    # A busy service, redirect, proxy or malformed response is not an empty port.
    $request=[System.Net.WebRequest]::Create('http://127.0.0.1:8190/api/release')
    $request.Proxy=$null
    $request.AllowAutoRedirect=$false
    $request.Timeout=3000
    $request.ReadWriteTimeout=3000
    return $request
}

function Get-VEDevelopmentIdentity {
    $request=New-VEDevelopmentRequest
    try {
        $response=$request.GetResponse()
    } catch {
        $cause=$_.Exception.GetBaseException()
        if ($cause -is [Net.Sockets.SocketException] -and
            $cause.SocketErrorCode -eq [Net.Sockets.SocketError]::ConnectionRefused) { return }
        throw '无法确认 8190 端口上的工作台。请等待原服务就绪或核对端口，未启动第二个服务。'
    }
    try {
        if ([int]$response.StatusCode -ne 200) { throw '8190 端口未返回本机工作台的版本信息。' }
        $reader=[IO.StreamReader]::new($response.GetResponseStream(),[Text.Encoding]::UTF8)
        try { $info=$reader.ReadToEnd() | ConvertFrom-Json } finally { $reader.Dispose() }
        if (!$info) { throw '8190 端口的工作台身份无效。' }
        return $info
    } finally { $response.Dispose() }
}

function Get-VELocalShortcutState($Channel) {
    # Old installations predate the channels registry. Inspect only an existing
    # VIDEOENGINE shortcut with a readable local target, never search drives.
    foreach ($dir in @((Get-VEProgramsDirectory),(Get-VEDesktopDirectory))) {
        if (!$dir) { continue }
        $link=[IO.Path]::Combine($dir,(Get-VEEntryName $Channel))
        if (![IO.File]::Exists($link)) { continue }
        try {
            $shortcut=(New-Object -ComObject WScript.Shell).CreateShortcut($link)
            if ($shortcut.Arguments -or $shortcut.TargetPath -notmatch '^[a-z]:\\.+\\VIDEOENGINE\.exe$') { continue }
            $target=$shortcut.TargetPath
            if ([IO.DriveInfo]::new([IO.Path]::GetPathRoot($target)).DriveType -eq 'Network') { continue }
            $path=[IO.Path]::Combine([IO.Path]::GetDirectoryName($target),'server.json')
            if ([IO.File]::Exists($path)) { $path }
        } catch {
            # An unavailable legacy target must not disable local development.
            continue
        }
    }
}

function Assert-VEDevelopmentIdle($ProjectRoot) {
    $registry=Get-VERegistryDirectory
    $states=foreach ($channel in @('stable','preview')) {
        [IO.Path]::Combine($registry,('running-'+$channel+'.json'))
        Get-VELocalShortcutState $channel
    }
    $slots=Join-Path $ProjectRoot '.videoengine\step8r-clean-install'
    if ([IO.Directory]::Exists($slots)) {
        foreach ($slot in [IO.Directory]::EnumerateDirectories($slots)) {
            if ([IO.Path]::GetFileName($slot) -cmatch '^[0-9a-f]{24}$') {
                $states+=[IO.Path]::Combine($slot,'server.json')
            }
        }
    }
    foreach ($path in ($states | Select-Object -Unique)) {
        $service=Get-VERunningService $path
        if ($service) {
            throw "另一个安装版工作台仍在运行（端口 $($service.port)）。请先保存作品并退出它，再打开开发版。没有结束进程或切换工作区。"
        }
    }
}

function Get-VEDevelopmentAction($ProjectRoot) {
    foreach ($key in @('VIDEOENGINE_INSTALL_ROOT','VIDEOENGINE_RELEASE_MANIFEST','VIDEOENGINE_RELEASE_CHANNEL',
            'VIDEOENGINE_RELEASE_VERSION','VIDEOENGINE_PROFILE','VIDEOENGINE_PYTHON','VIDEOENGINE_SELFCHECK_DIR')) {
        if ([Environment]::GetEnvironmentVariable($key,'Process')) {
            throw "当前窗口带有安装版设置 $key。请从原工程目录双击「启动开发版.cmd」，避免使用其他版本的运行组件。"
        }
    }
    $cache=Join-Path $env:USERPROFILE '.cache\VIDEOENGINE'
    if ($env:VIDEOENGINE_CACHE_ROOT -and [IO.Path]::GetFullPath($env:VIDEOENGINE_CACHE_ROOT).TrimEnd('\') -ne $cache) {
        throw '当前窗口指定了其他模型目录。请从原工程目录双击「启动开发版.cmd」。'
    }
    Assert-VEDevelopmentIdle $ProjectRoot
    $info=Get-VEDevelopmentIdentity
    if ($null -eq $info) {
        # Python performs the locked preflight, including first use and recovery.
        return 'start'
    }
    $active=Join-Path $env:USERPROFILE '.videoengine-recovery\active.json'
    $saved=if ([IO.File]::Exists($active)) { [IO.File]::ReadAllText($active) | ConvertFrom-Json }
    if (!$saved -or $saved.id -cnotmatch '^[a-f0-9]{32}$' -or !$saved.home -or
        $info.current -ne $true -or $info.managed -ne $false -or $info.retired -ne $false -or
        $info.running.channel -cne 'development' -or $info.running.manifest -or
        $info.workspace_id -cne $saved.id -or $info.workspace -ne $saved.home) {
        throw '8190 端口的版本或工作区与开发入口不一致。请保存工作并核对原服务，未切换项目。'
    }
    return 'reuse'
}

# Dot-sourcing exposes the checks for isolated tests without starting a process.
if ($MyInvocation.InvocationName -eq '.') { return }
Set-Location -LiteralPath $PSScriptRoot
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$runtime = Join-Path $env:USERPROFILE '.cache/VIDEOENGINE/step2/runtime/venv/Scripts/python.exe'
if ($args.Count -eq 0) {
    . (Join-Path $PSScriptRoot 'installer\channels.ps1')
    if ((Get-VEDevelopmentAction $PSScriptRoot) -eq 'reuse') {
        Start-Process 'http://127.0.0.1:8190/'
        return
    }
    if (![IO.File]::Exists($runtime)) {
        throw '未找到本机开发运行组件。请检查原开发环境，未切换到系统 Python。'
    }
    & $runtime -B -m videoengine.app --open
} else {
    if (![IO.File]::Exists($runtime)) { $runtime = (Get-Command python -ErrorAction Stop).Source }
    & $runtime -B -m videoengine.app @args
}
exit $LASTEXITCODE

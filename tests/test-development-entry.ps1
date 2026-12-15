# Run in a separate Windows PowerShell process. Never start a server, browser or network request.
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot '../installer/channels.ps1')
. (Join-Path $PSScriptRoot '../启动工作台.ps1')
$parent=[IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\')
$leaf='ve-entry-'+[guid]::NewGuid().ToString('n')
$root=Join-Path $parent $leaf
if (Test-Path -LiteralPath $root) { throw 'Unexpected test path.' }
$savedEnvironment=[Environment]::GetEnvironmentVariables('Process')
$script:checks=0

function Assert-Action($Name,$Expected,$Issue) {
    $failure=$null
    $actual=$null
    try { $actual=Get-VEDevelopmentAction $root } catch { $failure=$_.Exception.Message }
    if ($Issue) {
        if (!$failure -or $failure -notlike "*$Issue*") { throw "$Name failed: $failure $actual" }
    } elseif ($failure -or $actual -cne $Expected) {
        throw "$Name failed: $failure $actual"
    }
    $script:checks++
}

function Write-ProcessRecord($File,$Ticks) {
    [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($File))
    [IO.File]::WriteAllText($File,(@{process=$PID;started=$Ticks;port=45678}|ConvertTo-Json))
}

try {
    [void][IO.Directory]::CreateDirectory($root)
    foreach ($name in $savedEnvironment.Keys) {
        if ($name -like 'VIDEOENGINE_*') { [Environment]::SetEnvironmentVariable($name,$null,'Process') }
    }
    $env:USERPROFILE=$root
    $env:VIDEOENGINE_REGISTRY_DIR=Join-Path $root 'registry'
    $env:VIDEOENGINE_PROGRAMS_DIR=Join-Path $root 'programs'
    $env:VIDEOENGINE_DESKTOP_DIR=Join-Path $root 'desktop'
    $original=New-VEDevelopmentRequest
    if ($original.Proxy -or $original.AllowAutoRedirect -or $original.Timeout -ne 3000 -or
        $original.RequestUri.AbsoluteUri -ne 'http://127.0.0.1:8190/api/release') {
        throw 'Unsafe development probe.'
    }
    $script:checks++
    function New-VEDevelopmentRequest {
        $r=[pscustomobject]@{}
        $r | Add-Member ScriptMethod GetResponse {
            if ($script:mode -eq 'refused') { throw [Net.Sockets.SocketException]::new(10061) }
            if ($script:mode -eq 'timeout') { throw [Net.Sockets.SocketException]::new(10060) }
            $reply=[pscustomobject]@{StatusCode=$script:code}
            $reply|Add-Member ScriptMethod Dispose {}
            $reply|Add-Member ScriptMethod GetResponseStream {
                $content=if ($script:mode -eq 'invalid') { 'null' } else { $script:identity|ConvertTo-Json -Depth 6 }
                return [IO.MemoryStream]::new([Text.Encoding]::UTF8.GetBytes($content))
            }
            return $reply
        }
        return $r
    }
    $script:mode='refused'
    $script:code=200
    Assert-Action 'empty development workspace' 'start'
    $script:mode='timeout'
    Assert-Action 'timeout' '' '无法确认'
    $script:mode='invalid'
    Assert-Action 'invalid body' '' '身份无效'
    $script:mode='reply'
    $script:code=302
    Assert-Action 'HTTP redirect' '' '未返回'
    $script:code=200
    $wid='f'*32
    $work=Join-Path $root '中文工作区'
    $script:identity=@{running=@{manifest=$null;channel='development'};managed=$false;current=$true;
        retired=$false;workspace_id=$wid;workspace=$work}
    Assert-Action 'unregistered workspace' '' '不一致'
    $recovery=Join-Path $root '.videoengine-recovery'
    [void][IO.Directory]::CreateDirectory($recovery)
    [IO.File]::WriteAllText((Join-Path $recovery 'active.json'),(@{id=$wid;home=$work}|ConvertTo-Json))
    Assert-Action 'same running workspace' 'reuse'
    foreach ($field in @('managed','current','retired','workspace','workspace_id')) {
        $old=$script:identity[$field]
        $script:identity[$field]=if ($old -is [bool]) { !$old } else { 'other' }
        Assert-Action $field '' '不一致'
        $script:identity[$field]=$old
    }
    $script:identity.running.channel='stable'
    Assert-Action 'wrong channel' '' '不一致'
    $script:identity.running.channel='development'
    $script:identity.running.manifest='1'*64
    Assert-Action 'installed manifest' '' '不一致'
    $script:identity.running.manifest=$null
    $script:mode='refused'
    $env:VIDEOENGINE_PROFILE='compat6-cu128'
    Assert-Action 'inherited profile' '' 'VIDEOENGINE_PROFILE'
    $env:VIDEOENGINE_PROFILE=$null
    $env:VIDEOENGINE_CACHE_ROOT=Join-Path $root 'wrong-cache'
    Assert-Action 'wrong cache' '' '模型目录'
    $env:VIDEOENGINE_CACHE_ROOT=Join-Path $root '.cache\VIDEOENGINE'
    Assert-Action 'accepted cache' 'start'
    $started=(Get-Process -Id $PID).StartTime.ToUniversalTime().Ticks.ToString()
    foreach ($channel in @('stable','preview')) {
        $path=Join-Path $env:VIDEOENGINE_REGISTRY_DIR "running-$channel.json"
        Write-ProcessRecord $path $started
        Assert-Action "$channel running" '' '45678'
        Write-ProcessRecord $path '0'
        Assert-Action "$channel stale" 'start'
    }
    $slot=Join-Path $root '.videoengine\step8r-clean-install\dfa94894b08fa281d980f5e9\server.json'
    Write-ProcessRecord $slot $started
    Assert-Action 'running candidate' '' '45678'
    Write-ProcessRecord $slot '0'
    Assert-Action 'stale candidate' 'start'
    # Stub the exact shortcut read. No real shortcut is created or consulted.
    [void][IO.Directory]::CreateDirectory($env:VIDEOENGINE_PROGRAMS_DIR)
    [IO.File]::WriteAllText((Join-Path $env:VIDEOENGINE_PROGRAMS_DIR 'VIDEOENGINE.lnk'),'fixture')
    function New-Object($ComObject) {
        if ($ComObject -ne 'WScript.Shell') { throw 'Unexpected object.' }
        $shell=[pscustomobject]@{}
        $shell|Add-Member ScriptMethod CreateShortcut {
            if (!$script:shortcutTarget) { throw [UnauthorizedAccessException]::new() }
            return [pscustomobject]@{TargetPath=$script:shortcutTarget;Arguments=''}
        }
        return $shell
    }
    $script:shortcutTarget=$null
    Assert-Action 'denied legacy link' 'start'
    $script:shortcutTarget=Join-Path $root 'legacy\VIDEOENGINE.exe'
    Assert-Action 'missing legacy volume' 'start'
    Write-ProcessRecord (Join-Path $root 'legacy\server.json') $started
    Assert-Action 'running legacy install' '' '45678'
    [pscustomobject]@{passed=$true;checks=$script:checks;powershell=$PSVersionTable.PSVersion.ToString()}|ConvertTo-Json
} finally {
    foreach ($name in [Environment]::GetEnvironmentVariables('Process').Keys) {
        if (!$savedEnvironment.ContainsKey($name)) { [Environment]::SetEnvironmentVariable($name,$null,'Process') }
    }
    foreach ($name in $savedEnvironment.Keys) {
        if ([Environment]::GetEnvironmentVariable($name,'Process') -cne $savedEnvironment[$name]) {
            [Environment]::SetEnvironmentVariable($name,$savedEnvironment[$name],'Process')
        }
    }
    $item=Get-Item -LiteralPath $root
    if ($item.Parent.FullName -ne $parent -or $item.Name -ne $leaf -or
        ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'Unexpected test directory.' }
    Remove-Item -LiteralPath $item.FullName -Recurse -Force
}

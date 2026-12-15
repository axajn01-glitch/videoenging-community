# Shared by the installer and its per-installation launcher (Windows PowerShell 5.1).
function Get-VERegistryDirectory {
    if ($env:VIDEOENGINE_REGISTRY_DIR) { return [IO.Path]::GetFullPath($env:VIDEOENGINE_REGISTRY_DIR) }
    return (Join-Path $env:LOCALAPPDATA 'VIDEOENGINE/releases')
}

function Get-VEProgramsDirectory {
    if ($env:VIDEOENGINE_PROGRAMS_DIR) { return [IO.Path]::GetFullPath($env:VIDEOENGINE_PROGRAMS_DIR) }
    return [Environment]::GetFolderPath('Programs')
}

function Get-VEDesktopDirectory {
    if ($env:VIDEOENGINE_DESKTOP_DIR) { return [IO.Path]::GetFullPath($env:VIDEOENGINE_DESKTOP_DIR) }
    return [Environment]::GetFolderPath('DesktopDirectory')
}

function Get-VEChannel($Record) {
    if (!$Record.channel) { return 'stable' }
    if ($Record.channel -notin @('stable','preview')) { throw "未知的发行渠道 $($Record.channel)" }
    return [string]$Record.channel
}

function Get-VEEntryName($Channel) {
    if ($Channel -eq 'preview') { return 'VIDEOENGINE 测试版.lnk' }
    return 'VIDEOENGINE.lnk'
}

# Running a Windows launcher against an unavailable drive must not create a new
# workspace. File.Exists also returns false on permission errors.
function Test-VERecord($Path) {
    try { $attrs=[IO.File]::GetAttributes($Path) }
    catch [IO.FileNotFoundException],[IO.DirectoryNotFoundException] { return $false }
    catch { throw "无法访问原工作台记录，请先恢复磁盘或目录访问：$Path" }
    if ($attrs -band [IO.FileAttributes]::Directory) { throw "工作台记录应为文件：$Path" }
    return $true
}

function Read-VEActivation($Root, $Channel) {
    if (!$Root) { return }
    $path=Join-Path $Root 'active.json'
    if (!(Test-VERecord $path)) { return }
    $active=[IO.File]::ReadAllText($path) | ConvertFrom-Json
    if ((Get-VEChannel $active) -ne $Channel) { return }
    if ($active.slot -cnotmatch '^versions[/\\][a-f0-9]{24}$') { throw "安装目录中的版本记录无效：$Root" }
    $slot=Join-Path $Root $active.slot
    $receipt=[IO.File]::ReadAllText((Join-Path $slot 'install-receipt.json')) | ConvertFrom-Json
    if ($receipt.manifest -cnotmatch '^[0-9a-f]{64}$' -or $receipt.manifest.Substring(0,24) -cne (Split-Path $slot -Leaf) -or
        ($active.manifest -and $active.manifest -cne $receipt.manifest) -or
        $receipt.root -ne $slot -or !$receipt.version -or $receipt.version -cne $active.version) {
        throw "安装收据与激活记录不一致：$Root"
    }
    $work=Join-Path $Root 'workspace'
    $recovery=Join-Path $Root 'recovery'
    if ($active.workspace -or $active.recovery) {
        if (![IO.Path]::IsPathRooted($active.workspace) -or ![IO.Path]::IsPathRooted($active.recovery)) {
            throw "安装中的工作区或恢复位置无效：$Root"
        }
        $work=$active.workspace
        $recovery=$active.recovery
    }
    return [pscustomobject]@{root=$Root;slot=$active.slot;version=$active.version;manifest=$receipt.manifest;
        workspace=$work;recovery=$recovery;channel=$Channel;profile=$active.profile;gpu_uuid=$active.gpu_uuid;cache=$active.cache}
}

function Read-VEChannelRelease($Channel) {
    $file=Join-Path (Get-VERegistryDirectory) ($Channel+'.json')
    if (!(Test-VERecord $file)) { return }
    $r=[IO.File]::ReadAllText($file) | ConvertFrom-Json
    if ($r.channel -cne $Channel -or $r.manifest -cnotmatch '^[0-9a-f]{64}$' -or
        $r.slot -cnotmatch '^versions[/\\][a-f0-9]{24}$' -or (Split-Path $r.slot -Leaf) -cne $r.manifest.Substring(0,24) -or
        ![IO.Path]::IsPathRooted($r.root) -or ![IO.Path]::IsPathRooted($r.workspace) -or ![IO.Path]::IsPathRooted($r.recovery)) {
        throw "发行入口记录无效：$file"
    }
    return $r
}

function Assert-VEChannelBinding($Release) {
    $installed=Read-VEActivation $Release.root $Release.channel
    if (!$installed) { throw "找不到已登记的激活版本，请检查原安装目录：$($Release.root)" }
    if ($installed.manifest -cne $Release.manifest) {
        # A process interruption may leave active.json ahead of the commit
        # point. Honor only the previous, independently verified receipt.
        $pending=Join-Path (Get-VERegistryDirectory) ($Release.channel+'-pending.json')
        if (!(Test-VERecord $pending)) { throw '发行入口与当前安装版本不一致。' }
        $txn=[IO.File]::ReadAllText($pending)|ConvertFrom-Json
        $oldSlot=Join-Path $Release.root $Release.slot
        $receipt=[IO.File]::ReadAllText((Join-Path $oldSlot 'install-receipt.json'))|ConvertFrom-Json
        if ($txn.root -ne $Release.root -or $txn.previous -cne $Release.manifest -or
            $txn.next -cne $installed.manifest -or $receipt.manifest -cne $Release.manifest -or
            $receipt.root -ne $oldSlot -or $receipt.version -cne $Release.version) {
            throw '未完成升级的记录与原安装回执不符。'
        }
    } elseif ($installed.version -cne $Release.version -or $installed.gpu_uuid -ne $Release.gpu_uuid -or
              $installed.profile -ne $Release.profile) {
        throw '发行入口和当前安装的版本或硬件配置不一致。'
    }
    $active=[IO.File]::ReadAllText((Join-Path $Release.root 'active.json')) | ConvertFrom-Json
    if (($installed.workspace -ne $Release.workspace -or $installed.recovery -ne $Release.recovery) -and
        ($active.workspace -or $active.recovery -or
         (Split-Path $Release.workspace -Leaf) -ne 'workspace' -or
         $Release.recovery -ne (Join-Path (Split-Path $Release.workspace -Parent) 'recovery'))) {
        throw '工作区与当前安装的记录不一致，已保留原项目。'
    }
}

function Get-VEWorkspaceIdentity($Release) {
    # The recovery UI may have selected a restored workspace elsewhere.
    # The requested home in the channel remains the original default.
    $path=Join-Path $Release.recovery 'active.json'
    if (Test-VERecord $path) {
        try { $selected=[IO.File]::ReadAllText($path)|ConvertFrom-Json }
        catch { $selected=$null }
        if (![IO.Path]::IsPathRooted($selected.home) -or $selected.id -cnotmatch '^[a-f0-9]{32}$') {
            # Python will offer recovery for malformed records. Do not
            # substitute an unverified path when matching a live service.
            return [pscustomobject]@{path=$Release.workspace;id=$null}
        }
        return [pscustomobject]@{path=$selected.home;id=$selected.id}
    }
    $marker=Join-Path $Release.workspace 'workspace-id.json'
    $db=Join-Path $Release.workspace 'workspace.sqlite3'
    if (Test-VERecord $marker) {
        try { $wid=([IO.File]::ReadAllText($marker) | ConvertFrom-Json).id } catch { $wid=$null }
        # Keep recovery pages accessible for unreadable metadata. A valid
        # marker also binds a live service when the selection is absent.
        if ($wid -cmatch '^[a-f0-9]{32}$') {
            return [pscustomobject]@{path=$Release.workspace;id=$wid}
        }
    } elseif (!(Test-VERecord $db) -and
        ![IO.Directory]::Exists((Join-Path $Release.recovery 'points')) -and
        ($Release.initialized -or (Test-VERecord (Join-Path $Release.root 'server.json')) -or
         !(Test-Path -LiteralPath (Split-Path $Release.workspace -Parent) -PathType Container))) {
        throw "原工作区与恢复记录暂不可用，已阻止新建空工作区。请检查 $($Release.workspace)"
    }
    return [pscustomobject]@{path=$Release.workspace;id=$null}
}

function Find-VEPreviousRelease($Root, $Channel) {
    $r=Read-VEChannelRelease $Channel
    if ($r) {
        Assert-VEChannelBinding $r
        [void](Get-VEWorkspaceIdentity $r)
        return $r
    }
    $r=Read-VEActivation $Root $Channel
    $shortcutRoot=$null
    # Respect an existing shortcut across roots. Never silently abandon its
    # projects for a clean database when the old drive is not mounted.
    $name=Get-VEEntryName $Channel
    foreach ($dir in @((Get-VEProgramsDirectory),(Get-VEDesktopDirectory))) {
        if (!$dir) { continue }
        $link=Join-Path $dir $name
        if (!(Test-VERecord $link)) { continue }
        $sc=(New-Object -ComObject WScript.Shell).CreateShortcut($link)
        if ($sc.Arguments -or [IO.Path]::GetFileName($sc.TargetPath) -ne 'VIDEOENGINE.exe') { continue }
        $existing=Read-VEActivation (Split-Path $sc.TargetPath -Parent) $Channel
        if (!$existing) { throw "原快捷方式对应的安装不可用，请检查原目录：$($sc.TargetPath)" }
        if ($r -and ($r.workspace -ne $existing.workspace -or $r.recovery -ne $existing.recovery)) {
            throw "现有入口指向不同工作区，请先核对项目位置：$($r.workspace) 和 $($existing.workspace)"
        }
        if ($shortcutRoot -and $existing.root -ne $shortcutRoot) {
            throw '开始菜单和桌面指向不同的安装位置，请先确认日常入口。'
        }
        $shortcutRoot=$existing.root
        $r=$existing
    }
    if ($r) { [void](Get-VEWorkspaceIdentity $r); return $r }
}

# Called under the per-channel switch lock. The service also checks the
# registry for admission, so an unambiguous installed activation must be
# republished before reusing or starting that service.
function Resolve-VEDailyRelease($Root,$Channel) {
    $r=Read-VEChannelRelease $Channel
    if ($r) {
        Assert-VEChannelBinding $r
        [void](Get-VEWorkspaceIdentity $r)
        return $r
    }
    $r=Find-VEPreviousRelease $Root $Channel
    if (!$r) { throw '安装记录无效，请检查原目录。' }
    if ($r.root -ne $Root) { throw '日常入口与所选安装不一致，请从原快捷方式打开工作台。' }
    # If another running service refers to a different project, preserve its
    # registration rather than taking the channel from it.
    $service=Get-VEChannelService $r
    if ($service -and $service.identity.manifest -cne $r.manifest) {
        throw '正在运行的版本与原安装入口不一致，请先核对并退出旧工作台。'
    }
    Write-VEChannelJson (Join-Path (Get-VERegistryDirectory) ($Channel+'.json')) $r
    return $r
}

function Write-VEChannelJson($Path, $Record) {
    $temp=$Path+'.'+[guid]::NewGuid().ToString('n')+'.tmp'
    $backup=$temp+'.backup'
    try {
        [IO.File]::WriteAllText($temp,($Record|ConvertTo-Json -Depth 16),[Text.UTF8Encoding]::new($false))
        if ([IO.File]::Exists($Path)) { [IO.File]::Replace($temp,$Path,$backup,$true) } else { [IO.File]::Move($temp,$Path) }
    } finally {
        if ([IO.File]::Exists($temp)) { [IO.File]::Delete($temp) }
        if ([IO.File]::Exists($backup)) { [IO.File]::Delete($backup) }
    }
}

function Get-VERunningService($Path) {
    if (!(Test-VERecord $Path)) { return }
    $r=[IO.File]::ReadAllText($Path) | ConvertFrom-Json
    if ([int]$r.port -lt 1 -or [int]$r.port -gt 65535 -or [int]$r.process -lt 1) { return }
    $proc=Get-Process -Id $r.process -ErrorAction SilentlyContinue
    if ($proc -and $proc.StartTime.ToUniversalTime().Ticks.ToString() -ceq [string]$r.started) { return $r }
}

function Get-VEServiceIdentity($Port) {
    try {
        $url='http://127.0.0.1:'+[int]$Port+'/api/release'
        $response=Invoke-WebRequest -UseBasicParsing -Uri $url -TimeoutSec 3 -MaximumRedirection 0
        $body=$response.Content|ConvertFrom-Json
        if ($response.StatusCode -ne 200 -or $body.managed -isnot [bool] -or !$body.managed -or
            $body.running.manifest -cnotmatch '^[a-f0-9]{64}$' -or
            !$body.running.version -or $body.running.channel -cnotin @('stable','preview') -or
            ![IO.Path]::IsPathRooted($body.workspace) -or $body.retired -isnot [bool] -or $body.current -isnot [bool]) { return }
        return [pscustomobject]@{manifest=$body.running.manifest;version=$body.running.version;channel=$body.running.channel;
            workspace=$body.workspace;id=$body.workspace_id;current=$body.current;retired=$body.retired;busy=$body.busy}
    } catch { return }
}

function Assert-VEServiceWorkspace($Identity,$Release) {
    $expected=Get-VEWorkspaceIdentity $Release
    if ($Identity.channel -cne $Release.channel -or $Identity.workspace -ne $expected.path -or
        ($expected.id -and $Identity.id -cne $expected.id)) {
        throw '同一渠道的工作台正在使用其他工作区。请保存并退出原工作台，再打开此项目。'
    }
}

function Get-VEChannelService($Release) {
    $running=Join-Path (Get-VERegistryDirectory) ('running-'+$Release.channel+'.json')
    $state=Join-Path $Release.root 'server.json'
    $found=$null
    foreach ($path in @($running,$state)) {
        $r=Get-VERunningService $path
        if (!$r) { continue }
        if ($found -and $found.record.process -eq $r.process -and $found.record.port -eq $r.port) {
            if ($r.manifest -cne $found.record.manifest -or $r.channel -cne $found.record.channel -or
                $r.version -cne $found.record.version) { throw '同一工作台的两份启动记录不一致。' }
            continue
        }
        $identity=Get-VEServiceIdentity $r.port
        if (!$identity) { throw '旧版工作台仍在运行，无法核对身份。请等制作完成并退出原工作台后重试。' }
        if ($r.manifest -cne $identity.manifest -or $r.channel -cne $identity.channel -or $r.version -cne $identity.version) {
            throw '运行中的工作台与启动记录不一致，请先退出原工作台。'
        }
        if ($identity.retired) { continue }
        Assert-VEServiceWorkspace $identity $Release
        if ($found) { throw '发现多个同渠道服务，请先退出旧工作台，避免重复启动。' }
        $found=[pscustomobject]@{record=$r;identity=$identity}
    }
    return $found
}

function Assert-VEUpgradeHandoff($Prior, $Manifest) {
    if (!$Prior) { return }
    $service=Get-VEChannelService $Prior
    if ($service -and ($service.identity.busy -isnot [bool] -or $service.identity.busy)) {
        throw '原工作台仍有任务或无法确认空闲状态，请等制作完成后再更新。旧版本无法提供状态时，请先退出工作台。'
    }
    if ($service -and $service.identity.manifest -eq $Manifest) {
        throw '此版本的工作台仍在运行，请直接使用原窗口。需要修复安装时请先退出工作台。'
    }
}

function Request-VEReleaseHandoff($Service,$Release) {
    $identity=$Service.identity
    Assert-VEServiceWorkspace $identity $Release
    if ($identity.manifest -ceq $Release.manifest) {
        if (!$identity.current -or $identity.retired -or $identity.version -cne $Release.version) {
            throw '当前工作台与激活版本不一致，已停止重复启动。'
        }
        return 'reuse'
    }
    if ($identity.busy -isnot [bool] -or $identity.busy) {
        throw '旧工作台仍有任务或无法确认空闲状态，暂不切换版本。'
    }
    $url='http://127.0.0.1:'+[int]$Service.record.port+'/api/release/retire'
    $body=@{target=$Release.manifest;workspace=$Release.workspace}|ConvertTo-Json
    try {
        $reply=Invoke-WebRequest -UseBasicParsing -Method Post -Uri $url -ContentType 'application/json' -Body ([Text.Encoding]::UTF8.GetBytes($body)) -TimeoutSec 15 -MaximumRedirection 0
        $receipt=$reply.Content|ConvertFrom-Json
        if ($reply.StatusCode -ne 200 -or $receipt.retired -isnot [bool] -or !$receipt.retired -or
            $receipt.workspace_id -cne $identity.id) { throw '交接回执无效。' }
    } catch { throw "旧工作台尚未交出项目，请等待正在进行的制作完成后重开。$($_.Exception.Message)" }
    return 'handed-off'
}

function Set-VEReleaseShortcuts($Release, $Prior, $Before) {
    $name=Get-VEEntryName $Release.channel
    $programs=Get-VEProgramsDirectory
    $desktop=Get-VEDesktopDirectory
    [IO.Directory]::CreateDirectory($programs) | Out-Null
    $exe=Join-Path $Release.root 'VIDEOENGINE.exe'
    $links=@((Join-Path $programs $name))
    $shell=New-Object -ComObject WScript.Shell
    if ($desktop -and [IO.Directory]::Exists($desktop)) {
        foreach ($path in [IO.Directory]::EnumerateFiles($desktop,'*.lnk')) {
            $sc=$shell.CreateShortcut($path)
            if (!$sc.Arguments -and ($sc.TargetPath -eq $exe -or
                ($Prior -and $sc.TargetPath -eq (Join-Path $Prior.root 'VIDEOENGINE.exe')))) { $links+=$path }
        }
    }
    foreach ($path in $links) {
        $Before[$path]=if ([IO.File]::Exists($path)) { ,[IO.File]::ReadAllBytes($path) } else { $null }
        $sc=$shell.CreateShortcut($path)
        $sc.TargetPath=$exe
        $sc.Arguments=''
        $sc.WorkingDirectory=$Release.root
        $sc.Description=([IO.Path]::GetFileNameWithoutExtension($name)+' '+$Release.version)
        $sc.Save()
        if ($shell.CreateShortcut($path).TargetPath -ne $exe) { throw "未能更新快捷方式：$path" }
    }
}

function Restore-VEEntryFile($Path,$Original) {
    if ($null -eq $Original) { [IO.File]::Delete($Path); return }
    $temp=$Path+'.'+[guid]::NewGuid().ToString('n')+'.restore'
    $backup=$temp+'.backup'
    try {
        [IO.File]::WriteAllBytes($temp,$Original)
        if ([IO.File]::Exists($Path)) { [IO.File]::Replace($temp,$Path,$backup,$true) }
        else { [IO.File]::Move($temp,$Path) }
    } finally {
        if ([IO.File]::Exists($temp)) { [IO.File]::Delete($temp) }
        if ([IO.File]::Exists($backup)) { [IO.File]::Delete($backup) }
    }
}

function Publish-VEActivation($Release, $InstallState, $Prior) {
    # The registry pointer is the commit point. Until it is replaced an upgraded
    # launcher continues to resolve the last release even if its own root changed.
    $registry=Get-VERegistryDirectory
    $recordFile=Join-Path $registry ($Release.channel+'.json')
    $before=[ordered]@{}
    $activeFile=Join-Path $Release.root 'active.json'
    $before[$activeFile]=if ([IO.File]::Exists($activeFile)) { ,[IO.File]::ReadAllBytes($activeFile) } else { $null }
    if ($Prior -and ![IO.File]::Exists($recordFile)) { Write-VEChannelJson $recordFile $Prior }
    $pending=$null
    if ($Prior) {
        if ($Prior.initialized -or (Test-VERecord (Join-Path $Prior.root 'server.json')) -or
            (Test-VERecord (Join-Path $Prior.recovery 'active.json'))) {
            $Release | Add-Member -NotePropertyName initialized -NotePropertyValue $true -Force
        }
        if ($Prior.root -eq $Release.root -and $Release.manifest -ne $Prior.manifest) {
            $pending=Join-Path $registry ($Release.channel+'-pending.json')
            Write-VEChannelJson $pending @{root=$Release.root;previous=$Prior.manifest;next=$Release.manifest}
        }
    }
    try {
        Write-VEChannelJson $activeFile $InstallState
        Set-VEReleaseShortcuts $Release $Prior $before
        Write-VEChannelJson $recordFile $Release
    } catch {
        $problem=$_.Exception.Message
        $failures=@()
        # Restore the activation first. One locked shortcut must not prevent
        # restoring any other entry. Keep the journal if the activation could
        # not be restored so the prior verified receipt remains selectable.
        foreach ($path in $before.Keys) {
            try { Restore-VEEntryFile $path $before[$path] }
            catch {
                if ($path -eq $activeFile) { $pending=$null }
                $failures+="$path ($($_.Exception.Message))"
            }
        }
        if ($failures.Count) { throw "$problem 部分入口未能还原，请核对：$($failures -join '、')" }
        throw
    } finally {
        if ($pending) { try { [IO.File]::Delete($pending) } catch { Write-Warning '未能清理本次切换标记。' } }
    }
}

# A local in-place upgrade on exFAT must not clone a working cache.
# Resolve only the enrolled predecessor of our own workspace, never an
# arbitrary cache path supplied by a global environment variable.
function Get-VERuntimeSlot($Release,$Slot) {
    $own=[IO.File]::ReadAllText((Join-Path $Release.root 'active.json'))|ConvertFrom-Json
    if (!$own.cache -and !$Release.cache) { return $Slot }
    $oldHash='0bfed3900e6f9e0aaaf4f66872f0ebbbacb8243975cd8773814e135bfcb5c960'
    $runtime='4a464053e0af5c03bce4ba8c8a23ad402fff74027c7155c7ec70f0b7a7d21b86'
    $priorRoot=Split-Path $Release.workspace -Parent
    $prior=Read-VEActivation $priorRoot 'stable'
    $priorSlot=Join-Path $priorRoot ('versions/'+$oldHash.Substring(0,24))
    $cache=Join-Path $priorSlot 'cache'
    $rec=[IO.File]::ReadAllText((Join-Path $Slot 'install-receipt.json'))|ConvertFrom-Json
    if ($Release.channel -cne 'stable' -or !$prior -or $prior.manifest -cne $oldHash -or
        $prior.workspace -ne $Release.workspace -or $prior.recovery -ne $Release.recovery -or
        $prior.gpu_uuid -ne $Release.gpu_uuid -or ($prior.profile -and $prior.profile -ne $Release.profile) -or
        $rec.shared_manifest -cne $oldHash -or $rec.shared_runtime -cne $runtime -or
        $own.cache -ne $cache -or $Release.cache -ne $cache -or $rec.cache -ne $cache -or
        $own.manifest -cne $Release.manifest -or $rec.manifest -cne $Release.manifest -or
        $rec.root -ne $Slot -or
        [IO.File]::ReadAllText((Join-Path $priorSlot ('state/'+$runtime+'.ok'))).Trim() -cne $runtime) {
        throw '原运行环境与共享回执不符。已保留原工作区，请先检查旧安装位置。'
    }
    foreach ($dir in @($priorRoot,(Join-Path $priorRoot 'versions'),$priorSlot,$cache)) {
        if ([IO.File]::GetAttributes($dir) -band [IO.FileAttributes]::ReparsePoint) { throw '共享目录被重定向，已停止。' }
    }
    $exe=Join-Path $cache 'h3-first-frame/runtime/venv/Scripts/python.exe'
    $stream=[IO.File]::OpenRead($exe)
    $hasher=[Security.Cryptography.SHA256]::Create()
    try { $expected=[BitConverter]::ToString($hasher.ComputeHash($stream)).Replace('-','') }
    finally { $stream.Dispose(); $hasher.Dispose() }
    if ($expected -ne '28d2965d061656abbe3a46100bd3342d1152185289445d489782a21a8cfe9b57') {
        throw '共享解释器与原安装不符，已保留原项目。'
    }
    return $priorSlot
}

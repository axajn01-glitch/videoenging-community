#requires -Version 5.1
[CmdletBinding()]
param([string]$InstallDirectory, [string]$ManifestPath, [switch]$Preview, [switch]$ObsoleteOnly,
      [switch]$FromWindows, [string]$ExpectedManifest)

$ErrorActionPreference = 'Stop'



# Helpers used for the current user's installed shortcut and runtime processes.
function Get-VEInstalledShortcutRoot {
    $programs = if ($env:VIDEOENGINE_PROGRAMS_DIR) { $env:VIDEOENGINE_PROGRAMS_DIR } else { [Environment]::GetFolderPath('Programs') }
    if (!$programs) { return }
    $link = [IO.Path]::Combine($programs, 'VIDEOENGINE.lnk')
    if (![IO.File]::Exists($link)) { return }
    if ([IO.File]::GetAttributes($link) -band [IO.FileAttributes]::ReparsePoint) { return }
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $null
    try {
        $shortcut = $shell.CreateShortcut($link)
        $target = [string]$shortcut.TargetPath
        if ($target -notmatch '^(?:[a-z]:\\|\\\\)' -or
            [IO.Path]::GetFileName($target) -ne 'VIDEOENGINE.exe' -or $shortcut.Arguments) { return }
        $folder = [IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($target))
        if (!$shortcut.WorkingDirectory -or
            [IO.Path]::GetFullPath($shortcut.WorkingDirectory).TrimEnd('\') -ne $folder) { return }
        return $folder
    } finally {
        if ($null -ne $shortcut) { [void][Runtime.InteropServices.Marshal]::ReleaseComObject($shortcut) }
        [void][Runtime.InteropServices.Marshal]::ReleaseComObject($shell)
    }
}

function Remove-VEInstalledShortcut([string]$Root) {
    $programs=if ($env:VIDEOENGINE_PROGRAMS_DIR) {$env:VIDEOENGINE_PROGRAMS_DIR} else {[Environment]::GetFolderPath('Programs')}
    $desktop=if ($env:VIDEOENGINE_DESKTOP_DIR) {$env:VIDEOENGINE_DESKTOP_DIR} else {[Environment]::GetFolderPath('DesktopDirectory')}
    $names=@((Join-Path $programs 'VIDEOENGINE.lnk'),(Join-Path $programs 'VIDEOENGINE 测试版.lnk'))
    if ($desktop -and [IO.Directory]::Exists($desktop)) { $names+=[IO.Directory]::GetFiles($desktop,'*.lnk') }
    $shell=New-Object -ComObject WScript.Shell
    $exe=Join-Path $Root 'VIDEOENGINE.exe'
    foreach ($path in $names) {
        if (![IO.File]::Exists($path) -or ([IO.File]::GetAttributes($path) -band [IO.FileAttributes]::ReparsePoint)) { continue }
        $sc=$shell.CreateShortcut($path)
        if (!$sc.Arguments -and $sc.TargetPath -eq $exe) { [IO.File]::Delete($path) }
    }
}

function Test-VEProcessCommand([string]$Root, [string[]]$Slots, [string]$Image,
                               [string]$Command, [bool]$RecordedServer) {
    if (!$Image) { return $false }
    $exe = [IO.Path]::GetFileName($Image)
    $python = $exe -in @('python.exe','pythonw.exe')
    $programPrefix = '^\s*(?:"[^"]+"|[^\s"]+)\s+'
    $localInterpreter=$false
    foreach ($slot in $Slots) {
        if ($Image.StartsWith(($slot+'\cache\'),[StringComparison]::OrdinalIgnoreCase)) { $localInterpreter=$true;break }
    }
    if ($localInterpreter -and $python -and $Command -match ($programPrefix + '-B\s+-m\s+videoengine\.app\s+--port\s+\d+\s+')) {
        if ($RecordedServer) { return $true }
        $data = [regex]::Escape([IO.Path]::Combine($Root, 'workspace'))
        $recovery = [regex]::Escape([IO.Path]::Combine($Root, 'recovery'))
        if ($Command -match "(?:^|\s)--data\s+\x22?$data\x22?(?=\s|$)" -and
            $Command -match "(?:^|\s)--recovery-dir\s+\x22?$recovery\x22?(?=\s|$)") { return $true }
    }
    foreach ($slot in $Slots) {
        $cache = [IO.Path]::Combine($slot, 'cache')
        if ($python) {
            $interp = [IO.Path]::Combine($cache, 'h3-first-frame\runtime\venv\Scripts', $exe)
            if ($RecordedServer -and $Image -eq $interp -and !$Command) { return $true }
            $escapedCache = [regex]::Escape($cache + '\')
            $entry = '(?:h3-first-frame\\runtime\\ComfyUI|step2\\runtime\\ComfyUI|ming-image-0\.2\\runtime\\ComfyUI-[a-f0-9]{40})\\main\.py'
            $worker = [regex]::Escape([IO.Path]::Combine($slot, 'app\videoengine\comfy_worker.py'))
            $serviceCommand = $programPrefix + "(?:-u\s+|-B\s+-u\s+\x22?$worker\x22?\s+.+?\s+(?:execute|inspect)\s+)"
            if ($Command -match ($serviceCommand + "\x22?$escapedCache$entry\x22?(?=\s|$)") -and
                $Command -match "(?:^|\s)--models-directory\s+\x22?$escapedCache") { return $true }
        } elseif ($exe -in @('llama-server.exe','llama-completion.exe')) {
            $model = [regex]::Escape([IO.Path]::Combine($cache, 'step3\text\Qwen3-4B-Q4_K_M.gguf'))
            if ($Image -eq [IO.Path]::Combine($cache, 'step3\text\runtime', $exe) -and
                $Command -match "(?:^|\s)--model\s+\x22?$model\x22?(?=\s|$)") { return $true }
        } elseif ($exe -in @('ffmpeg.exe','ffprobe.exe') -and
                  $Image -eq [IO.Path]::Combine($cache, 'bin', $exe)) {
            $argumentsOnly = $Command -replace $programPrefix, ''
            foreach ($area in @($slot, [IO.Path]::Combine($Root,'workspace'), [IO.Path]::Combine($Root,'recovery'))) {
                $prefix = [regex]::Escape($area + '\')
                if ($argumentsOnly -match "(?:^|\s)\x22?$prefix") { return $true }
            }
        }
    }
    return $false
}

function Stop-VEInstallProcesses([string]$Root, [string[]]$Slots) {
    $state = $null
    $statePath = [IO.Path]::Combine($Root, 'server.json')
    if ([IO.File]::Exists($statePath) -and
        !([IO.File]::GetAttributes($statePath) -band [IO.FileAttributes]::ReparsePoint)) {
        try { $state = [IO.File]::ReadAllText($statePath) | ConvertFrom-Json -ErrorAction Stop }
        catch { $state = $null }
    }
    # Inspect a fresh handle, never terminate using a PID read from a file.
    $names = @('python','pythonw','llama-server','llama-completion','ffmpeg','ffprobe')
    for ($pass = 0; $pass -lt 4; $pass++) {
        $found = $false
        foreach ($proc in @(Get-Process -Name $names -ErrorAction SilentlyContinue)) {
            try {
                try {
                    $image = [string]$proc.MainModule.FileName
                    $ticks = $proc.StartTime.ToUniversalTime().Ticks.ToString()
                } catch { continue }
                if (!$image) { continue }
                $recorded = $null -ne $state -and $proc.Id -eq $state.process -and $ticks -ceq $state.started
                $localImage = $false
                foreach ($slot in $Slots) {
                    if ($image.StartsWith($slot + '\cache\', [StringComparison]::OrdinalIgnoreCase)) { $localImage = $true; break }
                }
                if (!$localImage -and $proc.ProcessName -notin @('python','pythonw')) { continue }
                # Hold the exact process throughout command-line lookup and termination;
                # Windows cannot recycle its process ID while this handle exists.
                try { $null = $proc.Handle } catch {
                    if ($localImage -and !$proc.HasExited) { throw "无法访问运行组件：$image。请先关闭它，再重试卸载。" }
                    continue
                }
                if ($proc.HasExited) { continue }
                $row = Get-CimInstance -ClassName Win32_Process -Filter ('ProcessId = ' + $proc.Id) -Property CommandLine -ErrorAction SilentlyContinue
                $line = if ($null -ne $row) { [string]$row.CommandLine } else { '' }
                if (!(Test-VEProcessCommand $Root $Slots $image $line $recorded)) {
                    if ($localImage -and !$proc.HasExited) {
                        throw "请先关闭正在使用此安装运行组件的程序，再重试卸载：$image（PID $($proc.Id)）"
                    }
                    continue
                }
                if ($proc.HasExited) { continue }
                if ($proc.HasExited -or $proc.StartTime.ToUniversalTime().Ticks.ToString() -cne $ticks) { continue }
                $found = $true
                try { $proc.Kill() } catch { if (!$proc.HasExited) { throw } }
                if (!$proc.WaitForExit(10000)) { throw "无法关闭本次测试安装的后台进程 $($proc.Id)。请关闭工作台后重试。" }
            } finally { $proc.Dispose() }
        }
        if (!$found) { return }
    }
    throw '本次安装的后台服务反复启动。请关闭安装窗口或正在运行的生成任务，然后重试。'
}


# Core functions are included in the standalone Windows PowerShell 5.1 uninstaller.
function Get-VEUninstallAttributes([string]$Path) {
    try { return [IO.File]::GetAttributes($Path) }
    catch [IO.FileNotFoundException] { return $null }
    catch [IO.DirectoryNotFoundException] { return $null }
}

function Assert-VEPlainPath([string]$Path, [bool]$Directory) {
    $attributes = Get-VEUninstallAttributes $Path
    if ($null -eq $attributes -or ($attributes -band [IO.FileAttributes]::ReparsePoint) -or
        ([bool]($attributes -band [IO.FileAttributes]::Directory) -ne $Directory)) {
        throw "安装记录中的文件或目录类型不符、缺失或为链接：$Path"
    }
}

function Get-VESafeUninstallRoot([string]$Path) {
    if ($Path -notmatch '^[a-z]:[\\/]' -or $Path.Substring(2).Contains(':') -or
        ($Path -split '[\\/]' | Where-Object { $_ -match '[. ]$' })) {
        throw "请选择本机 VIDEOENGINE 安装目录的完整路径。"
    }
    $full = [IO.Path]::GetFullPath($Path).TrimEnd('\')
    if ($full.Length -le 3) { throw '不能选择整个磁盘。' }
    $ancestor = [IO.DirectoryInfo]::new($full)
    while ($null -ne $ancestor) {
        Assert-VEPlainPath $ancestor.FullName $true
        $ancestor = $ancestor.Parent
    }
    foreach ($systemDirectory in @($env:USERPROFILE, $env:LOCALAPPDATA, $env:APPDATA, $env:ProgramData,
        $env:SystemRoot, $env:ProgramFiles, ${env:ProgramFiles(x86)}, [Environment]::GetFolderPath('DesktopDirectory'),
        [Environment]::GetFolderPath('MyDocuments'), [IO.Path]::GetTempPath().TrimEnd('\'))) {
        if ($systemDirectory -and $full -eq $systemDirectory.TrimEnd('\')) {
            throw "此位置是系统或个人目录，请选择应用的安装目录：$full"
        }
    }
    if ([IO.File]::Exists((Join-Path $full 'installer/setup.ps1')) -or
        ([IO.File]::Exists((Join-Path $full 'Setup.exe')) -and [IO.File]::Exists((Join-Path $full 'manifest.json')))) {
        throw '这是源码或安装介质目录。请改选安装时指定的目标文件夹。'
    }
    return $full
}

function Read-VEUninstallRecord([string]$Path) {
    Assert-VEPlainPath $Path $false
    return ([IO.File]::ReadAllText($Path, [Text.Encoding]::UTF8) | ConvertFrom-Json -ErrorAction Stop)
}

function Get-VEUninstallMedia([string]$ManifestPath) {
    $path = [IO.Path]::GetFullPath($ManifestPath)
    $media = [IO.Path]::GetDirectoryName($path)
    if ([IO.Path]::GetFileName($path) -ne 'manifest.json' -or
        ![IO.File]::Exists((Join-Path $media 'Setup.exe')) -or ![IO.File]::Exists((Join-Path $media 'installer/setup.ps1'))) {
        throw '请选择完整解压后与 Setup.exe 同目录的 manifest.json。'
    }
    $record = Read-VEUninstallRecord $path
    $roles = @($record.packages | ForEach-Object { $_.role })
    if ($record.schema -ne 1 -or !$record.version -or $roles.Count -ne 2 -or
        $roles -notcontains 'app' -or $roles -notcontains 'runtime') { throw '安装介质清单的格式或版本无效。' }
    foreach ($pkg in $record.packages) {
        $direct=($pkg.role -ceq 'runtime' -and $pkg.file -ceq 'runtime-plan.json' -and $pkg.format -ceq 'direct-v1' -and !$pkg.url)
        $archive=($pkg.file -eq ($pkg.role + '.zip') -and (!$pkg.format -or $pkg.format -eq 'zip'))
        if ((!$archive -and !$direct) -or $pkg.sha256 -notmatch '^[a-f0-9]{64}$' -or
            [long]$pkg.bytes -le 0) { throw '安装介质清单中的组件校验信息无效。' }
    }
    return [pscustomobject]@{Hash=(Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant(); Record=$record}
}

function Get-VEUninstallPlan {
    param([Parameter(Mandatory=$true)][string]$Root, [string]$ManifestPath, [switch]$ObsoleteOnly)
    $ErrorActionPreference = 'Stop'
    $root = Get-VESafeUninstallRoot $Root
    $versions = Join-Path $root 'versions'
    Assert-VEPlainPath $versions $true
    $activePath = Join-Path $root 'active.json'
    $active = $null
    if ($null -ne (Get-VEUninstallAttributes $activePath)) {
        $active = Read-VEUninstallRecord $activePath
        if ($active.slot -notmatch '^versions[/\\][a-f0-9]{24}$' -or !$active.version) { throw 'active.json 中的版本指向无效。' }
    }
    $media = if ($ManifestPath) { Get-VEUninstallMedia $ManifestPath }
    $slots = @()
    $identities = @()
    $versionLabels = @()
    $partial = @()
    $unverified = @()
    if ($ObsoleteOnly -and !$active) { throw '当前安装目录没有已激活的版本，无法仅清理过时版本。' }
    $hasWork = ($null -ne $active -and !$ObsoleteOnly)
    $activeFound = $false
    foreach ($slot in [IO.Directory]::EnumerateDirectories($versions)) {
        $id = [IO.Path]::GetFileName($slot)
        if ($id -notmatch '^[a-f0-9]{24}$') { continue }
        $isActive = $null -ne $active -and ($active.slot -replace '/','\') -eq "versions\$id"
        $attributes = Get-VEUninstallAttributes $slot
        if ($attributes -band [IO.FileAttributes]::ReparsePoint) {
            if ($isActive) { throw "当前版本目录是文件系统链接，无法安全卸载：$slot" }
            $unverified += $slot
            continue
        }
        $receiptPath = Join-Path $slot 'install-receipt.json'
        $version = $null
        $manifest = $null
        if ($null -ne (Get-VEUninstallAttributes $receiptPath)) {
            try { $receipt = Read-VEUninstallRecord $receiptPath }
            catch {
                if ($isActive) { throw }
                $unverified += $slot
                continue
            }
            if ($receipt.manifest -notmatch '^[a-f0-9]{64}$' -or $receipt.manifest.Substring(0,24) -ne $id -or
                $receipt.root -ne $slot -or $receipt.selfcheck -ne (Join-Path $slot 'selfcheck\verified.json') -or
                !$receipt.version -or $receipt.license_acceptance.accepted -ne $true -or
                $receipt.license_acceptance.manifest -ne $receipt.manifest) {
                if ($isActive) { throw "当前版本的安装收据与目标目录不匹配：$receiptPath" }
                $unverified += $slot
                continue
            }
            $version = $receipt.version
            $manifest = $receipt.manifest
        } elseif (!$ObsoleteOnly -and !$isActive -and $media -and $media.Hash.Substring(0,24) -eq $id) {
            # A matching marker can identify an interrupted installation, but never
            # proves that it is obsolete or that a version was fully installed.
            $state = Join-Path $slot 'state'
            if ($null -ne (Get-VEUninstallAttributes $state)) {
                Assert-VEPlainPath $state $true
                foreach ($pkg in $media.Record.packages) {
                    $marker = Join-Path $state ($pkg.sha256 + '.ok')
                    if ($null -eq (Get-VEUninstallAttributes $marker)) { continue }
                    Assert-VEPlainPath $marker $false
                    if (([IO.FileInfo]::new($marker)).Length -le 128 -and [IO.File]::ReadAllText($marker).Trim() -eq $pkg.sha256) {
                        $version = $media.Record.version
                        $manifest = $media.Hash
                        $partial += $slot
                        break
                    }
                }
            }
        }
        if (!$version) { $unverified += $slot; continue }
        if ($isActive) {
            if ($active.version -ne $version) { throw '当前版本号与安装收据不一致。' }
            if ($active.PSObject.Properties['manifest'] -and $active.manifest -ne $manifest) {
                throw '当前版本的完整清单摘要与安装收据不一致。'
            }
            $activeFound = $true
            if ($ObsoleteOnly) { continue }
        }
        $slots += $slot
        $identities += "$manifest|$isActive|$($partial -contains $slot)|$version"
        $versionLabels += "$version  ·  versions\$id"
        foreach ($name in @('app','cache','packages','state')) {
            if ($null -ne (Get-VEUninstallAttributes (Join-Path $slot $name))) { $hasWork = $true }
        }
    }
    if ($active -and !$activeFound) { throw '无法根据本次安装记录核对当前版本。' }
    if (!$slots.Count -and !$ObsoleteOnly) { throw '未找到与本目录匹配的安装收据或组件校验标记。' }
    return [pscustomobject]@{ Root=$root; Slots=$slots; HasWork=$hasWork; HasActive=($null -ne $active -and !$ObsoleteOnly)
        ActiveManifest=$active.manifest; VersionLabels=$versionLabels
        PartialSlots=$partial; UnverifiedSlots=$unverified; ScopeIdentity=(($identities | Sort-Object) -join ';') }
}

# A nonrecursive delete on a reparse point removes the link itself, never its destination.
# Use extended paths for the deeply nested Python environment on Windows PowerShell 5.1.
function Remove-VEUninstallEntry([string]$Path, [string]$Boundary) {
    if (!$Path.StartsWith($Boundary, [StringComparison]::OrdinalIgnoreCase)) { throw "待处理路径超出已核验的安装目录：$Path" }
    $attributes = Get-VEUninstallAttributes $Path
    if ($null -eq $attributes) { return }
    if (!($attributes -band [IO.FileAttributes]::Directory)) { [IO.File]::Delete($Path); return }
    if (!($attributes -band [IO.FileAttributes]::ReparsePoint)) {
        foreach ($child in [IO.Directory]::EnumerateFileSystemEntries($Path)) {
            Remove-VEUninstallEntry $child $Boundary
        }
    }
    [IO.Directory]::Delete($Path,$false)
}

function Assert-VEUninstallDataSafe($Slots, $Workspace, $Recovery) {
    # A recovered copy may have a new location outside the registered home.
    # Check both during full removal and when clearing only older slots.
    $paths=@($Workspace,$Recovery)
    if ($Recovery) {
        $selection=Join-Path $Recovery 'active.json'
        if ($null -ne (Get-VEUninstallAttributes $selection)) {
            $record=Read-VEUninstallRecord $selection
            if (!$record.home -or ![IO.Path]::IsPathRooted($record.home)) {
                throw "无法核对恢复后的工作区位置，已停止清理：$selection"
            }
            $paths+=$record.home
        }
    }
    foreach ($path in $paths) {
        if (!$path) { continue }
        $full=[IO.Path]::GetFullPath($path).TrimEnd('\')
        if ($full.StartsWith('\\?\')) { $full=$full.Substring(4) }
        foreach ($slot in $Slots) {
            if ($full -eq $slot -or $full.StartsWith($slot+'\',[StringComparison]::OrdinalIgnoreCase)) {
                throw "工作区或恢复记录仍在此版本中，已保留原文件：$full"
            }
        }
    }
}

function Invoke-VEUninstall {
    param([Parameter(Mandatory=$true)][string]$Root, [string]$ManifestPath, [switch]$ObsoleteOnly, $ConfirmedPlan,
          [switch]$KeepCache, [string]$ExpectedManifest)
    $ErrorActionPreference = 'Stop'
    $plan = Get-VEUninstallPlan -Root $Root -ManifestPath $ManifestPath -ObsoleteOnly:$ObsoleteOnly
    if ($ExpectedManifest) { Assert-VERegisteredUninstall $plan $ExpectedManifest }
    if (!$plan.HasWork) { return $plan }
    if (!$ConfirmedPlan) { $ConfirmedPlan = $plan }
    $root = $plan.Root
    $locks = [Collections.Generic.List[IO.FileStream]]::new()
    try {
        $registry=if($env:VIDEOENGINE_REGISTRY_DIR){$env:VIDEOENGINE_REGISTRY_DIR}else{Join-Path $env:LOCALAPPDATA 'VIDEOENGINE/releases'}
        if ([IO.Directory]::Exists($registry)) {
            foreach ($channel in 'stable','preview') {
                foreach ($operation in 'install','switch') {
                    $gate=Join-Path $registry ($channel+'-'+$operation+'.lock')
                    try { $locks.Add([IO.File]::Open($gate,'OpenOrCreate','ReadWrite','None')) }
                    catch { throw '另一个安装器或启动器正在使用已登记的版本，请稍后再清理。' }
                }
            }
        }
        foreach ($name in @('setup.lock','launch.lock')) {
            $file = Join-Path $root $name
            if ($null -ne (Get-VEUninstallAttributes $file)) {
                Assert-VEPlainPath $file $false
                if (([IO.FileInfo]::new($file)).Length -ne 0) { throw "锁文件的内容与安装器记录不符：$file" }
            }
            try {
                $locks.Add([IO.FileStream]::new($file,[IO.FileMode]::OpenOrCreate,[IO.FileAccess]::ReadWrite,
                    [IO.FileShare]::None,4096,[IO.FileOptions]::DeleteOnClose))
            } catch {
                throw "无法独占安装或启动锁。请等安装器或工作台启动完成后重试：$file。$($_.Exception.Message)"
            }
        }
        $plan = Get-VEUninstallPlan -Root $Root -ManifestPath $ManifestPath -ObsoleteOnly:$ObsoleteOnly
        if ($ExpectedManifest) { Assert-VERegisteredUninstall $plan $ExpectedManifest }
        if ($plan.Root -ne $ConfirmedPlan.Root -or $plan.ScopeIdentity -ne $ConfirmedPlan.ScopeIdentity) {
            throw '确认后安装版本或清理范围已改变。请重新核对目录和版本。'
        }
        if (!$plan.HasWork) { return $plan }
        Assert-VEUninstallDataSafe $plan.Slots (Join-Path $root 'workspace') (Join-Path $root 'recovery')
        $activation=Join-Path $root 'active.json'
        if ($null -ne (Get-VEUninstallAttributes $activation)) {
            $active=Read-VEUninstallRecord $activation
            if ($ExpectedManifest -and $active.manifest -cne $ExpectedManifest) { throw '安装记录已改变，已停止卸载。' }
            Assert-VEUninstallDataSafe $plan.Slots $active.workspace $active.recovery
        }
        foreach ($channel in 'stable','preview') {
            $reg=Join-Path $registry ($channel+'.json')
            if (![IO.File]::Exists($reg)) { continue }
            $registered=Read-VEUninstallRecord $reg
            Assert-VEUninstallDataSafe $plan.Slots $registered.workspace $registered.recovery
            $dependencies = @()
            if ($registered.root -ne $root -or !$plan.HasActive) {
                $dependencies += @((Join-Path $registered.root $registered.slot), $registered.cache)
            }
            foreach ($slot in $plan.Slots) {
                foreach ($path in $dependencies) {
                    if (!$path) { continue }
                    $dep = [IO.Path]::GetFullPath($path).TrimEnd('\')
                    if ($dep -eq $slot -or $dep.StartsWith($slot+'\',[StringComparison]::OrdinalIgnoreCase)) {
                        throw "已登记的 $channel 版本仍引用此旧组件或项目数据：$dep"
                    }
                }
            }
        }
        $shared = Join-Path $root 'installer'
        if ($plan.HasActive -and $null -ne (Get-VEUninstallAttributes $shared)) { Assert-VEPlainPath $shared $true }
        Stop-VEInstallProcesses -Root $root -Slots $plan.Slots
        foreach ($slot in $plan.Slots) {
            Assert-VEPlainPath $slot $true
            $long = '\\?\' + $slot + '\'
            $payloads = @('app')
            if (!$KeepCache -or $plan.PartialSlots -notcontains $slot) { $payloads += 'packages' }
            if (!$KeepCache) { $payloads += 'cache' }
            foreach ($name in $payloads) { Remove-VEUninstallEntry ($long+$name) $long }
        }
        if ($plan.HasActive) {
            Remove-VEInstalledShortcut -Root $root
            foreach ($name in @('VIDEOENGINE.exe','server.json','workbench.log','workbench.stdout.log')) {
                $file = Join-Path $root $name
                if ($null -ne (Get-VEUninstallAttributes $file)) {
                    Assert-VEPlainPath $file $false
                    [IO.File]::Delete($file)
                }
            }
            if ([IO.Directory]::Exists($shared)) {
                foreach ($filename in @('open.ps1','channels.ps1')) {
                    $launcher = Join-Path $shared $filename
                    if ($null -ne (Get-VEUninstallAttributes $launcher)) {
                        Assert-VEPlainPath $launcher $false
                        [IO.File]::Delete($launcher)
                    }
                }
                if ([IO.Directory]::GetFileSystemEntries($shared).Length -eq 0) { [IO.Directory]::Delete($shared,$false) }
            }
        }
        foreach ($slot in $plan.Slots) {
            # A retained cache also needs its owner, runtime proof, transfer
            # receipts and markers for same-build reinstall. The app marker
            # alone cannot skip verification of the missing app files.
            if ($KeepCache) { continue }
            $long = '\\?\' + $slot + '\'
            $state = $long+'state'
            if ($plan.PartialSlots -contains $slot) {
                # Remove the installer markers only after every potentially large operation succeeded.
                foreach ($child in [IO.Directory]::GetFileSystemEntries($state)) {
                    if ([IO.Path]::GetFileName($child) -notmatch '^[a-f0-9]{64}\.ok$') { Remove-VEUninstallEntry $child $long }
                }
            }
            Remove-VEUninstallEntry $state $long
        }
        if ($plan.HasActive) {
            foreach ($name in @('active.json.previous','active.json.writing')) {
                $file = Join-Path $root $name
                if ($null -eq (Get-VEUninstallAttributes $file)) { continue }
                try { $pointer = Read-VEUninstallRecord $file } catch { continue }
                if ($pointer.slot -match '^versions[/\\][a-f0-9]{24}$' -and $pointer.version -and
                    $plan.Slots -contains [IO.Path]::GetFullPath((Join-Path $root $pointer.slot))) {
                    [IO.File]::Delete($file)
                }
            }
            [IO.File]::Delete((Join-Path $root 'active.json'))
            foreach ($name in 'stable','preview','running-stable','running-preview') {
                $reg=Join-Path $registry ($name+'.json')
                if ([IO.File]::Exists($reg) -and (Read-VEUninstallRecord $reg).root -eq $root) { [IO.File]::Delete($reg) }
            }
            if ($active.manifest -cmatch '^[a-f0-9]{64}$' -and
                (Get-Command -Name Remove-VEUninstallEntryPoints -CommandType Function -ErrorAction SilentlyContinue)) {
                Remove-VEUninstallEntryPoints -Root $root -Manifest $active.manifest
            }
        }
        return $plan
    } finally {
        foreach ($handle in $locks) { $handle.Dispose() }
    }
}



function Select-VETestInstallFolder([string]$Current) {
    $picker = [Windows.Forms.FolderBrowserDialog]::new()
    try {
        $picker.Description = '选择测试时在安装窗口填写的安装目录（通常内含 versions 文件夹）。'
        $picker.ShowNewFolderButton = $false
        if ($Current -and [IO.Directory]::Exists($Current)) { $picker.SelectedPath = $Current }
        if ($picker.ShowDialog() -eq 'OK') { return $picker.SelectedPath }
    } finally { $picker.Dispose() }
}

function Select-VETestMediaManifest {
    $picker = [Windows.Forms.OpenFileDialog]::new()
    try {
        $picker.Title = '选择同一次安装使用的发行清单（解压后的 Setup.exe 旁的 manifest.json）'
        $picker.Filter = '发行清单 (manifest.json)|manifest.json'
        $picker.CheckFileExists = $true
        if ($picker.ShowDialog() -eq 'OK') { return $picker.FileName }
    } finally { $picker.Dispose() }
}

function Find-VETestInstallFolder {
    $candidates = @()
    try { $candidates += Get-VEInstalledShortcutRoot } catch { }
    $candidates += @($PSScriptRoot, (Join-Path $env:LOCALAPPDATA 'VIDEOENGINE'),
        (Join-Path ([IO.Path]::GetDirectoryName($PSScriptRoot)) 'test-install'))
    foreach ($path in $candidates) {
        if ($path -and [IO.Directory]::Exists([IO.Path]::Combine($path, 'versions'))) { return $path }
    }
}

function Show-VEUninstallConfirmation($Plan, [bool]$OldOnly) {
    Add-Type -AssemblyName System.Drawing
    $form = [Windows.Forms.Form]::new()
    try {
        $action = if ($OldOnly) { '清理旧版' } else { '卸载' }
        $form.Text = 'videoenging · ' + $action
        $form.StartPosition = 'CenterScreen'
        $form.FormBorderStyle = 'FixedDialog'
        $form.MaximizeBox = $false
        $form.MinimizeBox = $false
        $form.BackColor = [Drawing.Color]::White
        $form.Font = [Drawing.Font]::new('Microsoft YaHei UI',10)
        $form.AutoScaleDimensions = [Drawing.SizeF]::new(96,96)
        $form.AutoScaleMode = 'Dpi'
        $form.ClientSize = [Drawing.Size]::new(540,410)
        $title = [Windows.Forms.Label]::new()
        $title.SetBounds(24,18,492,36)
        $title.Font = [Drawing.Font]::new($form.Font.FontFamily,15,[Drawing.FontStyle]::Bold)
        $title.Text = if ($OldOnly) {'清理已替换的旧版本？'} else {'卸载 videoenging？'}
        $intro = [Windows.Forms.Label]::new()
        $intro.SetBounds(26,63,486,48)
        $intro.Text = '请先保存草稿并等待制作结束。继续后将关闭此安装的后台进程，移除下列版本的程序和安装临时文件。'
        $scope = [Windows.Forms.TextBox]::new()
        $scope.SetBounds(26,116,488,98)
        $scope.Multiline = $true
        $scope.ReadOnly = $true
        $scope.ScrollBars = 'Vertical'
        $scope.TabStop = $false
        $scope.BackColor = [Drawing.Color]::FromArgb(244,246,249)
        $scope.Text = (@($Plan.Root) + @($Plan.VersionLabels)) -join [Environment]::NewLine
        $drop = [Windows.Forms.CheckBox]::new()
        $drop.SetBounds(26,224,488,32)
        $drop.Text = '同时移除此安装专用的模型和运行组件'
        $drop.Checked = $false
        $drop.TabIndex = 1
        $hint = [Windows.Forms.Label]::new()
        $hint.SetBounds(26,263,488,76)
        $hint.ForeColor = [Drawing.Color]::FromArgb(65,77,93)
        $hint.Text = "默认保留模型和运行组件。移除后，再次安装可能需要重新下载。$([Environment]::NewLine)始终保留个人工作区、成片、恢复记录、验收记录和外部模型。"
        if (@($Plan.UnverifiedSlots).Count) { $hint.Text += ' 未核实的版本也将保留。' }
        $cancel = [Windows.Forms.Button]::new()
        $cancel.SetBounds(298,350,102,36)
        $cancel.Text = '取消'
        $cancel.DialogResult = 'Cancel'
        $cancel.TabIndex = 0
        $go = [Windows.Forms.Button]::new()
        $go.SetBounds(412,350,102,36)
        $go.Text = $action
        $go.ForeColor = [Drawing.Color]::FromArgb(166,43,37)
        $go.TabIndex = 2
        $go.Add_Click({
            if ($drop.Checked) {
                $choice = [Windows.Forms.MessageBox]::Show($form,
                    '已选择同时移除专用模型和运行组件。这些文件无法直接恢复，确定继续吗？',
                    $form.Text,'YesNo','Warning','Button2')
                if ($choice -ne 'Yes') { return }
            }
            $form.DialogResult = 'OK'
        })
        $form.Controls.AddRange([Windows.Forms.Control[]]@($title,$intro,$scope,$drop,$hint,$cancel,$go))
        $form.CancelButton = $cancel
        $form.ActiveControl = $cancel
        if ($form.ShowDialog() -ne 'OK') { return }
        return [pscustomobject]@{ KeepCache = !$drop.Checked }
    } finally { $form.Dispose() }
}

function Assert-VERegisteredUninstall($Plan, [string]$ExpectedManifest) {
    if ($ExpectedManifest -cnotmatch '^[0-9a-f]{64}$' -or !$Plan.HasActive -or
        $Plan.ActiveManifest -cne $ExpectedManifest) {
        throw '当前安装与卸载入口记录不一致。请从已安装的应用重新选择对应版本。'
    }
}

function Show-VETestUninstaller([string]$Root, [string]$Media, [switch]$ObsoleteOnly,
                                [switch]$Registered, [string]$ExpectedManifest) {
    if ($Registered -and (!$Root -or $Media -or $ObsoleteOnly -or !$ExpectedManifest)) {
        throw '请从已安装的应用中选择要卸载的版本。'
    }
    if (!$Registered -and $ExpectedManifest) { throw '仅已登记的卸载入口支持按版本卸载。' }
    Add-Type -AssemblyName System.Windows.Forms
    [Windows.Forms.Application]::EnableVisualStyles()
    $caption = 'VIDEOENGINE 版本清理'
    while ($true) {
        if (!$Root) { $Root = Select-VETestInstallFolder }
        if (!$Root) { return }
        $plan = $null
        $oldOnly=$ObsoleteOnly.IsPresent
        try { $plan = Get-VEUninstallPlan -Root $Root -ManifestPath $Media -ObsoleteOnly:$oldOnly }
        catch {
            if ($Registered) { throw }
            $reason = $_.Exception.Message
        }
        if ($Registered) { Assert-VERegisteredUninstall $plan $ExpectedManifest }

        if (!$Registered -and (!$plan -or @($plan.UnverifiedSlots).Count -gt 0) -and !$Media -and
            [IO.Directory]::Exists([IO.Path]::Combine($Root,'versions'))) {
            $decision = [Windows.Forms.MessageBox]::Show(
                ("有版本缺少可核实的安装收据。如果安装曾经中断，可用当时解压的发行清单识别。{0}{0}现在选择 Setup.exe 旁的 manifest.json 吗？{0}选择「否」将只处理已有收据能识别的版本。" -f [Environment]::NewLine),
                $caption, 'YesNoCancel', 'Question', 'Button2')
            if ($decision -eq 'Cancel') { return }
            if ($decision -eq 'Yes') {
                $Media = Select-VETestMediaManifest
                if (!$Media) { return }
                continue
            }
        }

        if (!$plan) {
            $pick = [Windows.Forms.MessageBox]::Show(
                ("无法核实此安装目录。{0}{1}{0}{0}要重新选择安装目录吗？" -f [Environment]::NewLine,$reason),
                $caption, 'YesNo', 'Warning', 'Button2')
            if ($pick -ne 'Yes') { return }
            $Root = Select-VETestInstallFolder $Root
            if (!$Root) { return }
            $Media = $null
            continue
        }
        if (!$Registered -and !$oldOnly -and $plan.HasActive -and $plan.Slots.Count -gt 1) {
            $decision=[Windows.Forms.MessageBox]::Show('本目录含当前版与旧版。是否仅清理已替换的旧版本？选择“否”将进入整个安装的卸载确认。',$caption,'YesNoCancel','Question','Button1')
            if ($decision -eq 'Cancel') { return }
            if ($decision -eq 'Yes') {
                $oldOnly=$true
                $plan=Get-VEUninstallPlan -Root $Root -ManifestPath $Media -ObsoleteOnly
            }
        }
        if (!$plan.HasWork) {
            if ($Registered) { throw '没有待卸载的已登记程序。' }
            $choose = [Windows.Forms.MessageBox]::Show(("此目录没有可核实且仍需卸载的测试组件。{0}{1}{0}{0}需要选择另一个安装目录吗？" -f [Environment]::NewLine,$plan.Root),
                $caption, 'YesNo', 'Information', 'Button2')
            if ($choose -ne 'Yes') { return }
            $Root = Select-VETestInstallFolder $Root
            if (!$Root) { return }
            $Media = $null
            continue
        }

        $consent = Show-VEUninstallConfirmation $plan $oldOnly
        if (!$consent) { return }
        Write-Host "正在移除已核实的组件，请保持窗口打开……"
        Invoke-VEUninstall -Root $plan.Root -ManifestPath $Media -ObsoleteOnly:$oldOnly -ConfirmedPlan $plan `
            -KeepCache:$consent.KeepCache -ExpectedManifest $ExpectedManifest | Out-Null
        $result = if ($oldOnly) { '旧版本清理完成。' } else { '卸载完成。' }
        $status = "{0}{1}{2}{1}{1}已保留个人工作区、恢复和验收记录。" -f $result,[Environment]::NewLine,$plan.Root
        if ($consent.KeepCache) { $status += ' 已保留本机模型和运行组件。' }
        if (@($plan.UnverifiedSlots).Count -gt 0) { $status += ' 未核实的版本目录已保留。' }
        [void][Windows.Forms.MessageBox]::Show($status, $caption, 'OK', 'Information')
        return
    }
}

if ($MyInvocation.InvocationName -ne '.') {
    try {
        if ($FromWindows) {
            if ($Preview -or $InstallDirectory -or $ManifestPath -or $ObsoleteOnly -or
                $ExpectedManifest -cnotmatch '^[a-f0-9]{64}$') { throw '无效的卸载入口。' }
            $homeRoot = [IO.Path]::GetDirectoryName($PSScriptRoot)
            . (Join-Path $PSScriptRoot 'uninstall-entry.ps1')
            Show-VETestUninstaller -Root $homeRoot -Registered -ExpectedManifest $ExpectedManifest
            return
        }
        if ($ExpectedManifest) { throw '请从已安装的应用中打开卸载入口。' }
        if ($Preview) {
            if (!$InstallDirectory) { throw '预览需要指定 -InstallDirectory。' }
            Get-VEUninstallPlan -Root $InstallDirectory -ManifestPath $ManifestPath -ObsoleteOnly:$ObsoleteOnly
        } else {
            $entry = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\installer\uninstall-entry.ps1'))
            if ([IO.File]::Exists($entry)) { . $entry }
            Show-VETestUninstaller $InstallDirectory $ManifestPath -ObsoleteOnly:$ObsoleteOnly
        }
    } catch {
        [Console]::Error.WriteLine($_.Exception.Message)
        if (!$Preview) {
            Add-Type -AssemblyName System.Windows.Forms
            [void][Windows.Forms.MessageBox]::Show($_.Exception.Message, '卸载未完成', 'OK', 'Error')
        }
        exit 1
    }
}

function Write-VEReport($Name, $Data) {
    $path = Join-Path $SessionDirectory $Name
    [IO.File]::WriteAllText($path, ($Data | ConvertTo-Json -Depth 16), $script:Utf8)
}

function Write-VEStatus([string]$Message) {
    $line = ((Get-Date -Format 'HH:mm:ss') + '  ' + ($Message -replace '[\r\n]+',' ') + [Environment]::NewLine)
    [IO.File]::AppendAllText((Join-Path $SessionDirectory 'status.log'), $line, $script:Utf8)
}

. (Join-Path $PSScriptRoot 'channels.ps1')

function Test-VEUserPause {
    if ([IO.File]::Exists((Join-Path $SessionDirectory 'pause.requested'))) {
        throw '安装已暂停。重新检查并安装到同一位置即可继续，已完成的下载与本次记录均已保存。'
    }
}

function Read-VEJson($Path) {
    if (!(Test-Path -LiteralPath $Path -PathType Leaf)) { throw "安装包缺少文件 $Path，请完整解压后重试。" }
    return ([IO.File]::ReadAllText($Path, [Text.Encoding]::UTF8) | ConvertFrom-Json)
}

function Resolve-VEChild([string]$Parent, [string]$Relative) {
    if (!$Relative -or [IO.Path]::IsPathRooted($Relative) -or $Relative.Contains(':') -or
        ($Relative -split '[/\\]' | Where-Object { $_ -eq '..' -or $_ -eq '.' })) {
        throw "安装清单包含无效的相对路径 $Relative"
    }
    $root = [IO.Path]::GetFullPath($Parent).TrimEnd('\') + '\'
    $full = [IO.Path]::GetFullPath([IO.Path]::Combine($root,$Relative))
    if (!$full.StartsWith($root, [StringComparison]::OrdinalIgnoreCase)) { throw "安装文件超出目标目录 $Relative" }
    return $full
}

function Get-VEFileHash($Path) {
    $stream=[IO.File]::OpenRead($Path)
    $hasher=[Security.Cryptography.SHA256]::Create()
    try { return ([BitConverter]::ToString($hasher.ComputeHash($stream))).Replace('-','').ToLowerInvariant() }
    finally { $hasher.Dispose(); $stream.Dispose() }
}

function Test-VEFile($Path, [long]$Bytes, $Sha) {
    if (!(Test-Path -LiteralPath $Path -PathType Leaf) -or (Get-Item -LiteralPath $Path).Length -ne $Bytes) { return $false }
    return ((Get-VEFileHash $Path) -eq $Sha)
}

function New-VETransferPath($Release, $Label) {
    $folder=Join-Path $Release.Slot 'state/transfers'
    [IO.Directory]::CreateDirectory($folder) | Out-Null
    return (Join-Path $folder ($Label + '-' + [guid]::NewGuid().ToString('n') + '.json'))
}

function Write-VELocalTransfer($Release, $Label, $Method, [long]$Bytes) {
    $record=@{kind=$Label;method=$Method;bytes=$Bytes;http_response_bytes=0;at=(Get-Date).ToUniversalTime().ToString('o')}
    [IO.File]::WriteAllText((New-VETransferPath $Release $Label),($record|ConvertTo-Json),$script:Utf8)
}

function Get-VERelease {
    $location = Join-Path $ReleaseDirectory 'manifest.json'
    $manifest = Read-VEJson $location
    if ($manifest.schema -ne 1 -or !$manifest.version) { throw '此版本的安装清单不兼容。' }
    $hash = Get-VEFileHash $location
    $slot = Join-Path (Join-Path $InstallDirectory 'versions') ($hash.Substring(0,24))
    $roles = @($manifest.packages | ForEach-Object { $_.role })
    if ($roles -notcontains 'runtime' -or $roles -notcontains 'app') { throw '安装清单需要 app 和 runtime 两类文件。' }
    $seen = @{}
    foreach ($pkg in $manifest.packages) {
        $direct = $pkg.format -ceq 'direct-v1'
        if ($direct -and ($pkg.role -cne 'runtime' -or $pkg.file -cne 'runtime-plan.json' -or $pkg.url -or
            $roles.Count -ne 2 -or $roles[0] -cne 'app' -or $roles[1] -cne 'runtime')) {
            throw '直取模式只接受本地 runtime-plan.json，且必须先校验应用。'
        }
        if ($pkg.role -notin @('app','runtime') -or !$pkg.file -or $seen.ContainsKey($pkg.file) -or
            $pkg.sha256 -notmatch '^[a-fA-F0-9]{64}$' -or [long]$pkg.bytes -le 0 -or [long]$pkg.expanded_bytes -le 0 -or
            ($pkg.format -and !$direct -and $pkg.format -ne 'zip')) { throw "安装文件条目无效 $($pkg.file)" }
        $seen[$pkg.file] = $true
        [void](Resolve-VEChild $ReleaseDirectory $pkg.file)
        if ($pkg.url -and (![Uri]::IsWellFormedUriString($pkg.url,[UriKind]::Absolute) -or ([Uri]$pkg.url).Scheme -ne 'https')) {
            throw "运行组件需要 HTTPS 下载地址 $($pkg.file)"
        }
    }
    return [pscustomobject]@{Manifest=$manifest; Sha256=$hash; Slot=$slot; Cache=(Join-Path $slot 'cache'); App=(Join-Path $slot 'app')}
}

function Get-VEInstalledEntry {
    # GUI shortcut only. Never return an installation result or publish a new receipt.
    $r = Get-VERelease
    $channel = Get-VEChannel $r.Manifest
    try {
        $prior = Find-VEPreviousRelease $InstallDirectory $channel
        if (!$prior -or $prior.manifest -cne $r.Sha256) { return }
        $installed = Read-VEActivation $prior.root $channel
    } catch { return }
    if (!$installed -or $installed.manifest -cne $r.Sha256 -or $installed.version -cne $r.Manifest.version -or
        $installed.slot.Replace('/','\') -ne $prior.slot.Replace('/','\')) { return }
    $base = $installed.root
    $slot = Join-Path $base $installed.slot
    $active = Read-VEJson (Join-Path $base 'active.json')
    if ($active.manifest -and $active.manifest -cne $r.Sha256) { return }
    $launcher = Join-Path $base 'VIDEOENGINE.exe'
    foreach ($path in @($launcher,(Join-Path $base 'installer/open.ps1'),(Join-Path $slot 'app/videoengine/app.py'),
            (Join-Path $slot 'state/service-ports.json'),(Join-Path $slot 'cache/h3-first-frame/runtime/venv/Scripts/python.exe'))) {
        if (![IO.File]::Exists($path)) { return }
    }
    if ((Get-VEFileHash $launcher) -ne (Get-VEFileHash (Join-Path $ReleaseDirectory 'Setup.exe'))) { return }
    foreach ($scriptFile in @('installer/open.ps1','installer/channels.ps1')) {
        $installedFile=Join-Path $base $scriptFile
        if (![IO.File]::Exists($installedFile) -or
            (Get-VEFileHash $installedFile) -ne (Get-VEFileHash (Join-Path $ReleaseDirectory $scriptFile))) { return }
    }
    foreach ($appPackage in @($r.Manifest.packages | Where-Object role -eq 'app')) {
        if (!(Test-VEAppFiles (Join-Path $slot 'app') $appPackage)) { return }
    }
    $receipt = Read-VEJson (Join-Path $slot 'install-receipt.json')
    $proofFile = Join-Path $slot 'selfcheck/verified.json'
    if ($receipt.selfcheck -ne $proofFile -or $receipt.license_acceptance.accepted -isnot [bool] -or
        !$receipt.license_acceptance.accepted -or $receipt.license_acceptance.manifest -cne $r.Sha256) { return }
    foreach ($pkg in @($r.Manifest.packages | Where-Object format -CEQ 'direct-v1')) {
        $plan=Read-VEDirectPlan $pkg
        $consent=$receipt.license_acceptance
        $deployed=[pscustomobject]@{Slot=$slot;Cache=(Join-Path $slot 'cache')}
        if ($consent.direct_accepted -isnot [bool] -or !$consent.direct_accepted -or
            $consent.direct_plan -cne $pkg.sha256 -or $consent.direct_notice -cne $plan.files.'installer/licenses/DIRECT.txt' -or
            !(Test-VEPackageComplete $deployed $pkg)) { return }
    }
    $proof = Read-VEJson $proofFile
    if ($proof.state -cne 'passed' -or $proof.video_sha256 -notmatch '^[a-f0-9]{64}$' -or
        (Get-VEFileHash (Join-Path $slot 'selfcheck/shot.mp4')) -ne $proof.video_sha256) { return }
    return [pscustomobject]@{Launcher=$launcher; Version=$installed.version; Manifest=$r.Sha256}
}

function Test-VEAppFiles($Directory, $Package) {
    # A receipt and a .ok file alone do not prove that the executable scripts
    # still match the verified application archive. Only scan this small ZIP.
    $file=Resolve-VEChild $ReleaseDirectory $Package.file
    if (!(Test-VEFile $file $Package.bytes $Package.sha256)) { return $false }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $archive=[IO.Compression.ZipFile]::OpenRead($file)
    try {
        [long]$expanded=0
        foreach ($entry in $archive.Entries) {
            if (!$entry.Name) { continue }
            $expanded+=$entry.Length
            if ($expanded -gt $Package.expanded_bytes) { return $false }
            $path=Resolve-VEChild $Directory $entry.FullName
            if (![IO.File]::Exists($path) -or ([IO.File]::GetAttributes($path) -band [IO.FileAttributes]::ReparsePoint)) {
                return $false
            }
            $stream=$entry.Open()
            $hasher=[Security.Cryptography.SHA256]::Create()
            try { $sha=([BitConverter]::ToString($hasher.ComputeHash($stream))).Replace('-','') }
            finally { $hasher.Dispose(); $stream.Dispose() }
            if (!(Test-VEFile $path $entry.Length $sha)) { return $false }
        }
        return ($expanded -eq $Package.expanded_bytes)
    } finally { $archive.Dispose() }
}

function Test-VEPackageComplete($Release,$Package) {
    $marker=Join-Path $Release.Slot ('state/' + $Package.sha256 + '.ok')
    if (!(Test-VERecord $marker) -or [IO.File]::ReadAllText($marker) -cne $Package.sha256) { return $false }
    if ($Package.role -eq 'app') { return (Test-VEAppFiles $Release.App $Package) }
    if ($Package.format -ceq 'direct-v1') {
        $path=Join-Path $Release.Slot 'state/direct-runtime.json'
        if (!(Test-VERecord $path)) { return $false }
        $proof=Read-VEJson $path
        if ($proof.method -ceq 'upstream') {
            if ($proof.receipt -cnotmatch '^runtime-[0-9a-f]{32}\.json$') { return $false }
            $transfer=Join-Path $Release.Slot ('state/transfers/'+$proof.receipt)
            if (!(Test-VERecord $transfer) -or (Get-VEFileHash $transfer) -cne $proof.receipt_sha256) { return $false }
        } elseif ($proof.method -cne 'local-archive' -or $proof.archive_sha256 -cne (Get-VELegacyPackage).sha256) { return $false }
        $python=Join-Path $Release.Cache 'h3-first-frame/runtime/venv/Scripts/python.exe'
        return ($proof.plan_sha256 -ceq $Package.sha256 -and $proof.passed -is [bool] -and $proof.passed -and
            $proof.python_sha256 -ceq (Get-VEDirectPythonHash) -and
            [IO.File]::Exists($python) -and (Get-VEFileHash $python) -ceq $proof.python_sha256)
    }
    return $true
}

# The hashed acquisition plan covers every executable helper, including any
# modules that Python could discover next to the entry point. It never stands
# in for the digest of the legacy bundled runtime.
function Read-VEDirectPlan($Package) {
    $file=Resolve-VEChild $ReleaseDirectory $Package.file
    if (!(Test-VEFile $file $Package.bytes $Package.sha256)) { throw '运行组件获取清单不完整或 SHA-256 不符。' }
    $plan=Read-VEJson $file
    $bound=@{}
    foreach ($item in $plan.files.PSObject.Properties) {
        $key=$item.Name
        if (($key -cne 'installer/licenses/DIRECT.txt' -and $key -cnotmatch '^installer/direct/(?:[A-Za-z0-9_-][A-Za-z0-9_.-]*/)*[A-Za-z0-9_.-]+$') -or
            $key -match '(\.| )(/|$)' -or $item.Value -cnotmatch '^[0-9a-f]{64}$' -or $bound.ContainsKey($key)) {
            throw "获取清单中的校验条目无效 $key"
        }
        $path=Resolve-VEChild $ReleaseDirectory $key
        if (([IO.File]::GetAttributes($path) -band [IO.FileAttributes]::ReparsePoint) -or (Get-VEFileHash $path) -cne $item.Value) {
            throw "获取组件校验不通过 $key"
        }
        $bound[$key]=$item.Value
    }
    foreach ($key in @('installer/direct/bootstrap.ps1','installer/direct/direct_runtime.py',
            'installer/direct/origins.json','installer/direct/origins.py','installer/licenses/DIRECT.txt')) {
        if (!$bound.ContainsKey($key)) { throw "组件获取清单缺少 $key" }
    }
    $dirs=[Collections.Generic.Stack[string]]::new()
    $dirs.Push('installer/direct')
    while ($dirs.Count) {
        $dir=$dirs.Pop()
        $path=Resolve-VEChild $ReleaseDirectory $dir
        if ([IO.File]::GetAttributes($path) -band [IO.FileAttributes]::ReparsePoint) { throw "组件目录被重定向 $dir" }
        foreach ($child in [IO.Directory]::EnumerateFileSystemEntries($path)) {
            $key=$dir+'/'+[IO.Path]::GetFileName($child)
            if ([IO.Directory]::Exists($child)) { $dirs.Push($key) }
            elseif (!$bound.ContainsKey($key)) { throw "组件目录发现未登记文件 $key，请重新完整解压至空目录。" }
        }
    }
    return $plan
}

function Get-VEDirectPythonHash { return '28d2965d061656abbe3a46100bd3342d1152185289445d489782a21a8cfe9b57' }

function Get-VELegacyPackage {
    # Optional user-owned media only. No URL, unsigned substitutions, or
    # reconstruction from the files of a running slot.
    return [pscustomobject]@{role='runtime';format='zip';file='runtime.zip';bytes=5934057930L;expanded_bytes=9207261103L;
        sha256='4a464053e0af5c03bce4ba8c8a23ad402fff74027c7155c7ec70f0b7a7d21b86'}
}

function Find-VEDirectLocalArchive($Release) {
    $option=Join-Path $SessionDirectory 'options.json'
    if ([IO.File]::Exists($option) -and (Read-VEJson $option).upstream_only) { return }
    $legacy=Get-VELegacyPackage
    $file=Join-Path $ReleaseDirectory $legacy.file
    if (Test-VERecord $file) {
        if (!(Test-VEFile $file $legacy.bytes $legacy.sha256)) { throw '同目录 runtime.zip 与已锁定版本不符，请将直取安装包解压至单独的空目录。' }
        return $file
    }
    return Find-VEArchiveCache $Release $legacy
}

# Applies to new installation sessions only. Keep historical launch receipts readable.
function Assert-VESetupRights($Consent) {
    if ($Consent.territory -isnot [string] -or $Consent.territory -cne 'allowed' -or
        $Consent.component_rights -isnot [bool] -or !$Consent.component_rights) {
        throw '安装前需在安装窗口确认许可地区以及组件取得和使用权。'
    }
}

function Assert-VEDirectConsent($Release,$Package,$Consent=$null) {
    if ($null -eq $Consent) { $Consent=Read-VEJson (Join-Path $SessionDirectory 'consent.json') }
    $plan=Read-VEDirectPlan $Package
    if ($consent.accepted -isnot [bool] -or !$consent.accepted -or $consent.manifest -cne $Release.Sha256 -or
        $consent.direct_plan -cne $Package.sha256 -or $consent.direct_notice -cne $plan.files.'installer/licenses/DIRECT.txt' -or
        $consent.direct_accepted -isnot [bool] -or !$consent.direct_accepted) {
        throw '安装前请确认第三方许可与联网获取说明。'
    }
    Assert-VESetupRights $Consent
}

function Resolve-VEInstalledRuntime($Record) {
    # A user-side entry handoff can keep the old verified runtime on exFAT.
    # Do not follow an arbitrary registry cache path, even for read-only reuse.
    $slot=Join-Path $Record.root $Record.slot
    if ($Record.cache) { return Get-VERuntimeSlot $Record $slot }
    return $slot
}

function Find-VEArchiveCache($Release, $Package) {
    if ($Package.role -ne 'runtime') { return }
    $option = Join-Path $SessionDirectory 'options.json'
    if ([IO.File]::Exists($option) -and (Read-VEJson $option).upstream_only) { return }
    $channel = Get-VEChannel $Release.Manifest
    $other = if ($channel -eq 'stable') { 'preview' } else { 'stable' }
    foreach ($record in @((Find-VEPreviousRelease $InstallDirectory $channel),(Read-VEChannelRelease $other))) {
        if (!$record) { continue }
        $slot = Resolve-VEInstalledRuntime $record
        if ($slot -eq $Release.Slot) { continue }
        $file = Join-Path $slot ('packages/' + $Package.sha256 + '.zip')
        if (Test-VEFile $file $Package.bytes $Package.sha256) { return $file }
    }
}

function Get-VEModelSources {
    $option = Join-Path $SessionDirectory 'options.json'
    if ([IO.File]::Exists($option) -and (Read-VEJson $option).upstream_only) { return $null }
    $channel=Get-VEChannel (Read-VEJson (Join-Path $ReleaseDirectory 'manifest.json'))
    $sources=@((Join-Path $ReleaseDirectory 'models'))
    $other=if ($channel -eq 'stable') { 'preview' } else { 'stable' }
    foreach ($r in @((Find-VEPreviousRelease $InstallDirectory $channel),(Read-VEChannelRelease $other))) {
        if ($r) { $sources+=(Join-Path (Resolve-VEInstalledRuntime $r) 'cache') }
    }
    $sources+=(Join-Path $env:USERPROFILE '.cache/VIDEOENGINE')
    $sources | Select-Object -Unique | Where-Object { [IO.Directory]::Exists($_) }
    return $null
}

function Test-VEHardLink($Source) {
    $probe = $null
    try {
        if (([IO.File]::GetAttributes($Source) -band [IO.FileAttributes]::ReadOnly) -ne 0) { return $false }
        [IO.Directory]::CreateDirectory($InstallDirectory) | Out-Null
        $probe = Join-Path $InstallDirectory ('.ve-link-' + [guid]::NewGuid().ToString('n'))
        New-Item -ItemType HardLink -Path $probe -Target $Source -ErrorAction Stop | Out-Null
        return $true
    } catch { return $false }
    finally { if ($probe -and [IO.File]::Exists($probe)) { [IO.File]::Delete($probe) } }
}

function Get-VELicenseRecords {
    foreach ($name in @('MiniMax-H3.txt','MiniMax-H3-Image.txt')) {
        $file = Join-Path (Join-Path $ReleaseDirectory 'installer/licenses') $name
        if (!(Test-Path -LiteralPath $file -PathType Leaf)) { throw "安装包缺少模型使用协议 $name" }
        [pscustomobject]@{file=$name; sha256=(Get-VEFileHash $file)}
    }
}

function Test-VEFFmpegFiles($Directory, $Manifest) {
    if (!$Directory -or @($Manifest.installed_files).Count -ne 4) { return $false }
    foreach ($entry in $Manifest.installed_files) {
        if (!(Test-VEFile (Resolve-VEChild $Directory $entry.path) $entry.bytes $entry.sha256)) { return $false }
    }
    return $true
}

function Get-VEInstallPlan {
    $r = Get-VERelease
    $issues = [Collections.Generic.List[string]]::new()
    $channel=Get-VEChannel $r.Manifest
    $existing=Join-Path $InstallDirectory 'active.json'
    if ([IO.File]::Exists($existing) -and (Get-VEChannel (Read-VEJson $existing)) -ne $channel) {
        $issues.Add('正式版和测试版需要分别安装在各自目录。请选择另一安装位置。')
    }
    $prior=Find-VEPreviousRelease $InstallDirectory $channel
    try { Assert-VEUpgradeHandoff $prior $r.Sha256 } catch { $issues.Add($_.Exception.Message) }
    $sources = @(Get-VEModelSources | Where-Object { $_ })
    [long]$additional = 0
    [long]$download = 0
    [long]$modelBytes = 0
    [long]$bundled = 0
    [long]$reused = 0
    $directPlan=$null
    $directNotice=$null
    [long]$directBytes=0
    foreach ($pkg in $r.Manifest.packages) {
        $file = Resolve-VEChild $ReleaseDirectory $pkg.file
        if ($pkg.format -ceq 'direct-v1') {
            $recipe=Read-VEDirectPlan $pkg
            $directPlan=$pkg.sha256
            $directNotice=$recipe.files.'installer/licenses/DIRECT.txt'
        }
        if (Test-VEPackageComplete $r $pkg) { continue }
        if ($prior -and $prior.manifest -ceq $r.Sha256 -and $prior.root -eq $InstallDirectory) {
            $issues.Add("当前使用的版本中 $($pkg.file) 的文件或部署记录不完整。请保留原目录，核对安装介质与恢复记录后再修复。")
        }
        $additional += [long]$pkg.expanded_bytes
        if ($pkg.format -ceq 'direct-v1') {
            $bundled += [long]$pkg.bytes
            if (Find-VEDirectLocalArchive $r) {
                $reused += [long](Get-VELegacyPackage).bytes
            } else {
                # Conservative first-install budget, including archives and
                # extraction scratch. Origin traffic can differ on retry.
                $directBytes=[math]::Max([long]12GB,[long]$recipe.download_estimate_bytes)
                $download += $directBytes
                $additional += $directBytes + [math]::Max([long]4GB,[long]$recipe.staging_reserve_bytes)
            }
            continue
        }
        if (Test-Path -LiteralPath $file -PathType Leaf) {
            if ((Get-Item -LiteralPath $file).Length -ne [long]$pkg.bytes) { $issues.Add("安装包文件不完整，请重新取得 $($pkg.file)。") }
            $bundled += [long]$pkg.bytes
        } elseif (Find-VEArchiveCache $r $pkg) {
            # Read the verified original archive in place, without copying it into the new slot.
            $reused += [long]$pkg.bytes
        } elseif (!$pkg.url) {
            $issues.Add("请将 $($pkg.file) 与 Setup.exe 一起完整解压。")
        } else {
            $saved = Join-Path $r.Slot ('packages/' + $pkg.sha256 + '.zip')
            if (!(Test-VEFile $saved $pkg.bytes $pkg.sha256)) {
                $left = [long]$pkg.bytes
                if (Test-Path -LiteralPath ($saved + '.part') -PathType Leaf) {
                    $part = (Get-Item -LiteralPath ($saved + '.part')).Length
                    if ($part -eq $left -and (Test-VEFile ($saved + '.part') $pkg.bytes $pkg.sha256)) {
                        $reused += $left
                        continue
                    }
                    if ($part -lt $left) { $left -= $part }
                }
                $download += $left
                $additional += $left
            }
        }
    }
    foreach ($name in @('models.json','ffmpeg-upstream.json')) {
        $manifest = Read-VEJson (Join-Path $ReleaseDirectory ('installer/' + $name))
        if ($name -eq 'ffmpeg-upstream.json') {
            if (Test-VEFFmpegFiles $r.Cache $manifest) { $reused += [long]$manifest.installed_bytes; continue }
            if (@($sources | Where-Object { Test-VEFFmpegFiles $_ $manifest } | Select-Object -First 1).Count) {
                $reused += [long]$manifest.installed_bytes
                $additional += [long]$manifest.installed_bytes
                continue
            }
        }
        foreach ($item in $manifest.files) {
            $modelBytes += [long]$item.bytes
            $target = Resolve-VEChild $r.Cache $item.path
            Write-VEStatus ('检查本地文件 ' + [IO.Path]::GetFileName($target))
            if (Test-VEFile $target $item.bytes $item.sha256) { $reused += [long]$item.bytes; continue }
            $left = [long]$item.bytes
            if (Test-Path -LiteralPath ($target + '.part') -PathType Leaf) {
                $part = (Get-Item -LiteralPath ($target + '.part')).Length
                if ($part -eq $left -and (Test-VEFile ($target + '.part') $item.bytes $item.sha256)) {
                    $reused += $left
                    continue
                }
                if ($part -lt $left) { $left -= $part }
            }
            # Match download.py: prefer a verified hard link over a copy from another volume.
            $from = $null
            $copies = @()
            foreach ($source in $sources) {
                $candidate=Resolve-VEChild $source $item.path
                if ($candidate -eq $target -or ![IO.File]::Exists($candidate) -or
                    (Get-Item -LiteralPath $candidate).Length -ne [long]$item.bytes) { continue }
                if (!(Test-VEHardLink $candidate)) { $copies += $candidate; continue }
                if (Test-VEFile $candidate $item.bytes $item.sha256) { $from=$candidate; break }
            }
            if ($from) { $reused += [long]$item.bytes; continue }
            foreach ($candidate in $copies) {
                if (Test-VEFile $candidate $item.bytes $item.sha256) { $from=$candidate; break }
            }
            if ($from) {
                $reused += [long]$item.bytes
                $additional += [long]$item.bytes
            } else {
                $additional += $left
                $download += $left
            }
        }
        if ($name -eq 'ffmpeg-upstream.json') {
            if (!$manifest.installed_bytes) { throw 'FFmpeg 清单缺少解压所需空间 installed_bytes。' }
            foreach ($entry in $manifest.installed_files) {
                if (!(Test-VEFile (Resolve-VEChild $r.Cache $entry.path) $entry.bytes $entry.sha256)) { $additional += [long]$entry.bytes }
            }
        }
    }
    # Leave room for the generated shot, model service logs and workspace.
    $reserve = 2GB
    $additional += $reserve
    $licenses = @(Get-VELicenseRecords)
    $hardware = Get-VEPreflight -InstallDirectory $InstallDirectory -DownloadBytes $download -RequiredFreeBytes $additional
    foreach ($issue in @($hardware.Issues)) { if ($issue) { $issues.Add([string]$issue) } }
    return [pscustomobject]@{Ready=($hardware.Ready -and $issues.Count -eq 0); Issues=$issues.ToArray(); Hardware=$hardware;
        Version=$r.Manifest.version; Channel=$channel; ManifestHash=$r.Sha256; Slot=$r.Slot; DownloadBytes=$download; RequiredFreeBytes=$additional;
        DirectPlan=$directPlan;DirectNotice=$directNotice;DirectDownloadEstimate=$directBytes;
        ModelAndToolBytes=$modelBytes; IncludedPackageBytes=$bundled; ReusedBytes=$reused; ModelSource=($sources -join ', '); WorkingReserveBytes=$reserve; Licenses=$licenses}
}
function Write-VEAtomicFile([string]$File, [string]$Text) {
    $temp = $File + '.writing'
    [IO.File]::WriteAllText($temp, $Text, $script:Utf8)
    if ([IO.File]::Exists($File)) { [IO.File]::Replace($temp, $File, ($File + '.previous'), $true) }
    else { [IO.File]::Move($temp, $File) }
}

function Get-VEProgressPercent([long]$CompletedBytes, [long]$TotalBytes) {
    return [math]::Round(100.0 * $CompletedBytes / [math]::Max([long]1, $TotalBytes), 1)
}

function Get-VEArchive($Release, $Package) {
    $local = Resolve-VEChild $ReleaseDirectory $Package.file
    if ([IO.File]::Exists($local)) {
        Write-VEStatus "正在校验 $($Package.file)"
        if (!(Test-VEFile $local $Package.bytes $Package.sha256)) { throw "$($Package.file) 的大小或 SHA-256 与清单不符，请重新取得该安装文件。" }
        Write-VELocalTransfer $Release $Package.role 'release-archive' $Package.bytes
        return $local
    }
    $previous = Find-VEArchiveCache $Release $Package
    if ($previous) {
        Write-VELocalTransfer $Release $Package.role 'verified-previous-archive' $Package.bytes
        return $previous
    }
    if (!$Package.url) { throw "找不到 $($Package.file)" }
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $dir = Join-Path $Release.Slot 'packages'
    [IO.Directory]::CreateDirectory($dir) | Out-Null
    $file = Join-Path $dir ($Package.sha256 + '.zip')
    if (Test-VEFile $file $Package.bytes $Package.sha256) { return $file }
    $part = $file + '.part'
    [long]$offset = 0
    if ([IO.File]::Exists($part)) { $offset = (Get-Item -LiteralPath $part).Length }
    if ($offset -gt 0 -and $offset -eq [long]$Package.bytes -and (Test-VEFile $part $Package.bytes $Package.sha256)) {
        if ([IO.File]::Exists($file)) { [IO.File]::Delete($file) }
        [IO.File]::Move($part,$file)
        return $file
    }
    if ($offset -ge [long]$Package.bytes) { $offset=0 }
    $req = [Net.HttpWebRequest]::Create([Uri]$Package.url)
    $req.Timeout = 60000
    $req.ReadWriteTimeout = 120000
    if ($offset -gt 0) { $req.AddRange([long]$offset) }
    Write-VEStatus "正在下载 $($Package.file)，已保存 $offset 字节"
    $res = $req.GetResponse()
    [long]$transferred=0
    try {
        if ($res.ResponseUri.Scheme -ne 'https') { throw '下载地址重定向到了非 HTTPS 端点。' }
        if ([int]$res.StatusCode -eq 200) { $offset = 0 }
        elseif ([int]$res.StatusCode -ne 206 -or $res.Headers['Content-Range'] -ne
                ("bytes {0}-{1}/{2}" -f $offset,([long]$Package.bytes-1),$Package.bytes)) { throw '下载服务器未返回与断点一致的内容范围。' }
        $stream = $res.GetResponseStream()
        $handle = [IO.File]::Open($part, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::Write,[IO.FileShare]::Read)
        try {
            $handle.SetLength($offset)
            $handle.Position = $offset
            $buffer = [byte[]]::new(1MB)
            $watch = [Diagnostics.Stopwatch]::StartNew()
            while (($n=$stream.Read($buffer,0,$buffer.Length)) -gt 0) {
                $transferred+=$n
                if ($handle.Position + $n -gt [long]$Package.bytes) { throw '下载结果超过清单文件大小。' }
                $handle.Write($buffer,0,$n)
                if ([IO.File]::Exists((Join-Path $SessionDirectory 'pause.requested'))) { throw '已按请求暂停。重新安装时将从已保存的下载位置继续。' }
                if ($watch.Elapsed.TotalSeconds -ge 4) {
                    Write-VEStatus ('下载 ' + $Package.file + '  ' + (Get-VEProgressPercent $handle.Position $Package.bytes) + '%')
                    $watch.Restart()
                }
            }
        } finally { $handle.Dispose(); $stream.Dispose() }
    } finally {
        $res.Dispose()
        $transfer=@{kind=$Package.role;method='https';file=$Package.file;http_response_bytes=$transferred;at=(Get-Date).ToUniversalTime().ToString('o')}
        [IO.File]::WriteAllText((New-VETransferPath $Release $Package.role),($transfer|ConvertTo-Json),$script:Utf8)
    }
    if (!(Test-VEFile $part $Package.bytes $Package.sha256)) { throw "$($Package.file) 尚未完整通过校验，请重新运行安装。" }
    if ([IO.File]::Exists($file)) { [IO.File]::Delete($file) }
    [IO.File]::Move($part,$file)
    return $file
}

function Get-VERuntimePeer($Release, $Package) {
    if ($Package.role -ne 'runtime') { return }
    $option = Join-Path $SessionDirectory 'options.json'
    if ([IO.File]::Exists($option) -and (Read-VEJson $option).upstream_only) { return }
    $old = Read-VEActivation $InstallDirectory (Get-VEChannel $Release.Manifest)
    if (!$old -or $old.manifest -eq $Release.Sha256) { return }
    $slot = Resolve-VEInstalledRuntime $old
    $marker = Join-Path $slot ('state/' + $Package.sha256 + '.ok')
    if ([IO.File]::Exists($marker) -and [IO.File]::ReadAllText($marker) -eq $Package.sha256) {
        return (Join-Path $slot 'cache')
    }
}

function Test-VEPrivateComponent($Source) {
    # Shared executables must belong to this account in its prior local slot.
    if (!$Source -or !$InstallDirectory) { return $false }
    try {
        $root=[IO.Path]::GetFullPath($InstallDirectory).TrimEnd([IO.Path]::DirectorySeparatorChar)
        $path=[IO.Path]::GetFullPath($Source)
        if (!$path.StartsWith(($root+'\versions\'),[StringComparison]::OrdinalIgnoreCase)) { return $false }
        $current=[Security.Principal.WindowsIdentity]::GetCurrent().User
        $owner=(Get-Acl -LiteralPath $path -ErrorAction Stop).GetOwner([Security.Principal.SecurityIdentifier])
        if (!$owner.Equals($current)) { return $false }
        while ($path -and $path.Length -ge $root.Length) {
            if ([IO.File]::GetAttributes($path) -band [IO.FileAttributes]::ReparsePoint) { return $false }
            $path=[IO.Path]::GetDirectoryName($path)
        }
        return $true
    } catch { return $false }
}

function New-VEVerifiedRuntimeLink($Source, $Entry, $Target) {
    # Never extract into a hard link. Hash the actual staged link against the
    # verified archive member, then publish by rename. Ordinary extraction is
    # always budgeted in full, including when NTFS sharing is unavailable.
    $link = $Target + '.link-' + [guid]::NewGuid().ToString('n')
    $created = $false
    try {
        if (![IO.File]::Exists($Source) -or !(Test-VEPrivateComponent $Source) -or
            ([IO.File]::GetAttributes($Source) -band ([IO.FileAttributes]::ReadOnly -bor [IO.FileAttributes]::ReparsePoint)) -or
            (Get-Item -LiteralPath $Source -ErrorAction Stop).Length -ne $Entry.Length) { return $false }
        New-Item -ItemType HardLink -Path $link -Target $Source -ErrorAction Stop | Out-Null
        $created = $true
        $stream = $Entry.Open()
        $hasher = [Security.Cryptography.SHA256]::Create()
        try { $sha = ([BitConverter]::ToString($hasher.ComputeHash($stream))).Replace('-','') }
        finally { $hasher.Dispose(); $stream.Dispose() }
        if ((Get-VEFileHash $link) -ne $sha) { return $false }
        [IO.File]::Move($link,$Target)
        return $true
    } catch { return $false }
    finally { if ($created -and [IO.File]::Exists($link)) { [IO.File]::Delete($link) } }
}

function Initialize-VEDirectCache($Release,$Package) {
    $slot=$Release.Slot
    $cache=$Release.Cache
    $state=Join-Path $slot 'state'
    $downloads=Join-Path $slot 'packages/direct'
    $owner=Join-Path $state 'direct-owner.json'
    foreach ($path in @($InstallDirectory,(Join-Path $InstallDirectory 'versions'),$slot,$state,$cache,
            (Join-Path $slot 'packages'),$downloads)) {
        if ([IO.Directory]::Exists($path) -and ([IO.File]::GetAttributes($path) -band [IO.FileAttributes]::ReparsePoint)) {
            throw "运行目录已被重定向，停止安装 $path"
        }
    }
    $channel=Get-VEChannel $Release.Manifest
    foreach ($entry in @((Read-VEActivation $InstallDirectory $channel),(Read-VEChannelRelease $channel))) {
        if ($entry -and (Join-Path $entry.root $entry.slot) -eq $slot) { throw '不可写入当前工作台正在使用的运行目录。' }
    }
    if (Test-VERecord $owner) {
        $old=Read-VEJson $owner
        if ($old.manifest -cne $Release.Sha256 -or $old.plan -cne $Package.sha256 -or $old.root -ne $slot) {
            throw '此目录中存在另一份安装记录，未覆盖已有运行组件。'
        }
    } else {
        foreach ($path in @($cache,$downloads)) {
            if ([IO.Directory]::Exists($path) -and @( [IO.Directory]::EnumerateFileSystemEntries($path) | Select-Object -First 1 ).Count) {
                throw "目标目录含未登记的文件，未覆盖任何组件 $path"
            }
        }
        Write-VEAtomicFile $owner (@{manifest=$Release.Sha256;plan=$Package.sha256;root=$slot}|ConvertTo-Json)
    }
    return $downloads
}

function Install-VEDirectRuntime($Release,$Package) {
    Assert-VEDirectConsent $Release $Package
    Test-VEUserPause
    $downloads=Initialize-VEDirectCache $Release $Package
    $local=Find-VEDirectLocalArchive $Release
    $python=Join-Path $Release.Cache 'h3-first-frame/runtime/venv/Scripts/python.exe'
    $proof=[ordered]@{plan_sha256=$Package.sha256;passed=$true;method='upstream'}
    if ($local) {
        Write-VEStatus '正在复用用户已有的完整运行包，保留原下载与安装。'
        $legacy=Get-VELegacyPackage
        Expand-VEPackage $Release $legacy
        $proof.method='local-archive'
        $proof.archive_sha256=$legacy.sha256
    } else {
        $path=Resolve-VEChild $ReleaseDirectory $Package.file
        $direct=Join-Path $ReleaseDirectory 'installer/direct'
        $pause=Join-Path $SessionDirectory 'pause.requested'
        $receipt=New-VETransferPath $Release 'runtime'
        Write-VEStatus '正在从官方来源获取并校验私有 Python。'
        $verified=& (Join-Path $direct 'bootstrap.ps1') -Root $Release.Cache -Downloads $downloads -Online
        if ($verified -isnot [string] -or $verified -ne $python -or ![IO.File]::Exists($python) -or
            (Get-VEFileHash $python) -cne (Get-VEDirectPythonHash)) {
            throw '未取得经过核验的私有 Python，原工作台未切换。'
        }
        Test-VEUserPause
        [void](Read-VEDirectPlan $Package)
        $opts=@('-I','-S','-B','-X','utf8',(Join-Path $direct 'direct_runtime.py'),'--cache',$Release.Cache,
            '--downloads',$downloads,'--plan',$path,'--online','--pause-file',$pause,'--receipt',$receipt)
        try { Invoke-VEChild $python $opts $direct '按上游锁定清单获取运行组件。请求暂停后将在组件间停止。' }
        catch { Test-VEUserPause; throw }
        $result=Read-VEJson $receipt
        if ($result.plan_sha256 -cne $Package.sha256 -or $result.passed -isnot [bool] -or !$result.passed) {
            throw '运行组件安装回执无效，未部署模型。'
        }
        $proof.receipt=[IO.Path]::GetFileName($receipt)
        $proof.receipt_sha256=Get-VEFileHash $receipt
    }
    $proof.python_sha256=Get-VEFileHash $python
    if ($proof.python_sha256 -cne (Get-VEDirectPythonHash)) {
        throw '已部署的解释器与锁定版本不匹配。'
    }
    Write-VEAtomicFile (Join-Path $Release.Slot 'state/direct-runtime.json') ($proof|ConvertTo-Json)
}

function Expand-VEPackage($Release, $Package) {
    $state = Join-Path $Release.Slot 'state'
    [IO.Directory]::CreateDirectory($state) | Out-Null
    $marker = Join-Path $state ($Package.sha256 + '.ok')
    if (Test-VEPackageComplete $Release $Package) { return }
    if ([IO.File]::Exists((Join-Path $Release.Slot 'install-receipt.json'))) {
        # The uninstaller deliberately retains receipts. A historical receipt
        # alone must not prevent installation after program files were removed.
        $channel=Get-VEChannel $Release.Manifest
        foreach ($record in @((Read-VEActivation $InstallDirectory $channel),(Read-VEChannelRelease $channel))) {
            if ($record -and (Join-Path $record.root $record.slot) -eq $Release.Slot) {
                throw "已安装版本的 $($Package.file) 校验未通过，未覆盖原版本。请先核对安装介质与恢复记录。"
            }
        }
    }
    if ($Package.format -ceq 'direct-v1') {
        Install-VEDirectRuntime $Release $Package
        Write-VEAtomicFile $marker $Package.sha256
        return
    }
    $file = Get-VEArchive $Release $Package
    $peer = Get-VERuntimePeer $Release $Package
    [long]$shared = 0
    $dest = if ($Package.role -eq 'app') { $Release.App } else { $Release.Cache }
    [IO.Directory]::CreateDirectory($dest) | Out-Null
    $longBase = if ($dest.StartsWith('\\')) { '\\?\UNC\' + $dest.Substring(2).TrimEnd('\') } else { '\\?\' + $dest.TrimEnd('\') }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    Add-Type -AssemblyName System.IO.Compression
    $zip = [IO.Compression.ZipFile]::OpenRead($file)
    try {
        [long]$expanded = 0
        foreach ($entry in $zip.Entries) {
            if ($entry.Name) { $expanded += $entry.Length }
            if ($expanded -gt [long]$Package.expanded_bytes) { throw "$($Package.file) 解压大小超过清单。" }
        }
        $watch = [Diagnostics.Stopwatch]::StartNew()
        [long]$done = 0
        foreach ($entry in $zip.Entries) {
            $name = $entry.FullName.TrimEnd('/','\')
            if (!$name) { continue }
            if ([IO.Path]::IsPathRooted($name) -or $name.Contains(':') -or
                $name -match '(^|[/\\])(\.|\.\.|[^/\\]*[. ])([/\\]|$)') { throw "ZIP 路径无效 $name" }
            $target = $longBase + '\' + $name.Replace('/','\')
            if (!$entry.Name) { [IO.Directory]::CreateDirectory($target) | Out-Null; continue }
            [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($target)) | Out-Null
            $linked = $false
            if ($peer -and $entry.Length -ge 16MB -and $name.EndsWith('.dll',[StringComparison]::OrdinalIgnoreCase) -and
                ![IO.File]::Exists($target)) {
                $linked = New-VEVerifiedRuntimeLink ([IO.Path]::Combine($peer,$name)) $entry ([IO.Path]::Combine($dest,$name))
            }
            if ($linked) { $shared += $entry.Length }
            else {
                $tmp = [IO.Path]::Combine([IO.Path]::GetDirectoryName($target),([guid]::NewGuid().ToString('n') + '.ve-extracting'))
                $previous = $tmp + '.previous'
                try {
                    [IO.Compression.ZipFileExtensions]::ExtractToFile($entry,$tmp,$false)
                    if ([IO.File]::Exists($target)) {
                        [IO.File]::Replace($tmp,$target,$previous,$true)
                        [IO.File]::Delete($previous)
                    }
                    else { [IO.File]::Move($tmp,$target) }
                } finally { if ([IO.File]::Exists($tmp)) { [IO.File]::Delete($tmp) } }
            }
            $done += $entry.Length
            if ($watch.Elapsed.TotalSeconds -ge 4) {
                Test-VEUserPause
                Write-VEStatus ('部署 ' + $Package.file + '  ' + (Get-VEProgressPercent $done $expanded) + '%')
                $watch.Restart()
            }
        }
    } finally { $zip.Dispose() }
    if ($Package.role -eq 'app' -and !(Test-VEAppFiles $Release.App $Package)) {
        throw '应用程序解压后的文件与清单不一致，保留原工作台，请检查磁盘后重试。'
    }
    if ($shared) { Write-VELocalTransfer $Release 'runtime' 'verified-dll-hardlink' $shared }
    Write-VEAtomicFile $marker $Package.sha256
}

function ConvertTo-VEArgumentString([string[]]$Values) {
    # Windows paths cannot include double quotes. Our arguments are switches and paths to files/directories.
    $quoted = foreach ($value in $Values) {
        if ($value.Contains('"') -or $value.EndsWith('\')) { throw "参数路径无效 $value" }
        '"' + $value + '"'
    }
    return ($quoted -join ' ')
}

function Invoke-VEChild($Executable, [string[]]$Arguments, $WorkingDirectory, $Label) {
    Write-VEStatus $Label
    $id = [guid]::NewGuid().ToString('n')
    $stdout = Join-Path $SessionDirectory ($id + '.out')
    $stderr = Join-Path $SessionDirectory ($id + '.err')
    $argline = ConvertTo-VEArgumentString $Arguments
    $child = Start-Process -FilePath $Executable -ArgumentList $argline -WindowStyle Hidden -PassThru -WorkingDirectory $WorkingDirectory -RedirectStandardOutput $stdout -RedirectStandardError $stderr
    $processHandle = $child.Handle
    $previous = ''
    while (!$child.WaitForExit(1500)) {
        $last = @(Get-Content -LiteralPath $stdout -Encoding UTF8 -Tail 1 -ErrorAction SilentlyContinue)
        if ($last.Length -and $last[-1] -and $last[-1] -ne $previous) {
            $previous = $last[-1]
            Write-VEStatus $previous
        }
    }
    $exitCode=$child.ExitCode
    $child.Dispose()
    if ($null -eq $exitCode -or $exitCode -ne 0) {
        $text = (@(Get-Content -LiteralPath $stderr -Encoding UTF8 -Tail 5) -join ' ').Trim()
        if (!$text) { $text = (@(Get-Content -LiteralPath $stdout -Encoding UTF8 -Tail 3) -join ' ').Trim() }
        throw "$Label 未完成（退出码 $exitCode）。$text"
    }
}

function Test-VECompatReport($Report, $Hardware) {
    if ($Hardware.Profile -cne 'compat6-cu128' -or !$Hardware.Gpu.Uuid -or
        $Report.passed -isnot [bool] -or !$Report.passed -or
        $Report.profile -cne $Hardware.Profile -or $Report.gpu -ne $Hardware.Gpu.Uuid -or
        @($Report.checks).Count -ne 2 -or $Report.checks.backend -cnotcontains 'h3' -or
        $Report.checks.backend -cnotcontains 'ming') { return $false }
    foreach ($check in $Report.checks) {
        if ($check.torch -cne '2.10.0+cu128' -or $check.sdpa -isnot [bool] -or
            !$check.sdpa -or $null -eq $check.w4a8 -or $check.w4a8 -is [string] -or
            [double]::IsNaN([double]$check.w4a8) -or [Math]::Abs([double]$check.w4a8 - 256.0) -gt 0.25) { return $false }
    }
    return $true
}

function Assert-VEUnchangedEntry($Initial, $Current, $InitialIdentity=$null) {
    # Installation can run for hours. Do not adopt a different project at activation time.
    if (!$Initial -and !$Current) { return }
    if ($Initial -and $Current -and $Initial.manifest -ceq $Current.manifest -and
        $Initial.root -eq $Current.root -and $Initial.channel -eq $Current.channel -and
        $Initial.workspace -eq $Current.workspace -and $Initial.recovery -eq $Current.recovery) {
        if (!$InitialIdentity) { return }
        $actual=Get-VEWorkspaceIdentity $Current
        if ($InitialIdentity.path -eq $actual.path -and $InitialIdentity.id -ceq $actual.id) { return }
    }
    throw '安装期间日常入口或工作区发生了变化。已保留原项目和本次安装文件，请先核对原入口再继续。'
}

function Publish-VEInstalledEntry($Release, $InstallState, $Prior) {
    # Keep the launch files and activation records together under the channel switch lock.
    # Stage only the shared scripts and launcher. Never copy the runtime here.
    $shared = Join-Path $Release.root 'installer'
    [void][IO.Directory]::CreateDirectory($shared)
    if (([IO.File]::GetAttributes($shared) -band [IO.FileAttributes]::ReparsePoint)) {
        throw '安装入口目录是重定向路径，未替换原文件。'
    }
    $entries = [ordered]@{}
    foreach ($file in @('channels.ps1','open.ps1')) {
        $entries[(Join-Path $shared $file)] = Join-Path $PSScriptRoot $file
    }
    if ($Release.channel -eq 'preview') {
        $appDir = Join-Path (Join-Path $Release.root $Release.slot) 'app'
        $helper = Join-Path $appDir 'installer\uninstall-entry.ps1'
        if ([IO.File]::Exists($helper)) {
            $entries[(Join-Path $shared 'uninstall-entry.ps1')] = $helper
            $entries[(Join-Path $shared 'Uninstall-VIDEOENGINE.ps1')] = Join-Path $appDir 'tools\uninstall\Uninstall-VIDEOENGINE.ps1'
        }
    }
    $entries[(Join-Path $Release.root 'VIDEOENGINE.exe')] = Join-Path $ReleaseDirectory 'Setup.exe'
    $changes = [Collections.Generic.List[object]]::new()
    $committed = $false
    try {
        foreach ($dest in $entries.Keys) {
            $source = $entries[$dest]
            $hash = Get-VEFileHash $source
            $exists = [IO.File]::Exists($dest)
            if ($exists) {
                if ([IO.File]::GetAttributes($dest) -band [IO.FileAttributes]::ReparsePoint) {
                    throw "工作台入口是重定向路径，未替换 $dest"
                }
                if ((Get-VEFileHash $dest) -ceq $hash) { continue }
            }
            $temp = $dest+'.'+[guid]::NewGuid().ToString('n')
            $change = [pscustomobject]@{Target=$dest;Stage=$temp+'.stage';Backup=$temp+'.prior';Existed=$exists;Written=$false}
            $changes.Add($change)
            [IO.File]::Copy($source, $change.Stage, $false)
            if ((Get-VEFileHash $change.Stage) -cne $hash) { throw "入口文件写入校验失败 $dest" }
        }
        foreach ($change in $changes) {
            if ($change.Existed) { [IO.File]::Replace($change.Stage, $change.Target, $change.Backup, $true) }
            else { [IO.File]::Move($change.Stage, $change.Target) }
            $change.Written = $true
        }
        Publish-VEActivation $Release $InstallState $Prior
        $committed = $true
    } catch {
        $problem = $_.Exception.Message
        $failures = @()
        for ($i=$changes.Count-1; $i -ge 0; $i--) {
            $change = $changes[$i]
            if (!$change.Written) { continue }
            try {
                if ($change.Existed) {
                    [IO.File]::Replace($change.Backup, $change.Target, $change.Stage, $true)
                } else {
                    [IO.File]::Delete($change.Target)
                }
            } catch {
                $failures += "$($change.Target) ($($_.Exception.Message))"
            }
        }
        if ($failures.Count) { throw "$problem 部分入口未能还原，已保留同目录的 .prior 备份：$($failures -join '、')" }
        throw
    } finally {
        foreach ($change in $changes) {
            try {
                if ([IO.File]::Exists($change.Stage)) { [IO.File]::Delete($change.Stage) }
                if ($committed -and [IO.File]::Exists($change.Backup)) { [IO.File]::Delete($change.Backup) }
            } catch { Write-Warning "入口临时文件仍在 $($change.Target) 所在目录，请稍后核对。" }
        }
    }
}

function Open-VEInstallLock([string]$Path,[string]$BusyMessage) {
    try { return [IO.File]::Open($Path,'OpenOrCreate','ReadWrite','None') }
    catch {
        $reason=$_.Exception.GetBaseException()
        # Only Windows sharing / lock violations indicate another worker.
        if ($reason -is [IO.IOException] -and ($reason.HResult -band 65535) -in @(32,33)) {
            throw $BusyMessage
        }
        throw "无法写入安装锁 $Path，请检查目录、磁盘与写入权限。$($reason.Message)"
    }
}

function Install-VERelease {
    $began = (Get-Date).ToUniversalTime().ToString('o')
    $consent = Read-VEJson (Join-Path $SessionDirectory 'consent.json')
    $r = Get-VERelease
    $licenses = @(Get-VELicenseRecords)
    if ($consent.accepted -isnot [bool] -or !$consent.accepted -or $consent.manifest -ne $r.Sha256 -or
        $consent.h3 -ne $licenses[0].sha256 -or $consent.h3_image -ne $licenses[1].sha256) {
        throw '安装前请在窗口中阅读并确认两份 MiniMax 许可。'
    }
    $direct=@($r.Manifest.packages | Where-Object format -CEQ 'direct-v1')
    if ($direct.Count) { Assert-VEDirectConsent $r $direct[0] $consent }
    else { Assert-VESetupRights $consent }
    [IO.Directory]::CreateDirectory($InstallDirectory) | Out-Null
    $lock = $null
    $channelLock=$null
    $switchLock=$null
    $lock=Open-VEInstallLock (Join-Path $InstallDirectory 'setup.lock') '另一个安装进程正在使用这个目录，请在原窗口继续。'
    try {
        $registry=Get-VERegistryDirectory
        [IO.Directory]::CreateDirectory($registry) | Out-Null
        $channel=Get-VEChannel $r.Manifest
        $channelLock=Open-VEInstallLock (Join-Path $registry ($channel+'-install.lock')) '另一个安装器正在更新这个渠道，请等它完成。'
        $initialEntry = Find-VEPreviousRelease $InstallDirectory $channel
        $initialIdentity = if ($initialEntry) { Get-VEWorkspaceIdentity $initialEntry }
        $plan = Get-VEInstallPlan
        Write-VEReport 'plan.json' $plan
        if (!$plan.Ready) { throw ($plan.Issues -join [Environment]::NewLine) }
        Test-VEUserPause
        foreach ($pkg in $r.Manifest.packages) { Expand-VEPackage $r $pkg }
        $python = Join-Path $r.Cache 'h3-first-frame/runtime/venv/Scripts/python.exe'
        if (![IO.File]::Exists($python)) { throw '部署的运行时缺少 Python。请核对安装介质与运行组件的版本。' }
        . (Join-Path $r.App 'installer/environment.ps1')
        Set-VEInstalledEnvironment $r.Cache $python $plan.Hardware.Gpu.Uuid $r.Slot -RuntimeProfile $plan.Hardware.Profile
        Test-VEUserPause
        $nativeFile = Join-Path $r.Slot ('state/native-probe-' + [guid]::NewGuid().ToString('n') + '.json')
        $nativeScript = Join-Path $r.App 'installer/native_probe.py'
        Invoke-VEChild $python @('-I','-B','-X','utf8',$nativeScript,'--output',$nativeFile) $r.App '正在检查本地运行组件能否载入，尚未下载模型'
        $nativeReport = Read-VEJson $nativeFile
        if ($nativeReport.passed -isnot [bool] -or !$nativeReport.passed) {
            throw "运行组件未通过检查，已停止部署模型。请查看 $nativeFile"
        }
        $probeReport = $null
        if ($plan.Hardware.Profile -eq 'compat6-cu128') {
            Test-VEUserPause
            $probeFile = Join-Path $r.Slot 'state/compat-probe.json'
            $probeScript = Join-Path $r.App 'installer/compat_probe.py'
            Invoke-VEChild $python @('-I','-B','-X','utf8',$probeScript,'--output',$probeFile,'--prepare-slot') $r.App '6 GB 实验模式：正在验证 CUDA 12.8 及量化运算，尚未下载模型'
            $probeReport = Read-VEJson $probeFile
            if (!(Test-VECompatReport $probeReport $plan.Hardware)) {
                throw "6 GB 兼容测试未通过，已停止部署模型。请查看 $probeFile"
            }
        }
        $sources = @(Get-VEModelSources | Where-Object { $_ })
        $downloader = Join-Path $r.App 'installer/download.py'
        $mediaTool = Join-Path $r.App 'installer/ffmpeg_upstream.py'
        foreach ($name in @('models.json','ffmpeg-upstream.json')) {
            Test-VEUserPause
            $input = Join-Path $r.App ('installer/' + $name)
            if ((Get-VEFileHash $input) -ne (Get-VEFileHash (Join-Path $ReleaseDirectory ('installer/' + $name)))) {
                throw "安装前展示的下载清单与程序内版本不符 $name"
            }
            if ($name -eq 'ffmpeg-upstream.json') {
                $list = Read-VEJson $input
                if (Test-VEFFmpegFiles $r.Cache $list) {
                    Invoke-VEChild $python @('-I','-B','-u',$mediaTool,'--root',$r.Cache,'--verify-only') $r.App '核验已安装的视频导出组件'
                    Write-VELocalTransfer $r 'ffmpeg' 'already-installed' $list.installed_bytes
                    continue
                }
                $peer=Get-VERuntimePeer $r ($r.Manifest.packages | Where-Object role -eq 'runtime')
                $share=$peer -and (Test-VEFFmpegFiles $peer $list) -and
                    !@($list.installed_files | Where-Object { !(Test-VEPrivateComponent (Resolve-VEChild $peer $_.path)) }).Count
                $source=if ($share) { $peer } else { $sources | Where-Object { Test-VEFFmpegFiles $_ $list } | Select-Object -First 1 }
                if ($source) {
                    $mediaArgs=@('-I','-B','-u',$mediaTool,'--root',$r.Cache,'--source-root',$source)
                    if ($share) { $mediaArgs+='--share-installed' }
                    Invoke-VEChild $python $mediaArgs $r.App '从本地介质部署视频导出组件'
                    Write-VELocalTransfer $r 'ffmpeg' 'local-verified-files' $list.installed_bytes
                    continue
                }
            }
            $parameters = @('-I','-B','-u',$downloader,'--root',$r.Cache,'--manifest',$input,'--receipt',(New-VETransferPath $r ([IO.Path]::GetFileNameWithoutExtension($name))),
                '--pause-file',(Join-Path $SessionDirectory 'pause.requested'))
            foreach ($source in $sources) { $parameters += @('--source-root',$source) }
            $options=Join-Path $SessionDirectory 'options.json'
            if ([IO.File]::Exists($options) -and (Read-VEJson $options).upstream_only) { $parameters += '--upstream-only' }
            Invoke-VEChild $python $parameters $r.App "根据清单下载或复用 $name"
            if ($name -eq 'ffmpeg-upstream.json') {
                Invoke-VEChild $python @('-I','-B','-u',$mediaTool,'--root',$r.Cache) $r.App '配置有声视频导出组件'
            }
        }
        $self = Join-Path $r.Slot 'selfcheck'
        Test-VEUserPause
        # Downloads may have taken a long time. Re-check the daily workbench before using the GPU.
        $beforeCheck = Find-VEPreviousRelease $InstallDirectory $channel
        Assert-VEUnchangedEntry $initialEntry $beforeCheck $initialIdentity
        Assert-VEUpgradeHandoff $beforeCheck $r.Sha256
        $env:VIDEOENGINE_SELFCHECK_DIR = $self
        Invoke-VEChild $python @('-B','-u','-m','installer.selfcheck','--output',$self) $r.App '正在用本机模型生成自检短片'
        if (!(Test-Path -LiteralPath (Join-Path $self 'shot.mp4') -PathType Leaf) -or !(Test-Path -LiteralPath (Join-Path $self 'verified.json') -PathType Leaf)) {
            throw '模型自检没有产出已核验的短片。'
        }
        $clipProof = Read-VEJson (Join-Path $self 'verified.json')
        if ($clipProof.state -ne 'passed' -or (Get-VEFileHash (Join-Path $self 'shot.mp4')) -ne $clipProof.video_sha256) {
            throw '自检短片与生成回执不一致。'
        }
        $switchLock=Open-VEInstallLock (Join-Path $registry ($channel+'-switch.lock')) '工作台正在切换版本。请稍后继续安装以激活已经过自检的新版本。'
        $prior=Find-VEPreviousRelease $InstallDirectory $channel
        Assert-VEUnchangedEntry $initialEntry $prior $initialIdentity
        Assert-VEUpgradeHandoff $prior $r.Sha256
        $launcher = Join-Path $InstallDirectory 'VIDEOENGINE.exe'
        $active = [ordered]@{slot=('versions/' + (Split-Path $r.Slot -Leaf));version=$r.Manifest.version;channel=$channel;manifest=$r.Sha256;
            gpu_uuid=$env:VIDEOENGINE_GPU_UUID;profile=$plan.Hardware.Profile;installed=(Get-Date).ToUniversalTime().ToString('o')}
        [long]$networkBytes=0
        $details=@(Get-ChildItem -LiteralPath (Join-Path $r.Slot 'state/transfers') -Filter '*.json' -File | Sort-Object Name | ForEach-Object {
            $data=Read-VEJson $_.FullName
            $networkBytes+=[long]$data.http_response_bytes + [long]$data.totals.http_response_bytes
            [pscustomobject]@{file=$_.Name;detail=$data}
        })
        $receipt = [ordered]@{manifest=$r.Sha256;started=$began;finished=$active.installed;
            profile=$active.profile;native_probe=$nativeReport;compat_probe=$probeReport;
            seconds=([datetimeoffset]::Parse($active.installed)-[datetimeoffset]::Parse($began)).TotalSeconds;version=$r.Manifest.version;
            root=$r.Slot;initial_plan=$plan;license_acceptance=$consent;selfcheck=(Join-Path $self 'verified.json');
            transfer_scope='all transfer receipts retained for this release slot, including retries';http_response_bytes=$networkBytes;transfers=$details}
        if ($direct.Count) {
            $receipt.direct_runtime=Read-VEJson (Join-Path $r.Slot 'state/direct-runtime.json')
            $receipt.transfer_scope='sum of measured responses in slot receipts only; bootstrap and some origin responses may be unmeasured'
            $receipt.transfer_measurement_complete=($receipt.direct_runtime.method -ceq 'local-archive')
        }
        Write-VEAtomicFile (Join-Path $r.Slot 'install-receipt.json') ($receipt | ConvertTo-Json -Depth 16)
        $work=if ($prior) { $prior.workspace } else { Join-Path $InstallDirectory 'workspace' }
        $recovery=if ($prior) { $prior.recovery } else { Join-Path $InstallDirectory 'recovery' }
        $active['workspace']=$work
        $active['recovery']=$recovery
        $release=[pscustomobject]@{channel=$channel;root=$InstallDirectory;slot=$active.slot;manifest=$r.Sha256;
            version=$active.version;gpu_uuid=$active.gpu_uuid;profile=$active.profile;workspace=$work;recovery=$recovery}
        Publish-VEInstalledEntry $release $active $prior
        $uninstall = $false
        if ($release.channel -eq 'preview') {
            try {
                . (Join-Path $InstallDirectory 'installer\uninstall-entry.ps1')
                Register-VEUninstallEntryPoints -Root $InstallDirectory -Manifest $release.manifest -Version $release.version -Channel $release.channel
                $uninstall = $true
            } catch {
                Write-Warning "无法登记卸载入口。可从安装包的 tools\uninstall 进行卸载。$($_.Exception.Message)"
            }
        }
        Write-VEReport 'result.json' ([pscustomobject]@{Ready=$true; UninstallAvailable=$uninstall; Launcher=$launcher; SelfCheck=(Join-Path $self 'shot.mp4'); Receipt=(Join-Path $r.Slot 'install-receipt.json')})
        Write-VEStatus '安装和真实短镜头自检已完成。'
    } finally {
        if ($switchLock) { $switchLock.Dispose() }
        if ($channelLock) { $channelLock.Dispose() }
        if ($lock) { $lock.Dispose() }
    }
}

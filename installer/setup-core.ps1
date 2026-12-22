function Write-VEReport($Name, $Data) {
    $path = Join-Path $SessionDirectory $Name
    [IO.File]::WriteAllText($path, ($Data | ConvertTo-Json -Depth 16), $script:Utf8)
}

function Write-VEStatus([string]$Message) {
    $line = ((Get-Date -Format 'HH:mm:ss') + '  ' + ($Message -replace '[\r\n]+',' ') + [Environment]::NewLine)
    [IO.File]::AppendAllText((Join-Path $SessionDirectory 'status.log'), $line, $script:Utf8)
}

# Optional display snapshot. A failed UI write must not affect a transfer,
# its receipt, the install lock or the result returned to the user.
function Write-VEProgress([string]$Scope,[string]$State,[string]$Name,
                          [long]$Done=0,[long]$Total=0,[long]$Net=0) {
    if (!$SessionDirectory) { return }
    $stream=$null
    try {
        $file=Join-Path $SessionDirectory 'transfer.json'
        $temp=Join-Path $SessionDirectory ('progress-'+[guid]::NewGuid().ToString('n')+'.tmp')
        $snapshot=@{scope=$Scope;state=$State;name=$Name;index=1;count=1;done=$Done;total=$Total;net=$Net}
        $stream=[IO.File]::Open($temp,'CreateNew','Write','None')
        try {
            $data=[Text.Encoding]::UTF8.GetBytes(($snapshot|ConvertTo-Json -Compress))
            $stream.Write($data,0,$data.Length)
        } finally { $stream.Dispose() }
        if ([IO.File]::Exists($file)) {
            # Do not require NTFS backup streams on removable installation media.
            [IO.File]::Replace($temp,$file,[NullString]::Value)
        } else { [IO.File]::Move($temp,$file) }
    } catch {
        if ($stream -and [IO.File]::Exists($temp)) { try { [IO.File]::Delete($temp) } catch {} }
    }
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
    $stream=Invoke-VEInstallRetry { ,([IO.File]::OpenRead($Path)) }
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
    if ($manifest.delivery_revision -and ($manifest.channel -cne 'preview' -or
        $manifest.source_commit -cnotmatch '^[0-9a-f]{40}$')) { throw '安装介质通道或源码版本记录无效。' }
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
    $rMedia=Get-VERelease
    $sources=@((Join-Path $ReleaseDirectory 'models'))
    $other=if ($channel -eq 'stable') { 'preview' } else { 'stable' }
    foreach ($r in @((Find-VEPreviousRelease $InstallDirectory $channel),(Read-VEChannelRelease $other))) {
        if ($r) { $sources+=(Join-Path (Resolve-VEInstalledRuntime $r) 'cache') }
    }
    if ($rMedia.Manifest.delivery_revision) {
        foreach ($old in @(Get-VEHistorySlots $rMedia)) { $sources+=Join-Path $old 'cache' }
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


# Slots from published/qualified direct installers. An old record is a lookup
# hint only. No executable, marker, permission or active pointer is imported.
function Get-VEHistorySlots($Release) {
    if ($Release.Manifest.channel -cne 'preview') { return }
    $known=[ordered]@{
        '172dbb50f947dd3992c2941e7c5d168cfc42d919489271a7f705b995d2b7530c'='640aaa283bad158b27047fd405dc39e44dd9a053e8e0124550a231dfc63a325d'
        '8c039283fcf4b8dcf444a7fdebfb52bc38270d3331df916491f6e5f22b0afd35'='b196d5f0ea4238f0d5f3b468e2330c45ae4cd39663b3ba8f17bea24244da7674'
        '5369b2191b0b7b63642c5e4cad3cd6d0b62537ae05ffed1834d34236c8cb61dd'='f2d878c62b5d9a9b89ce263c400de90cb2224811a4bd1bff3e231c7ff7d9c0c9'
        '34eb17afa6514d8fd416ccf243b5738b9e5e9a3035ec170e67702854e6116ed3'='e778871ac9b8caac7b1d40c8b25629cae0d9eddbee13662f10acd5f5b5703f42'
    }
    if ($Release.OriginalSlot) { $known[$Release.Sha256]=$Release.Manifest.packages[1].sha256 }
    foreach ($hash in $known.Keys) {
        $dir=Join-Path $InstallDirectory ('versions/'+$hash.Substring(0,24))
        $file=Join-Path $dir 'state/direct-owner.json'
        if ($dir -eq $Release.Slot -or ![IO.File]::Exists($file)) { continue }
        try {
            Assert-VEPlainTree $file
            $owner=Read-VEJson $file
            if ($owner.root -ne $dir -or $owner.manifest -cne $hash -or $owner.plan -cne $known[$hash]) { continue }
            Assert-VEPlainTree (Join-Path $dir 'packages/direct')
            Assert-VEPlainTree (Join-Path $dir 'cache')
            $dir
        } catch { Write-VEStatus '旧记录不匹配或不可读，已保留原目录。' }
    }
}

function Assert-VEPlainTree([string]$Path) {
    $current=[IO.Path]::GetFullPath($Path)
    while ($current) {
        try { $attr=[IO.File]::GetAttributes($current) }
        catch [IO.FileNotFoundException],[IO.DirectoryNotFoundException] { $attr=0 }
        if ($attr -band [IO.FileAttributes]::ReparsePoint) { throw "安装路径存在重定向，已保留原文件。$current" }
        $current=[IO.Path]::GetDirectoryName($current)
    }
}

function Get-VEOptions {
    if ($SessionDirectory) {
        $path=Join-Path $SessionDirectory 'options.json'
        if ([IO.File]::Exists($path)) { return Read-VEJson $path }
    }
    return @{}
}

function Get-VEComponentPlan($Release) {
    $base=Join-Path $ReleaseDirectory 'installer/direct'
    $origins=Read-VEJson (Join-Path $base 'origins.json')
    $wheels=(Read-VEJson (Join-Path $base 'wheels.lock.json')).wheels
    $items=@($origins.cpython,$origins.llama)+@($origins.sources)+@($wheels)
    $dest=Join-Path $Release.Slot 'packages/direct'
    $folders=@($dest)
    if (!(Get-VEOptions).upstream_only) {
        foreach ($old in @(Get-VEHistorySlots $Release)) { $folders+=Join-Path $old 'packages/direct' }
    }
    foreach ($item in $items) {
        Test-VEUserPause
        $name=if ($item.ref) { ($item.repo.Split('/')[-1])+'-'+$item.ref+'.zip' }
            else { [Uri]::UnescapeDataString(([Uri]$item.url).Segments[-1]) }
        if ($name -cnotmatch '^[a-zA-Z0-9+_.-]+$' -or $name.StartsWith('.')) { throw '组件名称无效。' }
        $part=if ($item.dist_info) { $item.sha256+'.part' } else { $name+'.part' }
        # Wheel lock sizes describe the installed payload, not HTTP lengths.
        # Source ZIP metadata varies; budget up to the downloader's 128 MiB cap.
        [long]$estimate=if ($item.ref) {128MB} else {$item.bytes}
        [long]$limit=if ($item.dist_info) { $estimate+128MB } else { $estimate }
        $candidate=$null
        [long]$saved=0
        $complete=$false
        $output=$name
        foreach ($folder in $folders) {
            foreach ($leaf in @($name,$part)) {
                $path=Join-Path $folder $leaf
                if (![IO.File]::Exists($path)) { continue }
                Assert-VEPlainTree $path
                $size=([IO.FileInfo]$path).Length
                if (!$size -or $size -gt $limit) { continue }
                if ($item.sha256 -and (Get-VEFileHash $path) -ceq $item.sha256) {
                    $candidate=$path; $saved=$size; $complete=$true; $output=$name
                    break
                }
                if ($leaf -eq $name -and $item.ref) {
                    # Unpinned envelopes are checked against the exact source
                    # member list and group digest by origins.py before use.
                    $candidate=$path; $saved=$size; $output=$name
                    break
                }
                if ($leaf -eq $part -and $item.sha256 -and $size -gt $saved -and $size -lt $limit) {
                    $candidate=$path; $saved=$size; $output=$part
                }
            }
            if ($complete -or ($candidate -and $item.ref)) { break }
        }
        $local=$candidate -and [IO.Path]::GetDirectoryName($candidate) -eq $dest
        $need=if ($complete -or ($item.ref -and $candidate)) {0L} else {[Math]::Max(0L,$estimate-$saved)}
        [pscustomobject]@{Name=$name;Source=$candidate;Output=$output;Size=$saved;Verified=$complete;
            Copy=($candidate -and !$local);Remaining=$need;Hash=$item.sha256}
    }
}

function Copy-VEComponentPlan($Release,$Downloads) {
    [void][IO.Directory]::CreateDirectory($Downloads)
    foreach ($record in $Release.Components) {
        Test-VEUserPause
        if (!$record.Copy) { continue }
        $path=Resolve-VEChild $Downloads $record.Output
        if ([IO.File]::Exists($path)) {
            if (!$record.Verified) { continue }
            Assert-VEPlainTree $path
            if (Test-VEFile $path $record.Size $record.Hash) { continue }
            [IO.File]::Move($path,(Join-Path $Downloads ('damaged-'+[guid]::NewGuid().ToString('n'))))
        }
        $temp=$path+'.'+[guid]::NewGuid().ToString('n')+'.copy'
        Write-VEProgress 'runtime' 'copy' $record.Name
        try {
            Assert-VEPlainTree $record.Source
            [IO.File]::Copy($record.Source,$temp,$false)
            if ($record.Verified -and !(Test-VEFile $temp $record.Size $record.Hash)) { throw '旧归档在复制期间发生变化。' }
            [IO.File]::Move($temp,$path)
        } catch {
            Write-VEStatus ("原件暂时不可用，将重新核对缺项。"+$_.Exception.Message)
        } finally { if ([IO.File]::Exists($temp)) { [IO.File]::Delete($temp) } }
    }
}

function Test-VEWindowsRuntime {
    $origins=Read-VEJson (Join-Path $ReleaseDirectory 'installer/direct/origins.json')
    $names=@($origins.targets.'msvc-x64-14.44.35211'.files | ForEach-Object { [IO.Path]::GetFileName($_) } | Sort-Object -Unique)
    if ($names.Count -ne 10) { throw '系统运行库清单不完整。' }
    foreach ($name in $names) {
        $path=Join-Path ([Environment]::SystemDirectory) $name
        if (![IO.File]::Exists($path)) { return $false }
        $v=[Diagnostics.FileVersionInfo]::GetVersionInfo($path)
        $version=[version]::new($v.FileMajorPart,$v.FileMinorPart,$v.FileBuildPart,$v.FilePrivatePart)
        $sig=Get-AuthenticodeSignature -LiteralPath $path
        if ($version.Major -ne 14 -or $version -lt [version]'14.44.35211.0' -or $sig.Status -ne 'Valid' -or
            $sig.SignerCertificate.Subject -notmatch '(^|,\s*)O=Microsoft Corporation(,|$)') { return $false }
    }
    return $true
}

function Install-VEWindowsRuntime {
    $approval=(Get-VEOptions).install_vc
    if ($approval -isnot [bool] -or !$approval) { throw '需要确认安装微软系统运行库。请重新检查并授权。' }
    Write-VEStatus '正在获取微软系统运行库。请在微软安装窗口中核对许可和系统授权。'
    $file=Join-Path $SessionDirectory ('vc-'+[guid]::NewGuid().ToString('n')+'.exe')
    $uri=[Uri]'https://aka.ms/vc14/vc_redist.x64.exe'
    $done=$false
    $net=0L
    for ($attempt=0;$attempt -lt 5;$attempt++) {
        Test-VEUserPause
        try {
            for ($hop=0;$hop -lt 6;$hop++) {
                if ($uri.Scheme -ne 'https' -or $uri.Port -ne 443 -or $uri.UserInfo -or
                    $uri.Host -notin @('aka.ms','download.visualstudio.microsoft.com','download.microsoft.com')) {
                    throw '系统运行库来源无法确认，未启动。'
                }
                $request=[Net.HttpWebRequest]::Create($uri)
                $request.AllowAutoRedirect=$false
                $request.Timeout=30000; $request.ReadWriteTimeout=30000
                $response=$request.GetResponse()
                try {
                    if ([int]$response.StatusCode -in @(301,302,303,307,308)) {
                        $uri=[Uri]::new($uri,$response.Headers['Location']); continue
                    }
                    if ([int]$response.StatusCode -ne 200) { throw '系统运行库响应异常。' }
                    $stream=$response.GetResponseStream()
                    $out=[IO.File]::Open($file,'CreateNew','Write','None')
                    try {
                        $buffer=New-Object byte[] 262144
                        while (($count=$stream.Read($buffer,0,$buffer.Length)) -gt 0) {
                            Test-VEUserPause
                            if ($out.Length+$count -gt 64MB) { throw '系统运行库大小异常。' }
                            $out.Write($buffer,0,$count)
                            $net+=$count
                            Write-VEProgress 'prepare' 'download' 'Microsoft Visual C++' $out.Length ([math]::Max(0L,$response.ContentLength)) $net
                        }
                    } finally { $out.Dispose() }
                    $done=$true; break
                } finally { $response.Dispose() }
            }
            if ($done) { break }
        } catch [Net.WebException],[IO.IOException] {
            if ([IO.File]::Exists($file)) { [IO.File]::Move($file,$file+'.incomplete-'+$attempt) }
            if ($attempt -eq 4) { throw '暂时无法取得系统运行库，请检查网络后继续。' }
            Start-Sleep -Seconds ([math]::Pow(2,$attempt))
        }
    }
    if (!$done) { throw '无法确认微软官方运行库下载地址。' }
    $guard=[IO.File]::OpenRead($file)
    try {
        $signature=Get-AuthenticodeSignature -LiteralPath $file
        $version=[Diagnostics.FileVersionInfo]::GetVersionInfo($file)
        if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch '(^|,\s*)O=Microsoft Corporation(,|$)' -or
            $version.ProductName -notmatch 'Visual C\+\+.*(?:x64|X64)' -or $version.FileMajorPart -ne 14 -or
            [version]::new(14,$version.FileMinorPart,$version.FileBuildPart,$version.FilePrivatePart) -lt [version]'14.44.35211.0') {
            throw '微软运行库签名、架构或版本不匹配，未执行。'
        }
        Write-VEReport 'vc-source.json' @{sha256=(Get-VEFileHash $file);version=$version.FileVersion;host=$uri.Host}
        Test-VEUserPause
        Write-VEProgress 'prepare' 'check' '请在微软窗口确认许可与授权'
        $process=Start-Process -FilePath $file -WorkingDirectory ([Environment]::SystemDirectory) -ArgumentList '/norestart' -Wait -PassThru -WindowStyle Normal
        if ($process.ExitCode -eq 3010) { throw '请重启 Windows 后重新打开安装器继续。' }
        if (!(Test-VEWindowsRuntime)) { throw '系统运行库尚未就绪，请完成微软安装窗口中的授权后继续。' }
    } finally { $guard.Dispose() }
}

function Set-VECheckpoint($Release,[string]$Phase,[string]$Status='running',[string]$Failure='') {
    $job=$Release.Job
    if (!$job) { return }
    if ($job.phase -and $Phase -ne $job.phase -and $job.status -eq 'running') {
        $job.completed+=@($job.phase)
    }
    $job.phase=$Phase
    $job.status=$Status
    $job.failure=$Failure
    $job.updated=[DateTime]::UtcNow.ToString('o')
    $job.slot=$Release.Slot
    $job.partial=@()
    foreach ($folder in @((Join-Path $Release.Slot 'packages/direct'),$Release.Cache)) {
        if (![IO.Directory]::Exists($folder)) { continue }
        if ($folder -eq $Release.Cache) {
            $files=@($job.resources | ForEach-Object { (Resolve-VEChild $folder $_.path)+'.part' })
        } else { $files=@([IO.Directory]::EnumerateFiles($folder,'*.part')) }
        foreach ($path in $files) {
            if ([IO.File]::Exists($path)) { $job.partial+=@(@{path=$path;bytes=([IO.FileInfo]$path).Length}) }
        }
    }
    $snapshot=Join-Path $SessionDirectory 'transfer.json'
    if ([IO.File]::Exists($snapshot)) {
        try { $job.transfer=Read-VEJson $snapshot } catch {}
    }
    Write-VEAtomicFile (Join-Path $Release.Slot 'state/install-task.json') ($job|ConvertTo-Json -Depth 10)
}

function Start-VECheckpoint($Release,$Plan) {
    $state=Join-Path $Release.Slot 'state'
    Assert-VEPlainTree $state
    [void][IO.Directory]::CreateDirectory($state)
    $file=Join-Path $state 'install-task.json'
    Assert-VEPlainTree $file
    $resuming=[IO.File]::Exists($file)
    if ($resuming) {
        $old=Read-VEJson $file
        if ($old.manifest -cne $Release.Sha256 -or $old.root -ne $InstallDirectory) {
            throw '进度与当前安装包或目录不匹配，已保留原记录。'
        }
        [IO.File]::Copy($file,(Join-Path $state ('attempt-'+[guid]::NewGuid().ToString('n')+'.json')))
        Write-VEStatus '正在从上次安装恢复，已核对原有文件。'
    }
    $job=[ordered]@{schema=1;root=$InstallDirectory;manifest=$Release.Sha256;version=$Release.Manifest.version;
        revision=$Release.Manifest.delivery_revision;session=$SessionDirectory;resumed=$resuming;
        completed=@();resources=$Plan.Resources;verified=@($Plan.Resources | Where-Object verified | ForEach-Object {$_.sha256});
        components=$Release.Components;check=@{ready=$Plan.Ready;gpu=$Plan.Hardware.Gpu.Uuid;profile=$Plan.Hardware.Profile;
        free=$Plan.Hardware.Disk.AvailableBytes;required=$Plan.RequiredFreeBytes};phase=''}
    $Release | Add-Member -NotePropertyName Job -NotePropertyValue $job -Force
    Set-VECheckpoint $Release 'prepare'
    $registry=Get-VERegistryDirectory
    Write-VEChannelJson (Join-Path $registry ($Plan.Channel+'-setup.json')) @{manifest=$Release.Sha256;root=$InstallDirectory;slot=$Release.Slot}
}

function Get-VEResumeRoot($Release,$Channel) {
    $file=Join-Path (Get-VERegistryDirectory) ($Channel+'-setup.json')
    if (![IO.File]::Exists($file)) { return }
    try {
        $hint=Read-VEJson $file
        if ($hint.manifest -cne $Release.Sha256 -or ![IO.Path]::IsPathRooted($hint.root)) { return }
        $relative='versions/'+$Release.Sha256.Substring(0,24)
        if ($hint.slot -notin @((Join-Path $hint.root $relative),(Join-Path $hint.root ('.fix/'+$relative)))) { return }
        $job=Join-Path $hint.slot 'state/install-task.json'
        Assert-VEPlainTree $job
        $last=Read-VEJson $job
        if ($last.manifest -ceq $Release.Sha256 -and $last.root -eq $hint.root -and $last.status -ne 'complete') { return $hint.root }
    } catch { return }
}

function Set-VERepairTarget($Release) {
    if ($Release.OriginalSlot) { return }
    $Release | Add-Member -NotePropertyName OriginalSlot -NotePropertyValue $Release.Slot
    $Release.Slot=Join-Path $InstallDirectory ('.fix/versions/'+$Release.Sha256.Substring(0,24))
    Assert-VEPlainTree $Release.Slot
    $Release.App=Join-Path $Release.Slot 'app'
    $Release.Cache=Join-Path $Release.Slot 'cache'
}

function Restore-VERepairGap($Release) {
    # If Windows stopped between the two same-volume renames, only restore
    # the original signed-off slot. A staging folder is never auto-activated.
    $original=$Release.Slot
    $pending=$original+'.swap.json'
    if ([IO.Directory]::Exists($original) -or ![IO.File]::Exists($pending)) { return }
    $channel=Get-VEChannel $Release.Manifest
    $registry=Get-VERegistryDirectory
    $lock=Open-VEInstallLock (Join-Path $InstallDirectory 'setup.lock') '另一安装器正在修复此目录。'
    try {
        $switch=Open-VEInstallLock (Join-Path $registry ($channel+'-switch.lock')) '工作台正在切换，请稍候。'
        try {
            if ([IO.Directory]::Exists($original)) { return }
            Assert-VEPlainTree $pending
            $txn=Read-VEJson $pending
            if ($txn.manifest -cne $Release.Sha256 -or $txn.id -cnotmatch '^[a-f0-9]{32}$') { throw '无法识别修复记录。' }
            $backup=$original+'.prior-'+$txn.id
            $receipt=Join-Path $backup 'install-receipt.json'
            Assert-VEPlainTree $receipt
            $old=Read-VEJson $receipt
            if ($old.manifest -cne $Release.Sha256 -or $old.root -ne $original -or
                (Get-VEFileHash $receipt) -cne $txn.receipt) { throw '历史安装回执不匹配，保留原件。' }
            [IO.Directory]::Move($backup,$original)
        } finally { $switch.Dispose() }
    } finally { $lock.Dispose() }
}

function Publish-VERepair($Candidate,$Entry,$Active,$Prior) {
    $original=$Candidate.OriginalSlot
    $stage=$Candidate.Slot
    $id=[guid]::NewGuid().ToString('n')
    $backup=$original+'.prior-'+$id
    $pending=$original+'.swap.json'
    $old=Join-Path $original 'install-receipt.json'
    Assert-VEPlainTree $old
    if ($Prior.manifest -cne $Candidate.Sha256 -or (Join-Path $Prior.root $Prior.slot) -ne $original -or
        (Read-VEJson $old).manifest -cne $Candidate.Sha256) { throw '修复前版本已变化，未替换现有安装。' }
    Write-VEAtomicFile $pending (@{id=$id;manifest=$Candidate.Sha256;receipt=(Get-VEFileHash $old)}|ConvertTo-Json)
    $owner=Join-Path $stage 'state/direct-owner.json'
    $record=Read-VEJson $owner
    if ($record.root -ne $stage -or $record.manifest -cne $Candidate.Sha256) { throw '修复目录记录不符。' }
    $swapped=$false
    [IO.Directory]::Move($original,$backup)
    try {
        [IO.Directory]::Move($stage,$original)
        $swapped=$true
        $record.root=$original
        Write-VEAtomicFile (Join-Path $original 'state/direct-owner.json') ($record|ConvertTo-Json)
        Publish-VEInstalledEntry $Entry $Active $Prior
    } catch {
        if ($swapped) { [IO.Directory]::Move($original,$stage) }
        [IO.Directory]::Move($backup,$original)
        $record.root=$stage
        Write-VEAtomicFile $owner ($record|ConvertTo-Json)
        throw
    }
    $Candidate.Slot=$original
    Write-VEStatus "已保留修复前的版本和全部回执。$backup"
}

function Test-VEDirectGroups($Release,$Package) {
    if ($Package.format -cne 'direct-v1' -or !$Release.Manifest.delivery_revision) { return $true }
    $proof=Read-VEJson (Join-Path $Release.Slot 'state/direct-runtime.json')
    if ($proof.method -ne 'upstream') { return $true }
    $direct=Join-Path $ReleaseDirectory 'installer/direct'
    $python=Join-Path $Release.Cache 'h3-first-frame/runtime/venv/Scripts/python.exe'
    $pythonHome=Split-Path $python -Parent
    foreach ($required in @('python311.dll','Lib/encodings/__init__.py','Lib/EXTERNALLY-MANAGED','BUILD')) {
        if (![IO.File]::Exists((Join-Path $pythonHome $required))) { return $false }
    }
    $argsList=@('-I','-S','-B','-X','utf8',(Join-Path $direct 'direct_runtime.py'),'--cache',$Release.Cache,
        '--downloads',(Join-Path $Release.Slot 'packages/direct'),'--plan',(Join-Path $ReleaseDirectory $Package.file),
        '--verify-only','--pause-file',(Join-Path $SessionDirectory 'pause.requested'))
    $compat=Join-Path $Release.Slot 'state/compat-probe.json'
    if ([IO.File]::Exists($compat)) {
        $profile=Get-VEPreflight -InstallDirectory $InstallDirectory -DownloadBytes 0 -RequiredFreeBytes 1
        try { $compatReport=Read-VEJson $compat } catch { return $false }
        if ($profile.Profile -ceq 'compat6-cu128' -and (Test-VECompatReport $compatReport $profile)) {
            $argsList+='--compat6'
        }
    }
    try {
        Invoke-VEChild $python $argsList $direct '检查已安装的运行环境与锁定依赖'
        return $true
    } catch {
        Test-VEUserPause
        Write-VEStatus ('运行组件需要修复。'+$_.Exception.Message)
        return $false
    }
}

function Get-VETrustedModelBytes($Item,$Roots,$Ranges,[long]$Current) {
    if (!$Ranges -or !$Roots.Count) { return 0L }
    $spec=$Ranges.files.($Item.sha256)
    if (!$spec.blocks_sha256_128_b64 -or $Ranges.block_bytes -ne 16MB) { return 0L }
    $digests=[Convert]::FromBase64String($spec.blocks_sha256_128_b64)
    $matched=@{}
    [long]$saved=0
    foreach ($root in $Roots) {
        $base=Resolve-VEChild $root $Item.path
        foreach ($file in @($base,($base+'.part'))) {
            if (![IO.File]::Exists($file)) { continue }
            Assert-VEPlainTree $file
            if (([IO.FileInfo]$file).Length -gt [long]$Item.bytes) { continue }
            $stream=[IO.File]::OpenRead($file)
            $sha=[Security.Cryptography.SHA256]::Create()
            try {
                $buffer=New-Object byte[] (16MB)
                for ($index=0; $index*16 -lt $digests.Length; $index++) {
                    Test-VEUserPause
                    $offset=[long]$index*16MB
                    $length=[int][math]::Min([long]16MB,[long]$Item.bytes-$offset)
                    if ($length -le 0 -or $stream.Length -lt $offset+$length) { break }
                    if ($matched[$index] -or $offset+$length -le $Current) { continue }
                    $stream.Position=$offset
                    if ($stream.Read($buffer,0,$length) -ne $length) { break }
                    $actual=$sha.ComputeHash($buffer,0,$length)
                    if ([BitConverter]::ToString($actual,0,16) -ceq [BitConverter]::ToString($digests,$index*16,16)) {
                        $matched[$index]=$true
                        $saved+=$offset+$length-[math]::Max($Current,$offset)
                    }
                }
            } finally { $sha.Dispose(); $stream.Dispose() }
        }
    }
    return $saved
}

function Get-VEInstallPlan($Target=$null,[switch]$Locked) {
    $r = if ($Target) { $Target } else { Get-VERelease }
    $issues = [Collections.Generic.List[string]]::new()
    $channel=Get-VEChannel $r.Manifest
    $existing=Join-Path $InstallDirectory 'active.json'
    if ([IO.File]::Exists($existing) -and (Get-VEChannel (Read-VEJson $existing)) -ne $channel) {
        $issues.Add('正式版和测试版需要分别安装在各自目录。请选择另一安装位置。')
    }
    $prior=Find-VEPreviousRelease $InstallDirectory $channel
    $options=Get-VEOptions
    $action='Install'
    $entry=$null
    $canUninstall=$false
    $needsVC=$false
    $ranges=$null
    $resources=[Collections.Generic.List[object]]::new()
    $managed=[bool]$r.Manifest.delivery_revision
    if ($managed) {
        Assert-VEPlainTree $r.Slot
        Assert-VEPlainTree (Join-Path $r.Slot 'state')
        Assert-VEPlainTree (Join-Path $r.Slot 'cache')
        Assert-VEPlainTree (Join-Path $r.Slot 'app')
        $appPackage=$r.Manifest.packages[0]
        $archive=Resolve-VEChild $ReleaseDirectory $appPackage.file
        if (!(Test-VEFile $archive $appPackage.bytes $appPackage.sha256)) { throw '应用压缩包 SHA-256 不符，请重新完整解压。' }
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $zip=[IO.Compression.ZipFile]::OpenRead($archive)
        try {
            $reader=[IO.StreamReader]::new($zip.GetEntry('installer/download_ranges.json').Open())
            try { $ranges=$reader.ReadToEnd()|ConvertFrom-Json } finally { $reader.Dispose() }
        } finally { $zip.Dispose() }
        if ((Get-VEFileHash (Join-Path $ReleaseDirectory 'installer/models.json')) -cne $ranges.manifest_sha256) {
            throw '模型清单和分段校验表不一致，请重新完整解压。'
        }
        if (!$Locked) {
            foreach ($probe in @((Join-Path $InstallDirectory 'setup.lock'),(Join-Path (Get-VERegistryDirectory) ($channel+'-install.lock')))) {
                if ([IO.File]::Exists($probe)) {
                    try { $testLock=[IO.File]::Open($probe,'Open','Read','None'); $testLock.Dispose() }
                    catch { $issues.Add('另一个安装任务正在使用此目录或通道，请在原窗口继续。') }
                }
            }
        }
        $sessionDisk=[IO.DriveInfo]::new([IO.Path]::GetPathRoot($SessionDirectory))
        if ($sessionDisk.AvailableFreeSpace -lt 64MB) { $issues.Add('系统临时目录可用空间不足，请至少留出 64 MiB 用于安装日志及系统组件。') }
        if ($InstallDirectory -match '[\x00-\x1F"*?<>|]|(?:^|[\\/])(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|[\\/]|$)|[. ](?:[\\/]|$)' -or
            $InstallDirectory.TrimEnd('\') -eq [IO.Path]::GetPathRoot($InstallDirectory).TrimEnd('\')) {
            $issues.Add('请选择单独的可写文件夹，避免设备名、保留字符及末尾的空格和点。')
        }
        if ($prior) {
            $action='Update'
            if ($channel -eq 'preview' -and $prior.root -eq $InstallDirectory) {
                . (Join-Path $PSScriptRoot 'uninstall-entry.ps1')
                $loc=Get-VEUninstallLocation
                $reg=Get-VEUninstallRegistration $loc
                $canUninstall=((Test-VEUninstallOwner $loc $reg $InstallDirectory) -and $reg.Manifest -ceq $prior.manifest)
            }
            if ($prior.root -eq $InstallDirectory -and $prior.manifest -ceq $r.Sha256) {
                $action='Repair'
                if (!$Locked -and !$options.repair -and !$r.OriginalSlot) {
                    try { $entry=Get-VEInstalledEntry } catch { Write-VEStatus '现有版本需要检查与修复。' }
                }
                if (!$entry) { Set-VERepairTarget $r }
            }
        }
        $taskPath=Join-Path $r.Slot 'state/install-task.json'
        if ([IO.File]::Exists($taskPath)) {
            $task=Read-VEJson $taskPath
            if ($task.manifest -cne $r.Sha256 -or $task.root -ne $InstallDirectory) { throw '安装记录与清单不匹配，请保留原目录。' }
            if ($task.status -ne 'complete') { $action='Resume' }
        } elseif (!$options.upstream_only -and !$prior -and @(Get-VEHistorySlots $r).Count) { $action='Resume' }
    }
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
        try { $validPackage=Test-VEPackageComplete $r $pkg }
        catch {
            if (!$managed -or $pkg.format -cne 'direct-v1') { throw }
            Write-VEStatus '运行组件校验记录异常，将重新核验并修复。'
            $validPackage=$false
            $r | Add-Member -NotePropertyName RebuildRuntime -NotePropertyValue $true -Force
        }
        if ($validPackage -and $managed -and $pkg.format -ceq 'direct-v1') {
            $validPackage=Test-VEDirectGroups $r $pkg
            if (!$validPackage) { $r | Add-Member -NotePropertyName RebuildRuntime -NotePropertyValue $true -Force }
        }
        if ($validPackage) { continue }
        if ($prior -and $prior.manifest -ceq $r.Sha256 -and $prior.root -eq $InstallDirectory -and !$r.OriginalSlot) {
            if ($managed -and $entry) { return Get-VERepairPlan $r }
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
                $storage=$directBytes
                if ($managed) {
                    if (![IO.File]::Exists((Join-Path ([Environment]::SystemDirectory) 'tar.exe'))) {
                        $issues.Add('Windows 缺少系统解压组件 tar.exe，请先恢复 Windows 系统组件。')
                    }
                    $needsVC=!(Test-VEWindowsRuntime)
                    $components=@(Get-VEComponentPlan $r)
                    $r | Add-Member -NotePropertyName Components -NotePropertyValue $components -Force
                    $directBytes=[long](($components|Measure-Object Remaining -Sum).Sum)
                    foreach ($c in $components) {
                        if ($c.Verified) { $reused+=$c.Size }
                        if (!$c.Copy -and $c.Verified) { $storage-=$c.Size }
                    }
                    $storage=[math]::Max($storage,$directBytes)
                }
                $download += $directBytes
                $additional += $storage + [math]::Max([long]4GB,[long]$recipe.staging_reserve_bytes)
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
            if ($entry -and !(Test-VEFFmpegFiles $r.Cache $manifest)) { return Get-VERepairPlan $r }
            if (Test-VEFFmpegFiles $r.Cache $manifest) { $reused += [long]$manifest.installed_bytes; continue }
            if (@($sources | Where-Object { Test-VEFFmpegFiles $_ $manifest } | Select-Object -First 1).Count) {
                $reused += [long]$manifest.installed_bytes
                $additional += [long]$manifest.installed_bytes
                continue
            }
        }
        foreach ($item in $manifest.files) {
            if ($SessionDirectory) { Test-VEUserPause }
            $modelBytes += [long]$item.bytes
            $target = Resolve-VEChild $r.Cache $item.path
            Write-VEStatus ('检查本地文件 ' + [IO.Path]::GetFileName($target))
            $present=Test-VEFile $target $item.bytes $item.sha256
            $resources.Add([pscustomobject]@{path=$item.path;bytes=$item.bytes;sha256=$item.sha256;verified=$present})
            if (!$present -and $entry) { return Get-VERepairPlan $r }
            if ($present) { $reused += [long]$item.bytes; continue }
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
                if ($ranges -and $name -eq 'models.json') {
                    $external=@($sources | Where-Object { $_ -ne $r.Cache })
                    $blocks=Get-VETrustedModelBytes $item $external $ranges ($item.bytes-$left)
                    $left-=$blocks
                    $reused+=$blocks
                }
                $download += $left
            }
        }
        if ($name -eq 'ffmpeg-upstream.json') {
            if (!$manifest.installed_bytes) { throw 'FFmpeg 清单缺少解压所需空间 installed_bytes。' }
            foreach ($outputFile in $manifest.installed_files) {
                if (!(Test-VEFile (Resolve-VEChild $r.Cache $outputFile.path) $outputFile.bytes $outputFile.sha256)) { $additional += [long]$outputFile.bytes }
            }
        }
    }
    # Leave room for the generated shot, model service logs and workspace.
    $reserve = 2GB
    $additional += $reserve
    $licenses = @(Get-VELicenseRecords)
    $hardware = Get-VEPreflight -InstallDirectory $InstallDirectory -DownloadBytes $download -RequiredFreeBytes $additional
    foreach ($issue in @($hardware.Issues)) { if ($issue) { $issues.Add([string]$issue) } }
    if ($entry) { $action='Launch' }
    return [pscustomobject]@{InstallAction=$action;ExistingLauncher=$entry.Launcher;CanUninstall=$canUninstall;NeedsVC=$needsVC;
        Resources=$resources.ToArray();Ready=($hardware.Ready -and $issues.Count -eq 0); Issues=$issues.ToArray(); Hardware=$hardware;
        Version=$r.Manifest.version; Channel=$channel; ManifestHash=$r.Sha256; Slot=$r.Slot; DownloadBytes=$download; RequiredFreeBytes=$additional;
        DirectPlan=$directPlan;DirectNotice=$directNotice;DirectDownloadEstimate=$directBytes;
        ModelAndToolBytes=$modelBytes; IncludedPackageBytes=$bundled; ReusedBytes=$reused; ModelSource=($sources -join ', '); WorkingReserveBytes=$reserve; Licenses=$licenses}
}
function Get-VERepairPlan($Release) {
    Set-VERepairTarget $Release
    return Get-VEInstallPlan $Release
}

function Write-VEAtomicFile([string]$File, [string]$Text) {
    $temp = $File + '.'+[guid]::NewGuid().ToString('n')+'.writing'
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
    $phase=if ($Package.role -eq 'runtime') {'runtime'} else {'prepare'}
    $sample=[Diagnostics.Stopwatch]::StartNew()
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
                if ($sample.ElapsedMilliseconds -ge 450 -or $handle.Position -eq $Package.bytes) {
                    Write-VEProgress $phase 'download' $Package.file $handle.Position $Package.bytes $transferred
                    $sample.Restart()
                }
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
    if (!$local -and $Release.Components) { Copy-VEComponentPlan $Release $downloads }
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
        $onPython={param($state,$done,$total,$net) Test-VEUserPause; Write-VEProgress 'runtime' $state 'Python 3.11.15' $done $total $net}
        Write-VEProgress 'runtime' 'check' 'Python 3.11.15'
        $verified=& (Join-Path $direct 'bootstrap.ps1') -Root $Release.Cache -Downloads $downloads -Online -OnProgress $onPython -CheckPause {Test-VEUserPause}
        if ($verified -isnot [string] -or $verified -ne $python -or ![IO.File]::Exists($python) -or
            (Get-VEFileHash $python) -cne (Get-VEDirectPythonHash)) {
            throw '未取得经过核验的私有 Python，原工作台未切换。'
        }
        Test-VEUserPause
        [void](Read-VEDirectPlan $Package)
        $opts=@('-I','-S','-B','-X','utf8',(Join-Path $direct 'direct_runtime.py'),'--cache',$Release.Cache,
            '--downloads',$downloads,'--plan',$path,'--online','--pause-file',$pause,'--receipt',$receipt)
        Write-VEProgress 'runtime' 'check' '运行组件与系统环境'
        Invoke-VEChild $python $opts $direct '正在获取并校验运行组件。'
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
    if (!($Release.RebuildRuntime -and $Package.format -ceq 'direct-v1') -and (Test-VEPackageComplete $Release $Package)) { return }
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
    $phase=if ($Package.role -eq 'runtime') {'runtime'} else {'prepare'}
    Write-VEProgress $phase 'check' $Package.file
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
        Write-VEProgress $phase 'unpack' $Package.file 0 $expanded
        $sample=[Diagnostics.Stopwatch]::StartNew()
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
            if ($sample.ElapsedMilliseconds -ge 450 -or $done -eq $expanded) {
                Write-VEProgress $phase 'unpack' $Package.file $done $expanded
                $sample.Restart()
            }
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
    $checkpoint=[Diagnostics.Stopwatch]::StartNew()
    while (!$child.WaitForExit(1500)) {
        if ($r.Job -and $checkpoint.Elapsed.TotalSeconds -ge 15) {
            try { Set-VECheckpoint $r $r.Job.phase } catch { Write-Warning $_ }
            $checkpoint.Restart()
        }
        $last = @(Get-Content -LiteralPath $stdout -Encoding UTF8 -Tail 1 -ErrorAction SilentlyContinue)
        if ($last.Length -and $last[-1] -and $last[-1] -ne $previous -and !$last[-1].StartsWith('{')) {
            $previous = $last[-1]
            Write-VEStatus $previous
        }
    }
    $exitCode=$child.ExitCode
    $child.Dispose()
    if ($null -eq $exitCode -or $exitCode -ne 0) {
        # Confirm the downloader acknowledged this request. Preserve unrelated
        # network/integrity failures even if the user also requested a pause.
        if ($Arguments -contains '--pause-file' -and $exitCode -in @(3,75)) { Test-VEUserPause }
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

function Assert-VETransferProof($Path,$Manifest,$Cache) {
    $proof=Read-VEJson $Path
    $items=(Read-VEJson $Manifest).files
    if ($proof.status -cne 'completed' -or $proof.manifest_sha256 -cne (Get-VEFileHash $Manifest) -or
        $proof.root -ne $Cache -or @($proof.files).Count -ne @($items).Count) { throw '下载记录未完成或与安装清单不符。' }
    for ($i=0;$i -lt $items.Count;$i++) {
        $got=$proof.files[$i]
        $want=$items[$i]
        if ($got.status -cne 'verified' -or $got.sha256 -cne $want.sha256 -or $got.path -cne $want.path -or
            $got.expected_bytes -ne $want.bytes -or ([IO.FileInfo](Resolve-VEChild $Cache $want.path)).Length -ne $want.bytes) {
            throw "资源未通过校验。$($want.path)"
        }
    }
}

function Invoke-VEInstallRetry([scriptblock]$Operation) {
    for ($try=0; $try -lt 4; $try++) {
        try { & $Operation; return }
        catch {
            $reason=$_.Exception.GetBaseException()
            if ($try -ge 3 -or $reason -isnot [IO.IOException] -or ($reason.HResult -band 65535) -notin @(32,33)) { throw }
            Write-VEStatus '文件正在使用，稍后自动重试。'
            Test-VEUserPause
            Start-Sleep -Seconds ([math]::Pow(2,$try))
        }
    }
}

function New-VEOptionalShortcut($Entry) {
    $desk=Get-VEDesktopDirectory
    $file=Join-Path $desk (Get-VEEntryName $Entry.channel)
    if ([IO.File]::Exists($file)) { return }
    $shell=New-Object -ComObject WScript.Shell
    try {
        $lnk=$shell.CreateShortcut($file)
        $lnk.TargetPath=Join-Path $Entry.root 'VIDEOENGINE.exe'
        $lnk.WorkingDirectory=$Entry.root
        $lnk.Description='videoenging '+$Entry.version
        $lnk.Save()
    } finally { [void][Runtime.InteropServices.Marshal]::ReleaseComObject($shell) }
}

function Install-VERelease {
    $published=$false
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
        Write-VEProgress 'prepare' 'check' '安装条件与本地文件'
        $plan = Get-VEInstallPlan $r -Locked
        Write-VEReport 'plan.json' $plan
        if (!$plan.Ready) { throw ($plan.Issues -join [Environment]::NewLine) }
        Test-VEUserPause
        Start-VECheckpoint $r $plan
        if ($plan.NeedsVC) { Install-VEWindowsRuntime }
        foreach ($pkg in $r.Manifest.packages) {
            if ($pkg.role -eq 'runtime') { Set-VECheckpoint $r 'runtime' }
            Invoke-VEInstallRetry { Expand-VEPackage $r $pkg }
            $r.Job.verified+=@($pkg.sha256)
        }
        $python = Join-Path $r.Cache 'h3-first-frame/runtime/venv/Scripts/python.exe'
        if (![IO.File]::Exists($python)) { throw '部署的运行时缺少 Python。请核对安装介质与运行组件的版本。' }
        . (Join-Path $r.App 'installer/environment.ps1')
        Set-VEInstalledEnvironment $r.Cache $python $plan.Hardware.Gpu.Uuid $r.Slot -RuntimeProfile $plan.Hardware.Profile
        Test-VEUserPause
        Write-VEProgress 'runtime' 'check' '运行环境兼容性'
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
        Set-VECheckpoint $r 'resources'
        $sources = @(Get-VEModelSources | Where-Object { $_ })
        $downloader = Join-Path $r.App 'installer/download.py'
        $mediaTool = Join-Path $r.App 'installer/ffmpeg_upstream.py'
        $mediaInput=Join-Path $r.App 'installer/ffmpeg-upstream.json'
        $mediaSpec=Read-VEJson $mediaInput
        if (!(Test-VEFFmpegFiles $r.Cache $mediaSpec) -and
            !@($sources | Where-Object { Test-VEFFmpegFiles $_ $mediaSpec } | Select-Object -First 1).Count) {
            $probeArgs=@('-I','-B','-u',$downloader,'--root',$r.Cache,'--manifest',$mediaInput,
                '--plan','--probe','--require-network','--pause-file',(Join-Path $SessionDirectory 'pause.requested'))
            foreach ($source in $sources) { $probeArgs+=@('--source-root',$source) }
            if ((Get-VEOptions).upstream_only) { $probeArgs+='--upstream-only' }
            Write-VEProgress 'runtime' 'check' '音视频组件网络连接'
            Invoke-VEChild $python $probeArgs $r.App '正在检查音视频组件来源与现有归档'
        }
        foreach ($name in @('models.json','ffmpeg-upstream.json')) {
            Test-VEUserPause
            if ($name -eq 'models.json') { Write-VEProgress 'models' 'check' '本地模型与断点' }
            else { Write-VEProgress 'ffmpeg' 'check' 'FFmpeg 与音视频组件' }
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
                    Write-VEProgress 'ffmpeg' 'copy' 'FFmpeg'
                    Invoke-VEChild $python $mediaArgs $r.App '从本地介质部署视频导出组件'
                    Write-VELocalTransfer $r 'ffmpeg' 'local-verified-files' $list.installed_bytes
                    continue
                }
            }
            $transferProof=New-VETransferPath $r ([IO.Path]::GetFileNameWithoutExtension($name))
            $parameters = @('-I','-B','-u',$downloader,'--root',$r.Cache,'--manifest',$input,'--receipt',$transferProof,
                '--pause-file',(Join-Path $SessionDirectory 'pause.requested'))
            foreach ($source in $sources) { $parameters += @('--source-root',$source) }
            $options=Join-Path $SessionDirectory 'options.json'
            if ([IO.File]::Exists($options) -and (Read-VEJson $options).upstream_only) { $parameters += '--upstream-only' }
            Invoke-VEChild $python $parameters $r.App "根据清单下载或复用 $name"
            Assert-VETransferProof $transferProof $input $r.Cache
            if ($name -eq 'ffmpeg-upstream.json') {
                Write-VEProgress 'ffmpeg' 'unpack' 'FFmpeg'
                Invoke-VEChild $python @('-I','-B','-u',$mediaTool,'--root',$r.Cache) $r.App '配置有声视频导出组件'
            }
        }
        Test-VEUserPause
        Set-VECheckpoint $r 'deploy'
        Write-VEProgress 'deploy' 'check' '应用、运行环境与音视频组件'
        if ((Get-VEFileHash (Join-Path $ReleaseDirectory 'manifest.json')) -cne $r.Sha256) { throw '安装期间清单已改变。' }
        foreach ($package in $r.Manifest.packages) {
            if (!(Test-VEPackageComplete $r $package)) { throw '部署校验失败，未切换版本。' }
        }
        if (!(Test-VEFFmpegFiles $r.Cache (Read-VEJson (Join-Path $r.App 'installer/ffmpeg-upstream.json')))) { throw '视频组件校验失败。' }
        foreach ($resource in $r.Job.resources) { $resource.verified=$true; $r.Job.verified+=@($resource.sha256) }
        Set-VECheckpoint $r 'selfcheck'
        $self = Join-Path $r.Slot 'selfcheck'
        Test-VEUserPause
        # Downloads may have taken a long time. Re-check the daily workbench before using the GPU.
        $beforeCheck = Find-VEPreviousRelease $InstallDirectory $channel
        Assert-VEUnchangedEntry $initialEntry $beforeCheck $initialIdentity
        Assert-VEUpgradeHandoff $beforeCheck $r.Sha256
        Write-VEProgress 'selfcheck' 'render' '本机生成与播放文件核验'
        $env:VIDEOENGINE_SELFCHECK_DIR = $self
        $priorProof=Join-Path $self 'verified.json'
        if ([IO.File]::Exists($priorProof)) {
            [IO.File]::Move($priorProof,(Join-Path $self ('previous-'+[guid]::NewGuid().ToString('n')+'.json')))
        }
        Invoke-VEChild $python @('-B','-u','-m','installer.selfcheck','--output',$self) $r.App '正在用本机模型生成自检短片'
        if (!(Test-Path -LiteralPath (Join-Path $self 'shot.mp4') -PathType Leaf) -or !(Test-Path -LiteralPath (Join-Path $self 'verified.json') -PathType Leaf)) {
            throw '模型自检没有产出已核验的短片。'
        }
        $clipProof = Read-VEJson (Join-Path $self 'verified.json')
        if ($clipProof.state -cne 'passed' -or $clipProof.video_sha256 -cnotmatch '^[a-f0-9]{64}$' -or (Get-VEFileHash (Join-Path $self 'shot.mp4')) -ne $clipProof.video_sha256) {
            throw '自检短片与生成回执不一致。'
        }
        $r.Job.check.video_sha256=$clipProof.video_sha256
        Set-VECheckpoint $r 'activate'
        Write-VEProgress 'activate' 'activate' '登记工作台与开始菜单入口'
        $switchLock=Open-VEInstallLock (Join-Path $registry ($channel+'-switch.lock')) '工作台正在切换版本。请稍后继续安装以激活已经过自检的新版本。'
        $prior=Find-VEPreviousRelease $InstallDirectory $channel
        Assert-VEUnchangedEntry $initialEntry $prior $initialIdentity
        Assert-VEUpgradeHandoff $prior $r.Sha256
        $launcher = Join-Path $InstallDirectory 'VIDEOENGINE.exe'
        $active = [ordered]@{slot=('versions/' + (Split-Path $r.Slot -Leaf));version=$r.Manifest.version;channel=$channel;manifest=$r.Sha256;
            gpu_uuid=$env:VIDEOENGINE_GPU_UUID;profile=$plan.Hardware.Profile;installed=(Get-Date).ToUniversalTime().ToString('o')}
        [long]$networkBytes=0
        $details=@(Get-ChildItem -LiteralPath (Join-Path $r.Slot 'state/transfers') -Filter '*.json' -File | Sort-Object Name | ForEach-Object {
            $transferPath=$_.FullName
            try {
                $data=Read-VEJson $transferPath
                if (!$data) { throw 'empty transfer' }
            } catch {
                # A crash can leave an empty, exclusively reserved receipt.
                # The authoritative package receipts were checked separately.
                $data=@{status='interrupted';sha256=(Get-VEFileHash $transferPath)}
            }
            $networkBytes+=[long]$data.http_response_bytes + [long]$data.totals.http_response_bytes
            [pscustomobject]@{file=$_.Name;detail=$data}
        })
        $finalSlot=if ($r.OriginalSlot) { $r.OriginalSlot } else { $r.Slot }
        $receipt = [ordered]@{manifest=$r.Sha256;started=$began;finished=$active.installed;
            profile=$active.profile;native_probe=$nativeReport;compat_probe=$probeReport;
            seconds=([datetimeoffset]::Parse($active.installed)-[datetimeoffset]::Parse($began)).TotalSeconds;version=$r.Manifest.version;
            root=$finalSlot;initial_plan=$plan;license_acceptance=$consent;selfcheck=(Join-Path $finalSlot 'selfcheck/verified.json');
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
        if ($r.OriginalSlot) {
            Publish-VERepair $r $release $active $prior
            $self=Join-Path $r.Slot 'selfcheck'
        } else { Publish-VEInstalledEntry $release $active $prior }
        $published=$true
        try { Set-VECheckpoint $r 'complete' 'complete' } catch { Write-Warning $_ }
        if ((Get-VEOptions).desktop_shortcut -eq $true) {
            try { New-VEOptionalShortcut $release } catch { Write-VEStatus ('桌面入口未创建。'+$_.Exception.Message) }
        }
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
    } catch {
        $failed=$_
        if ($r.Job -and !$published) {
            $result=if ([IO.File]::Exists((Join-Path $SessionDirectory 'pause.requested'))) {'paused'} else {'failed'}
            try { Set-VECheckpoint $r $r.Job.phase $result $failed.Exception.Message } catch { Write-Warning $_ }
        }
        throw $failed
    } finally {
        if ($switchLock) { $switchLock.Dispose() }
        if ($channelLock) { $channelLock.Dispose() }
        if ($lock) { $lock.Dispose() }
    }
}

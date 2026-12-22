#requires -Version 5.1
# Load in an Inspect/Install worker after setup-core.ps1. The selected folder
# is a read-only data source. Never load its scripts, plans or activation state.
function ConvertTo-VEImportPath([string]$Path) {
    $raw=$Path.Replace('/','\')
    # Only absolute DOS paths and normal Windows shares. No device namespaces,
    # relative segments, alternate data streams, provider syntax or URL schemes.
    if ($raw -notmatch '^(?:[A-Za-z]:\\|\\\\[^\\:?*.@][^\\:@]*\\[^\\:]+(?:\\|$))' -or
        $raw -match '[\x00-\x1f"<>|?*]|(?<!^[a-zA-Z]):|[. ](\\|$)|\\(\.|\.\.)(\\|$)') {
        throw '请选择本机完整目录或已获授权的 Windows 共享目录路径。'
    }
    return [IO.DirectoryInfo]::new([IO.Path]::GetFullPath($raw)).FullName
}

function Resolve-VEImportFolder([string]$Path) {
    $root=ConvertTo-VEImportPath $Path
    if (![IO.Directory]::Exists($root)) {
        throw '无法访问旧文件目录。请连接原磁盘或共享目录，也可取消从旧目录复用。'
    }
    Assert-VEPlainTree $root
    return $root
}

function Get-VEImportDirectories([string]$Root) {
    $versions=if ([IO.Path]::GetFileName($Root.TrimEnd('\')) -ieq 'versions') { $Root }
        else { [IO.Path]::Combine($Root,'versions') }
    if ([IO.Directory]::Exists($versions)) {
        Assert-VEPlainTree $versions
        # Enumerate one directory level, never walk projects or follow pointers
        # from another computer. An exact slot name alone grants no trust.
        foreach ($slot in [IO.Directory]::EnumerateDirectories($versions)) {
            if ([IO.Path]::GetFileName($slot) -cnotmatch '^[a-f0-9]{24}$') { continue }
            Assert-VEPlainTree $slot
            [pscustomobject]@{Slot=$slot;Cache=[IO.Path]::Combine($slot,'cache')}
        }
    } else {
        $cache=[IO.Path]::Combine($Root,'cache')
        if ([IO.Directory]::Exists($cache) -or [IO.Directory]::Exists([IO.Path]::Combine($Root,'packages\direct'))) {
            [pscustomobject]@{Slot=$Root;Cache=$cache}
        } else {
            # A bare cache grants access to its contents only, never its parent.
            [pscustomobject]@{Slot=$null;Cache=$Root}
        }
    }
}

function Get-VEImportLayout([string]$Path) {
    if ([string]::IsNullOrWhiteSpace($Path) -or (Get-VEOptions).upstream_only) { return }
    $root=Resolve-VEImportFolder $Path
    $release=Get-VERelease
    $pkg=$release.Manifest.packages[1]
    if ($release.Manifest.channel -cne 'preview' -or $pkg.format -cne 'direct-v1') {
        throw '此安装包不支持从其他电脑复用组件。'
    }
    [void](Read-VEDirectPlan $pkg)
    $media=Join-Path $ReleaseDirectory 'installer'
    $models=(Read-VEJson (Join-Path $media 'models.json')).files
    $ffmpeg=Read-VEJson (Join-Path $media 'ffmpeg-upstream.json')
    $origins=Read-VEJson (Join-Path $media 'direct/origins.json')
    $wheels=(Read-VEJson (Join-Path $media 'direct/wheels.lock.json')).wheels

    # Advisory inventory only. SHA-256 and block checks still run in the
    # existing installer and downloader under their normal locks and consent.
    $paths=@{}
    foreach ($item in $models) { $paths[$item.path]='Models'; $paths[$item.path+'.part']='Models' }
    foreach ($item in @($ffmpeg.files)+@($ffmpeg.installed_files)) { $paths[$item.path]='Media' }
    $names=@{}
    foreach ($item in @($origins.cpython,$origins.llama)+@($origins.sources)+@($wheels)) {
        $name=if ($item.ref) { $item.repo.Split('/')[-1]+'-'+$item.ref+'.zip' }
            else { [Uri]::UnescapeDataString(([Uri]$item.url).Segments[-1]) }
        $names[$name]=$true
        if ($item.sha256) {
            $partial=if ($item.dist_info) { $item.sha256+'.part' } else { $name+'.part' }
            $names[$partial]=$true
        }
    }
    $summary=[ordered]@{Slots=0;Models=0;Media=0;Archives=0;Bytes=0L;Summary=''}
    $caches=@()
    $slots=@()
    $target=$InstallDirectory.TrimEnd('\')+'\'
    foreach ($dir in @(Get-VEImportDirectories $root)) {
        Test-VEUserPause
        $candidate=if ($dir.Slot) { $dir.Slot } else { $dir.Cache }
        $prefix=$candidate.TrimEnd('\')+'\'
        if ($prefix.StartsWith($target,[StringComparison]::OrdinalIgnoreCase) -or
            $target.StartsWith($prefix,[StringComparison]::OrdinalIgnoreCase)) {
            throw '复用来源与安装位置重叠。要在原目录继续，请只选择安装位置并取消额外的复用来源。'
        }
        $prior=$summary.Bytes
        if ([IO.Directory]::Exists($dir.Cache)) {
            Assert-VEPlainTree $dir.Cache
            foreach ($name in $paths.Keys) {
                $file=Resolve-VEChild $dir.Cache $name
                if (![IO.File]::Exists($file)) { continue }
                Assert-VEPlainTree $file
                $size=([IO.FileInfo]$file).Length
                if (!$size) { continue }
                $summary[$paths[$name]]++
                $summary.Bytes+=$size
            }
            if ($summary.Bytes -gt $prior) { $caches+=$dir.Cache }
        }
        if ($dir.Slot) {
            $downloads=[IO.Path]::Combine($dir.Slot,'packages\direct')
            if ([IO.Directory]::Exists($downloads)) {
                Assert-VEPlainTree $downloads
                $count=$summary.Archives
                foreach ($file in [IO.Directory]::EnumerateFiles($downloads)) {
                    if (!$names.ContainsKey([IO.Path]::GetFileName($file))) { continue }
                    Assert-VEPlainTree $file
                    $size=([IO.FileInfo]$file).Length
                    if (!$size) { continue }
                    $summary.Archives++
                    $summary.Bytes+=$size
                }
                if ($summary.Archives -gt $count) { $slots+=$dir.Slot }
            }
        }
        if ($summary.Bytes -gt $prior) { $summary.Slots++ }
    }
    if (!$summary.Slots) {
        throw '没有找到可核对的模型或组件。请选择旧安装目录、版本目录或保留原有结构的 cache 文件夹。'
    }
    $summary.Summary=('模型和断点 {0} 项，音视频 {1} 项，运行组件 {2} 项。仅复用通过核验的文件。' -f
        $summary.Models,$summary.Media,$summary.Archives)
    [pscustomobject]@{Info=[pscustomobject]$summary;Caches=$caches;Paths=$paths.Keys;Slots=$slots}
}

function Get-VELauncherImportSummary([string]$Path) {
    $layout=Get-VEImportLayout $Path
    if ($layout) { return $layout.Info }
}

function Enable-VELauncherImport([string]$Path) {
    $script:VeImportLayout=$null
    $layout=Get-VEImportLayout $Path
    if (!$layout) { return }
    $script:VeImportLayout=$layout
    if (!(Get-Variable -Name VeImportModelSources -Scope Script -ErrorAction SilentlyContinue)) {
        $script:VeImportModelSources=(Get-Command Get-VEModelSources -CommandType Function).ScriptBlock
        $script:VeImportComponents=(Get-Command Get-VEComponentPlan -CommandType Function).ScriptBlock
        $script:VeImportHistory=(Get-Command Get-VEHistorySlots -CommandType Function).ScriptBlock
        function script:Get-VEModelSources {
            $original=@(& $script:VeImportModelSources | Where-Object {$_})
            $original
            if (!$script:VeImportLayout -or (Get-VEOptions).upstream_only) { return }
            foreach ($cache in $script:VeImportLayout.Caches) {
                if (![IO.Directory]::Exists($cache)) { throw '复用目录已断开，请重新连接或取消复用。' }
                Assert-VEPlainTree $cache
                # Repeat just before handing the cache to the model/FFmpeg workers.
                foreach ($name in $script:VeImportLayout.Paths) {
                    $path=Resolve-VEChild $cache $name
                    if ([IO.File]::Exists($path)) { Assert-VEPlainTree $path }
                }
                if ($original -notcontains $cache) { $cache }
            }
        }
        function script:Get-VEComponentPlan($Release) {
            # Restrict this extra lookup to the original component planner.
            # A selected folder must not change Install into Resume or become
            # an activation candidate. Original copy and digest guards remain.
            function Get-VEHistorySlots($Release) {
                $original=@(& $script:VeImportHistory $Release)
                $original
                if (!$script:VeImportLayout -or (Get-VEOptions).upstream_only) { return }
                foreach ($slot in $script:VeImportLayout.Slots) {
                    $downloads=[IO.Path]::Combine($slot,'packages\direct')
                    if (![IO.Directory]::Exists($downloads)) { throw '复用目录已断开，请重新连接或取消复用。' }
                    Assert-VEPlainTree $downloads
                    if ($original -notcontains $slot) { $slot }
                }
            }
            & $script:VeImportComponents $Release
        }
    }
    return $layout.Info
}

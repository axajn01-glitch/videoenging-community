#requires -Version 5.1
# Offline. All keys, certificates of installation, data and source paths are fixtures.
$ErrorActionPreference='Stop'
$script:Utf8=[Text.UTF8Encoding]::new($false)
$script:tests=0
function Confirm-ImportCase($Condition,[string]$Name) {
    if (!$Condition) { throw "Import test failed: $Name" }
    $script:tests++
}
function Confirm-ImportRejected([scriptblock]$Run,[string]$Expected) {
    $reason=''
    try { & $Run | Out-Null } catch { $reason=$_.Exception.Message }
    Confirm-ImportCase ($reason -match $Expected) "expected $Expected, got '$reason'"
}
function Save-ImportFixture([string]$Path,[string]$Body) {
    [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($Path))
    [IO.File]::WriteAllText($Path,$Body,$script:Utf8)
}
function Save-ImportJson([string]$Path,$Body) {
    Save-ImportFixture $Path ($Body|ConvertTo-Json -Depth 10)
}
function Get-ImportSnapshot($Root) {
    $files=Get-ChildItem -LiteralPath $Root -File -Force -Recurse | Sort-Object FullName
    return (@($files | ForEach-Object { $_.FullName+'|'+$_.LastWriteTimeUtc.Ticks+'|'+(Get-VEFileHash $_.FullName) }) -join ';')
}
$parent=[IO.Path]::GetTempPath().TrimEnd('\')
$base=Join-Path $parent ('ve-import-'+[guid]::NewGuid().ToString('n'))
$SessionDirectory=Join-Path $base 'session'
$ReleaseDirectory=Join-Path $base 'media'
$InstallDirectory=Join-Path $base '新 安装'
$env:VIDEOENGINE_REGISTRY_DIR=Join-Path $base 'registry'
$env:VIDEOENGINE_PROGRAMS_DIR=Join-Path $base 'menu'
$env:VIDEOENGINE_DESKTOP_DIR=Join-Path $base 'desktop'
$env:USERPROFILE=Join-Path $base 'user'
$source=Join-Path $base '旧 安装'
$slot=Join-Path $source ('versions/'+('a'*24))
$slot2=Join-Path $source ('versions/'+('b'*24))
$cache=Join-Path $slot 'cache'
$archives=Join-Path $slot2 'packages/direct'
$installer=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../..'))
. (Join-Path $installer 'setup-core.ps1')
try {
    foreach ($dir in @($SessionDirectory,$InstallDirectory,$env:VIDEOENGINE_REGISTRY_DIR,$env:VIDEOENGINE_PROGRAMS_DIR,$env:VIDEOENGINE_DESKTOP_DIR)) {
        [void][IO.Directory]::CreateDirectory($dir)
    }
    $model=Join-Path $cache 'models/model.bin'
    Save-ImportFixture $model '01234567'
    $digest=Get-VEFileHash $model
    $item=@{path='models/model.bin';bytes=8;sha256=$digest}
    Save-ImportFixture (Join-Path $cache 'models/part.bin.part') '123'
    Save-ImportFixture (Join-Path $cache 'bin/ffmpeg.exe') 'with'
    Save-ImportFixture (Join-Path $cache 'archives/ffmpeg.zip') 'meta'
    Save-ImportFixture (Join-Path $archives 'python.tar.gz') '01234567'
    Save-ImportFixture (Join-Path $archives 'llama.zip.part') 'abc'
    Save-ImportFixture (Join-Path $archives 'package+win.whl') '01234567'
    Save-ImportFixture (Join-Path $archives 'malicious.exe') 'never copy'
    Save-ImportFixture (Join-Path $source 'workspace/project.db') 'private'
    Save-ImportFixture (Join-Path $source 'active.json') 'never parse or run'
    Save-ImportFixture (Join-Path $slot 'state/direct-owner.json') 'never trust'
    Save-ImportFixture (Join-Path $source 'versions/untracked/cache/models/model.bin') '01234567'
    $direct=Join-Path $ReleaseDirectory 'installer/direct'
    Save-ImportJson (Join-Path $direct 'origins.json') @{
        cpython=@{url='https://example.invalid/python.tar.gz';bytes=8;sha256=$digest}
        llama=@{url='https://example.invalid/llama.zip';bytes=8;sha256=('c'*64)}
        sources=@(@{repo='owner/project';ref=('c'*40)})
    }
    Save-ImportJson (Join-Path $direct 'wheels.lock.json') @{wheels=@(
        @{url='https://example.invalid/package%2Bwin.whl';bytes=8;sha256=$digest;dist_info='p.dist-info'})}
    Save-ImportJson (Join-Path $ReleaseDirectory 'installer/models.json') @{files=@($item,@{path='models/part.bin';bytes=12;sha256=('e'*64)})}
    Save-ImportJson (Join-Path $ReleaseDirectory 'installer/ffmpeg-upstream.json') @{
        files=@(@{path='archives/ffmpeg.zip';bytes=4;sha256=('f'*64)})
        installed_files=@(@{path='bin/ffmpeg.exe';bytes=4;sha256=('f'*64)})}
    $files=@{}
    foreach ($name in 'direct/bootstrap.ps1','direct/direct_runtime.py','direct/origins.py','direct/origins.json','direct/wheels.lock.json','licenses/DIRECT.txt') {
        $full=Join-Path $ReleaseDirectory ('installer/'+$name)
        if (![IO.File]::Exists($full)) { Save-ImportFixture $full 'inert' }
        $files['installer/'+$name]=Get-VEFileHash $full
    }
    $recipe=Join-Path $ReleaseDirectory 'runtime-plan.json'
    Save-ImportJson $recipe @{files=$files}
    $spec=@{schema=1;channel='preview';version='test';delivery_revision='direct.11';source_commit=('a'*40);packages=@(
        @{role='app';file='app.zip';bytes=8;expanded_bytes=8;sha256=$digest}
        @{role='runtime';file='runtime-plan.json';format='direct-v1';bytes=([IO.FileInfo]$recipe).Length;expanded_bytes=20;sha256=(Get-VEFileHash $recipe)})}
    Save-ImportJson (Join-Path $ReleaseDirectory 'manifest.json') $spec
    $r=Get-VERelease
    $before=Get-ImportSnapshot $source
    Confirm-ImportCase (!(@(Get-VEModelSources | Where-Object {$_})).Count) 'no external source when unselected'
    . (Join-Path $installer 'launcher/Import.ps1')
    # Parse UNC and removable-drive paths without initiating a remote connection.
    Confirm-ImportCase ((ConvertTo-VEImportPath '\\server\share\旧 安装') -ceq '\\server\share\旧 安装') 'UNC'
    Confirm-ImportCase ((ConvertTo-VEImportPath 'U:/video/cache') -ceq 'U:\video\cache') 'removable drive'
    Confirm-ImportRejected { ConvertTo-VEImportPath '\\server\share\..\outside' } '路径'
    Confirm-ImportRejected { ConvertTo-VEImportPath 'U:\cache:alternate' } '路径'
    Confirm-ImportRejected { ConvertTo-VEImportPath '\\server@SSL\DavWWWRoot\files' } '路径'
    $found=Get-VELauncherImportSummary -Path $source
    Confirm-ImportCase ($found.Media -eq 2 -and !@(Get-VEModelSources | Where-Object {$_}).Count) 'summary does not enable importing'
    $summary=Enable-VELauncherImport -Path $source
    Confirm-ImportCase ($summary.Slots -eq 2 -and $summary.Models -eq 2 -and $summary.Archives -eq 3 -and $summary.Bytes -eq 38) 'counts include only recognized files'
    Confirm-ImportCase ($summary.Summary -match '验证|校验|核验|核对') 'statistics are candidates only'
    Confirm-ImportCase (!(Test-Path -LiteralPath $r.Slot)) 'inspection wrote no target slot'
    Confirm-ImportCase (@(Get-VEModelSources) -contains $cache) 'model source available after Enable returns'
    Confirm-ImportCase (!@(Get-VEHistorySlots $r).Count) 'import must not masquerade as prior installation'
    $components=@(Get-VEComponentPlan $r)
    Confirm-ImportCase ($components.Count -eq 4 -and $components[0].Copy -and $components[0].Verified -and $components[3].Verified) 'original lock checks used'
    Confirm-ImportCase ($components[1].Remaining -eq 5 -and !$components[1].Verified) 'partial kept distinct from verified bytes'
    Confirm-ImportRejected { Install-VERelease } 'consent|缺少'
    $r|Add-Member -NotePropertyName Components -NotePropertyValue $components
    $dest=Join-Path $r.Slot 'packages/direct'
    Copy-VEComponentPlan $r $dest
    Confirm-ImportCase ((Get-VEFileHash (Join-Path $dest 'python.tar.gz')) -ceq $digest) 'matching archive copied'
    Confirm-ImportCase ([IO.File]::ReadAllText((Join-Path $dest 'llama.zip.part')) -ceq 'abc') 'partial copied first'
    Confirm-ImportCase (@(Get-ChildItem -LiteralPath $dest -File -Force).Count -eq 3) 'no extra files copied'
    Save-ImportFixture (Join-Path $dest 'llama.zip.part') 'extended'
    Confirm-ImportCase ((Get-ImportSnapshot $source) -ceq $before) 'source files unchanged'
    # Drop a media drive between selection and use. No credentials or fallback writes.
    [IO.Directory]::Move($cache,$cache+'.detached')
    try { Confirm-ImportRejected { Get-VEModelSources } '断开' }
    finally { [IO.Directory]::Move($cache+'.detached',$cache) }
    # Reject a path redirection even when the install target is exFAT.
    $savedPlain=(Get-Command Assert-VEPlainTree -CommandType Function).ScriptBlock
    function Assert-VEPlainTree([string]$Path) {
        if ($Path -eq $model) { throw '模拟重定向' }
        & $savedPlain $Path
    }
    try {
        Confirm-ImportRejected { Get-VEModelSources } '模拟重定向'
        Confirm-ImportRejected { Enable-VELauncherImport -Path $source } '模拟重定向'
    } finally { Set-Item -LiteralPath Function:Assert-VEPlainTree -Value $savedPlain }
    $modelOnly=Enable-VELauncherImport -Path $cache
    Confirm-ImportCase ($modelOnly.Models -eq 2 -and !$modelOnly.Archives -and @(Get-VEModelSources | Where-Object {$_}).Count -eq 1) 'cache root cannot access a sibling'
    $alt=Enable-VELauncherImport -Path (Join-Path $source 'versions')
    Confirm-ImportCase ($alt.Slots -eq 2) 'versions directory'
    $alt=Enable-VELauncherImport -Path $slot2
    Confirm-ImportCase ($alt.Slots -eq 1 -and $alt.Archives -eq 3 -and !$alt.Models) 'specific slot'
    $alt=Enable-VELauncherImport -Path $slot
    Confirm-ImportCase ($alt.Models -eq 2 -and !$alt.Archives) 'switch import folder replaces old source'
    Save-ImportJson (Join-Path $SessionDirectory 'options.json') @{upstream_only=$true}
    Confirm-ImportCase (!@(Get-VEModelSources|Where-Object {$_}).Count) 'upstream-only skips selected files'
    Confirm-ImportCase (!(Enable-VELauncherImport -Path (Join-Path $base 'missing'))) 'upstream-only avoids inaccessible path'
    Save-ImportJson (Join-Path $SessionDirectory 'options.json') @{upstream_only=$false}
    Confirm-ImportCase (!@(Get-VEModelSources|Where-Object {$_}).Count) 'disabled import stays disabled'
    Confirm-ImportRejected { Enable-VELauncherImport -Path (Join-Path $base 'missing') } '不可|找不到|访问'
    Confirm-ImportRejected { Enable-VELauncherImport -Path (Join-Path $source 'workspace') } '未找到|没有|识别'
    Confirm-ImportRejected { Enable-VELauncherImport -Path (Join-Path $source '../新 安装') } '路径|目录'
    Confirm-ImportRejected { Enable-VELauncherImport -Path '\\?\C:\test' } '路径|目录'
    Confirm-ImportRejected { Enable-VELauncherImport -Path 'relative' } '路径|目录'
    Confirm-ImportRejected { Enable-VELauncherImport -Path $r.Slot } '路径|目录|重叠|位置'
    Confirm-ImportCase ((Get-ImportSnapshot $source) -ceq $before) 'no mutations after rejection'
    Save-ImportFixture (Join-Path $direct 'origins.json') 'altered'
    Confirm-ImportRejected { Enable-VELauncherImport -Path $source } 'origins.json'
    Confirm-ImportCase (!@(Get-VEModelSources|Where-Object {$_}).Count) 'failed import leaves no stale source'
    Write-Output "Import checks passed: $script:tests"
} finally {
    if ([IO.Directory]::Exists($base) -and [IO.Path]::GetDirectoryName($base) -eq $parent -and
        [IO.Path]::GetFileName($base) -cmatch '^ve-import-[a-f0-9]{32}$' -and
        (Resolve-Path -LiteralPath $base).Path -eq $base) {
        Remove-Item -LiteralPath $base -Recurse -Force
    }
}

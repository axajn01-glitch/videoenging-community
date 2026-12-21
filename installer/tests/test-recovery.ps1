#requires -Version 5.1
# Small, inert Windows files. Never call the network, a runtime or a real launcher.
$ErrorActionPreference='Stop'
$script:Utf8=[Text.UTF8Encoding]::new($false)
. (Join-Path $PSScriptRoot '../setup-core.ps1')
$script:count=0
function Check($ok,$label) { if (!$ok) { throw $label }; $script:count++ }
function Put($path,$body) {
    [void][IO.Directory]::CreateDirectory((Split-Path $path -Parent))
    [IO.File]::WriteAllText($path,$body,$script:Utf8)
}
$parent=[IO.Path]::GetTempPath().TrimEnd('\')
$base=Join-Path $parent ('ve-resume-'+[guid]::NewGuid().ToString('n'))
$InstallDirectory=Join-Path $base '中文 安装'
$ReleaseDirectory=Join-Path $base 'media'
$SessionDirectory=Join-Path $base 'session'
$env:VIDEOENGINE_REGISTRY_DIR=Join-Path $base 'registry'
$env:VIDEOENGINE_PROGRAMS_DIR=Join-Path $base 'programs'
$env:VIDEOENGINE_DESKTOP_DIR=Join-Path $base 'desktop'
$hash='a'*64
$planHash='b'*64
$slot=Join-Path $InstallDirectory ('versions/'+$hash.Substring(0,24))
$release=[pscustomobject]@{Slot=$slot;App=(Join-Path $slot 'app');Cache=(Join-Path $slot 'cache');Sha256=$hash;
    Manifest=@{version='test';delivery_revision='direct.11';channel='preview';packages=@(@{},@{sha256=$planHash})}}
$plan=@{Ready=$true;Channel='preview';Resources=@(@{path='m.dat';verified=$true;sha256=('c'*64)})}
try {
    foreach ($d in @($SessionDirectory,$env:VIDEOENGINE_REGISTRY_DIR,$env:VIDEOENGINE_DESKTOP_DIR)) {
        [void][IO.Directory]::CreateDirectory($d)
    }
    $item=Join-Path $release.Cache 'm.dat.part'
    Put $item '123'
    Start-VECheckpoint $release $plan
    Set-VECheckpoint $release 'runtime'
    Set-VECheckpoint $release 'runtime' 'paused' 'fixture'
    $file=Join-Path $slot 'state/install-task.json'
    $paused=Read-VEJson $file
    Check ($paused.status -eq 'paused' -and $paused.partial[0].bytes -eq 3 -and $paused.completed[0] -eq 'prepare') 'lost checkpoint'
    Check ((Get-VEResumeRoot $release 'preview') -eq $InstallDirectory) 'did not recover the selected folder'
    Check (!(Get-VEResumeRoot $release 'stable')) 'channel leakage'
    Start-VECheckpoint $release $plan
    Check ((Read-VEJson $file).resumed -and @(Get-ChildItem (Join-Path $slot 'state') -Filter 'attempt-*.json').Count -eq 1) 'lost original attempt'
    Set-VECheckpoint $release 'complete' 'complete'
    Check (!(Get-VEResumeRoot $release 'preview')) 'completed job reoffered'
    $oldHash='34eb17afa6514d8fd416ccf243b5738b9e5e9a3035ec170e67702854e6116ed3'
    $old=Join-Path $InstallDirectory ('versions/'+$oldHash.Substring(0,24))
    $owner=Join-Path $old 'state/direct-owner.json'
    $meta=@{root=$old;manifest=$oldHash;plan=('d'*64)}
    Put $owner ($meta|ConvertTo-Json)
    Check (!@(Get-VEHistorySlots $release).Count) 'foreign plan accepted'
    $meta.plan='e778871ac9b8caac7b1d40c8b25629cae0d9eddbee13662f10acd5f5b5703f42'
    Put $owner ($meta|ConvertTo-Json)
    Check ((Get-VEHistorySlots $release) -eq $old) 'direct.7 full identity not recognized'
    $dir=Join-Path $old 'packages/direct'
    $python=Join-Path $dir 'python.tar.gz'
    Put $python 'abc'
    $digest=Get-VEFileHash $python
    $origin=@{url='https://example.invalid/python.tar.gz';bytes=3;sha256=$digest}
    $other=@{url='https://example.invalid/llama.zip';bytes=8;sha256=('f'*64)}
    Put (Join-Path $ReleaseDirectory 'installer/direct/origins.json') (@{cpython=$origin;llama=$other;sources=@()}|ConvertTo-Json)
    Put (Join-Path $ReleaseDirectory 'installer/direct/wheels.lock.json') '{"wheels":[]}'
    Put (Join-Path $dir 'llama.zip.part') 'part'
    $dest=Join-Path $slot 'packages/direct'
    Put (Join-Path $dest 'python.tar.gz.part') 'a'
    Put (Join-Path $dest 'python.tar.gz') 'bad'
    $components=@(Get-VEComponentPlan $release)
    Check ($components.Count -eq 2 -and $components[0].Verified -and $components[1].Remaining -eq 4) 'missing-resource calculation'
    $release | Add-Member -NotePropertyName Components -NotePropertyValue $components
    $dest=Join-Path $slot 'packages/direct'
    Copy-VEComponentPlan $release $dest
    Check ((Get-VEFileHash (Join-Path $dest 'python.tar.gz')) -eq $digest) 'reusable archive missed'
    Check (@(Get-ChildItem -LiteralPath $dest -Filter 'damaged-*').Count -eq 1) 'damaged target not isolated'
    Check ([IO.File]::ReadAllText((Join-Path $dest 'python.tar.gz.part')) -ceq 'a') 'lost local partial'
    Put (Join-Path $dest 'llama.zip.part') 'other'
    Check ([IO.File]::ReadAllText((Join-Path $dir 'llama.zip.part')) -ceq 'part') 'mutated historical prefix'
    $spec=@{block_bytes=16MB;files=@{}}
    $spec.files[$digest]=@{blocks_sha256_128_b64=[Convert]::ToBase64String([Security.Cryptography.SHA256]::Create().ComputeHash($script:Utf8.GetBytes('abc'))[0..15])}
    $model=@{sha256=$digest;bytes=3;path='m.dat'}
    Put (Join-Path $old 'm.dat.part') 'abc'
    Check ((Get-VETrustedModelBytes $model @($old,$old) $spec 0) -eq 3) 'model block counted incorrectly'
    Put (Join-Path $old 'm.dat.part') 'bad'
    Check ((Get-VETrustedModelBytes $model @($old) $spec 0) -eq 0) 'bad model block reused'
    $prior=@{manifest=$hash;root=$InstallDirectory;slot=('versions/'+$hash.Substring(0,24));channel='preview'}
    $proof=Join-Path $slot 'install-receipt.json'
    Put $proof (@{manifest=$hash;root=$slot}|ConvertTo-Json)
    $initial=Get-VEFileHash $proof
    Set-VERepairTarget $release
    $stage=$release.Slot
    Put (Join-Path $stage 'state/direct-owner.json') (@{manifest=$hash;root=$stage;plan=$planHash}|ConvertTo-Json)
    Put (Join-Path $stage 'install-receipt.json') (@{manifest=$hash;root=$slot;repaired=$true}|ConvertTo-Json)
    function Publish-VEInstalledEntry { if (!$script:allow) { throw 'injected activation fault' } }
    $failure=$null
    try { Publish-VERepair $release $prior @{} $prior } catch { $failure=$_.Exception.Message }
    Check ($failure -eq 'injected activation fault' -and (Get-VEFileHash $proof) -ceq $initial) 'failed repair damaged active release'
    Check ((Read-VEJson (Join-Path $stage 'state/direct-owner.json')).root -eq $stage) 'candidate lost owner'
    $tx=Read-VEJson ($slot+'.swap.json')
    [IO.Directory]::Move($slot,($slot+'.prior-'+$tx.id))
    Restore-VERepairGap @{Slot=$slot;Manifest=$release.Manifest;Sha256=$hash}
    Check ((Get-VEFileHash $proof) -ceq $initial) 'interrupted rename left a broken activation'
    $script:allow=$true
    Publish-VERepair $release $prior @{} $prior
    Check ((Read-VEJson $proof).repaired -and (Read-VEJson (Join-Path $slot 'state/direct-owner.json')).root -eq $slot) 'validated repair did not publish'
    Check (@(Get-ChildItem -LiteralPath (Split-Path $slot -Parent) -Filter '*.prior-*' -Directory).Count -eq 1) 'lost retained backup'
    New-VEOptionalShortcut $prior
    $shortcut=Join-Path $env:VIDEOENGINE_DESKTOP_DIR (Get-VEEntryName 'preview')
    Check ([IO.File]::Exists($shortcut)) 'missing optional shortcut'
    $saved=Get-VEFileHash $shortcut
    New-VEOptionalShortcut $prior
    Check ((Get-VEFileHash $shortcut) -ceq $saved) 'overwrote an existing desktop shortcut'
    # Reopening a 6 GB candidate after a crash does not require an active entry.
    function Get-VEPreflight { [pscustomobject]@{Profile=$script:profile;Gpu=@{Uuid='GPU-fixture'}} }
    function Invoke-VEChild($exe,$parameters) { $script:observed=$parameters }
    $checks=@(foreach ($backend in 'h3','ming') { @{backend=$backend;torch='2.10.0+cu128';w4a8=256;sdpa=$true} })
    $script:profile='compat6-cu128'
    Put (Join-Path $slot 'state/direct-runtime.json') '{"method":"upstream"}'
    Put (Join-Path $slot 'state/compat-probe.json') (@{profile=$script:profile;gpu='GPU-fixture';passed=$true;checks=$checks}|ConvertTo-Json -Depth 6)
    $release.Cache=Join-Path $slot 'cache'
    $py=Join-Path $release.Cache 'h3-first-frame/runtime/venv/Scripts'
    foreach ($leaf in @('python311.dll','Lib/encodings/__init__.py','Lib/EXTERNALLY-MANAGED','BUILD')) { Put (Join-Path $py $leaf) 'x' }
    $pkg=@{format='direct-v1';file='runtime-plan.json'}
    Check ((Test-VEDirectGroups $release $pkg) -and $script:observed -contains '--compat6') 'interrupted 6GB projection'
    $script:profile='standard-cu130'
    Check ((Test-VEDirectGroups $release $pkg) -and $script:observed -notcontains '--compat6') '6GB exception applied to 8GB'
    $sourceFile=Join-Path $base 'resources.json'
    $receipt=Join-Path $base 'transfer.json'
    Put $sourceFile (@{files=@($model)}|ConvertTo-Json)
    Put (Join-Path $release.Cache 'm.dat') 'abc'
    $result=@{status='completed';manifest_sha256=(Get-VEFileHash $sourceFile);root=$release.Cache;files=@(
        @{path='m.dat';expected_bytes=3;sha256=$digest;status='verified'})}
    Put $receipt ($result|ConvertTo-Json -Depth 5)
    Assert-VETransferProof $receipt $sourceFile $release.Cache
    $result.files[0].status='running'
    Put $receipt ($result|ConvertTo-Json -Depth 5)
    $refused=$false
    try { Assert-VETransferProof $receipt $sourceFile $release.Cache } catch { $refused=$true }
    Check $refused 'accepted incomplete transfer'
    Write-Output "Recovery checks passed: $script:count"
} finally {
    if ([IO.Directory]::Exists($base) -and [IO.Path]::GetDirectoryName($base) -eq $parent -and
        [IO.Path]::GetFileName($base) -cmatch '^ve-resume-[a-f0-9]{32}$' -and
        (Resolve-Path -LiteralPath $base).Path -eq $base) {
        Remove-Item -LiteralPath $base -Recurse -Force
    }
}

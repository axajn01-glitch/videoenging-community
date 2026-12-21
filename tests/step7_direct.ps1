# Windows PowerShell 5.1, tiny fixtures only. Never import vendor code or touch
# a real workspace, license, installation, network connection or GPU.
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot '../installer/setup-core.ps1')
. (Join-Path $PSScriptRoot '../installer/setup-ui.ps1')
$script:Utf8=[Text.UTF8Encoding]::new($false)
$dir=[IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\')
$name='ve-direct-test-'+[guid]::NewGuid().ToString('n')
$base=Join-Path $dir $name
$ReleaseDirectory=Join-Path $base 'media'
$InstallDirectory=Join-Path $base 'target'
$SessionDirectory=Join-Path $base 'logs'
$env:VIDEOENGINE_REGISTRY_DIR=Join-Path $base 'registry'
$env:VIDEOENGINE_PROGRAMS_DIR=Join-Path $base 'programs'
$env:VIDEOENGINE_DESKTOP_DIR=Join-Path $base 'desktop'
$script:checks=0
function Check([bool]$ok,[string]$what) {
    if (!$ok) { throw "Assertion failed: $what" }
    $script:checks++
}
function Refuse([scriptblock]$case,[string]$what,[string]$expected) {
    $problem=$null
    try { & $case | Out-Null } catch { $problem=$_.Exception.Message }
    Check ($problem -and $problem -match $expected) "$what (saw $problem)"
}
function Save($path,$body) {
    [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($path))
    [IO.File]::WriteAllText($path,$body,$script:Utf8)
}
function SaveJson($path,$body) { Save $path ($body|ConvertTo-Json -Depth 8) }
function Get-VEPreflight { [pscustomobject]@{Ready=$true;Issues=@()} }
function Get-VEDirectPythonHash { return '430df7cf0236f28727aa0729d2a29690404819c55f2f187d197864f9d990e083' }
function Test-VEFFmpegFiles { return $true }
# This stands in for the isolated subprocess, without executing a downloaded module.
function Invoke-VEChild($Executable, [string[]]$Arguments, $WorkingDirectory, $Label) {
    $script:launches++
    Check (($Arguments[0..4] -join ' ') -ceq '-I -S -B -X utf8') 'isolated direct acquisition'
    Check ($Arguments[5] -eq (Join-Path $ReleaseDirectory 'installer/direct/direct_runtime.py')) 'expected program'
    Check ($Arguments -contains '--online' -and $Arguments -contains '--pause-file') 'explicit network and pause switches'
    $plan=$Arguments[[array]::IndexOf($Arguments,'--plan')+1]
    $receipt=$Arguments[[array]::IndexOf($Arguments,'--receipt')+1]
    SaveJson $receipt @{plan_sha256=(Get-VEFileHash $plan);passed=$script:success;http_response_bytes=$null}
}
if ([IO.Directory]::Exists($base)) { throw 'Existing fixture' }
try {
    # Exercise the same GUI decision function without displaying a form.
    $ui=@{Plan=@{Ready=$true};Territory=@{SelectedIndex=-1};Worker=$null;Result=$null}
    foreach ($choice in @(-1,0,1)) {
        $ui.Territory.SelectedIndex=$choice
        Check (!(Test-VECanConsent $ui)) 'unset, uncertain and excluded regions refused'
    }
    $ui.Territory.SelectedIndex=2
    Check (Test-VECanConsent $ui) 'explicit allowed territory'
    $ui.Plan.Ready=$false
    Check (!(Test-VECanConsent $ui)) 'territory cannot override failed preflight'
    # Display-only state never promotes a complete file to a successful install.
    [void][IO.Directory]::CreateDirectory($SessionDirectory)
    $snapshot=Join-Path $SessionDirectory 'transfer.json'
    Check ($null -eq (Read-VETransfer $SessionDirectory)) 'missing display state'
    Save $snapshot '{'
    Check ($null -eq (Read-VETransfer $SessionDirectory)) 'malformed display state'
    Write-VEProgress 'runtime' 'check' 'Python'
    Check ((Read-VETransfer $SessionDirectory).name -eq 'Python') 'replace invalid snapshot'
    Write-VEProgress 'runtime' 'download' 'Python' 100 90 40
    Check ($null -eq (Read-VETransfer $SessionDirectory)) 'reject inconsistent progress'
    $frame=@{Samples=@();PausePending=$false}
    $sample=@{scope='models';state='download';index=3;count=13;name='shard';done=2300000000;total=10000000000;net=0}
    SaveJson $snapshot $sample
    $first=Get-VETransferView $frame (Read-VETransfer $SessionDirectory) 0
    Check ($first.Percent -eq 23 -and $first.Files -eq '文件  03 / 13' -and $first.Detail -notmatch '/s') 'resume offset is not network speed'
    $sample.net=1200000
    $v=Get-VETransferView $frame $sample 1
    Check ($v.Detail -eq ((Format-VEAmount 1200000)+'/s') -and $v.Step -eq 3) 'actual new payload rate'
    foreach($sec in 2..5) { $v=Get-VETransferView $frame $sample $sec }
    Check ($v.Detail -eq '0 B/s') 'idle speed decays to zero'
    $sample.index=4
    $sample.net=9000000
    $sample.done=$sample.total
    $v=Get-VETransferView $frame $sample 6
    Check ($v.Percent -eq 100 -and !$v.Finished -and $v.Detail -notmatch '/s') 'new file resets rate and only completes the file'
    $frame.PausePending=$true
    Check ((Get-VETransferView $frame $sample 7).Tag -eq '暂停中') 'pause pending'
    $frame.PausePending=$false
    $sample.state='copy'
    Check ((Get-VETransferView $frame $sample 8).Detail -eq '本地文件' -and !$frame.Samples) 'local reuse has no network rate'
    $v=Get-VETransferView $frame @{scope='selfcheck';state='render';name='clip';net=0;total=0} 9
    Check ($v.Percent -eq -1 -and !$v.Files -and !$v.Finished) 'do not invent render percentage or file count'
    $script:launches=0
    $files=@{}
    foreach ($leaf in @('direct/bootstrap.ps1','direct/direct_runtime.py','direct/origins.py','direct/origins.json','licenses/DIRECT.txt')) {
        $key='installer/'+$leaf
        $path=Join-Path $ReleaseDirectory $key
        $body=if ($key.EndsWith('.ps1')) {
            'param($Root,$Downloads,[switch]$Online)
            if (!$Online -or $Downloads.StartsWith($Root)) { throw "Unexpected bootstrap arguments" }
            $py=Join-Path $Root "h3-first-frame/runtime/venv/Scripts/python.exe"
            [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($py))
            [IO.File]::WriteAllText($py,"inert placeholder")
            $py'
        } else { 'fixture' }
        Save $path $body
        $files[$key]=Get-VEFileHash $path
    }
    foreach ($n in @('MiniMax-H3.txt','MiniMax-H3-Image.txt')) { Save (Join-Path $ReleaseDirectory ('installer/licenses/'+$n)) 'fake' }
    foreach ($n in @('models.json','ffmpeg-upstream.json')) { SaveJson (Join-Path $ReleaseDirectory ('installer/'+$n)) @{files=@();installed_bytes=0} }
    $planFile=Join-Path $ReleaseDirectory 'runtime-plan.json'
    SaveJson $planFile @{files=$files}
    $manifestFile=Join-Path $ReleaseDirectory 'manifest.json'
    $appFile=Join-Path $ReleaseDirectory 'app.zip'
    Save $appFile 'x'
    $pkg=@{file='runtime-plan.json';role='runtime';format='direct-v1';bytes=(Get-Item $planFile).Length;
        expanded_bytes=9207261103L;sha256=(Get-VEFileHash $planFile)}
    $app=@{file='app.zip';role='app';format='zip';bytes=1;expanded_bytes=1;sha256=(Get-VEFileHash $appFile)}
    $media=@{schema=1;version='fixture';channel='preview';packages=@($app,$pkg)}
    SaveJson $manifestFile $media
    $r=Get-VERelease
    $plan=Get-VEInstallPlan
    Check ($plan.Ready -and $plan.DirectPlan -ceq $pkg.sha256 -and $plan.DirectNotice -ceq $files['installer/licenses/DIRECT.txt']) 'pins notice and bootstrap'
    Check ($plan.DownloadBytes -eq 12GB -and $plan.RequiredFreeBytes -eq (18GB + 9207261104L)) 'direct archive and temporary storage budget'
    $pkg.url='https://example.invalid/blocked'
    SaveJson $manifestFile $media
    Refuse { Get-VERelease } 'direct manifest URL rejected' 'runtime-plan'
    $pkg.Remove('url')
    SaveJson $manifestFile $media
    $foreign=Join-Path $ReleaseDirectory 'installer/direct/site.py'
    Save $foreign 'unexpected'
    Refuse { Get-VEInstallPlan } 'unlisted Python module rejected' 'site.py'
    [IO.File]::Delete($foreign)
    $source=Join-Path $ReleaseDirectory 'installer/direct/origins.json'
    Save $source 'changed'
    Refuse { Get-VEInstallPlan } 'changed origin rejected' 'origins.json'
    Save $source 'fixture'
    $badZip=Join-Path $ReleaseDirectory 'runtime.zip'
    Save $badZip 'wrong'
    Refuse { Get-VEInstallPlan } 'incompatible user-supplied archive' 'runtime.zip'
    [IO.File]::Delete($badZip)
    $record=Join-Path $SessionDirectory 'consent.json'
    $consent=@{accepted=$true;manifest=$r.Sha256;direct_plan=$pkg.sha256;direct_notice=$plan.DirectNotice;
        h3=$plan.Licenses[0].sha256;h3_image=$plan.Licenses[1].sha256}
    SaveJson $record $consent
    Refuse { Install-VERelease } 'no recorded consent' '第三方'
    $consent.direct_accepted='true'
    SaveJson $record $consent
    Refuse { Install-VERelease } 'string instead of boolean' '第三方'
    $consent.direct_accepted=$true
    $consent.direct_notice='0'*64
    SaveJson $record $consent
    Refuse { Install-VERelease } 'consent bound to displayed terms' '第三方'
    $consent.direct_notice=$plan.DirectNotice
    SaveJson $record $consent
    Refuse { Install-VERelease } 'historical consent not valid for a new installation' '许可地区'
    $consent.component_rights=$true
    foreach ($area in @('unknown','excluded','Allowed',$false,@('allowed'))) {
        $consent.territory=$area
        SaveJson $record $consent
        Refuse { Install-VERelease } 'territory must be explicitly allowed' '许可地区'
        Refuse { Install-VEDirectRuntime $r $pkg } 'runtime checks the same scope' '许可地区'
    }
    $consent.territory='allowed'
    foreach ($rights in @($null,$false,'true',1,@($true))) {
        $consent.component_rights=$rights
        SaveJson $record $consent
        Refuse { Install-VERelease } 'component rights must be confirmed' '许可地区'
    }
    Check ($script:launches -eq 0 -and !(Test-Path -LiteralPath (Join-Path $InstallDirectory 'setup.lock'))) 'blocked before acquiring components or install lock'
    $consent.component_rights=$true
    SaveJson $record $consent
    Assert-VEDirectConsent $r $pkg
    $unknown=Join-Path $r.Cache 'unknown'
    Save $unknown 'preserve'
    Refuse { Expand-VEPackage $r $pkg } 'unowned runtime must not be overwritten' '未登记'
    Check ([IO.File]::ReadAllText($unknown) -ceq 'preserve') 'unknown file unchanged'
    [IO.File]::Delete($unknown)
    $pause=Join-Path $SessionDirectory 'pause.requested'
    Save $pause 'pause'
    Refuse { Expand-VEPackage $r $pkg } 'pause before bootstrap' '暂停'
    Check ($script:launches -eq 0) 'no child process before consent and preflight'
    [IO.File]::Delete($pause)
    $script:success=$false
    Refuse { Expand-VEPackage $r $pkg } 'failed receipt rejected' '回执'
    Check (!(Test-VEPackageComplete $r $pkg)) 'no marker after failed acquisition'
    $script:success=$true
    Expand-VEPackage $r $pkg
    Check (Test-VEPackageComplete $r $pkg) 'bound marker and valid receipt after retry'
    Expand-VEPackage $r $pkg
    Check ($script:launches -eq 2) 'no redundant invocation when verified'
    Save (Join-Path $r.Cache 'h3-first-frame/runtime/venv/Scripts/python.exe') 'changed'
    Check (!(Test-VEPackageComplete $r $pkg)) 'changed interpreter rejected'
    # Exercise the optional user-owned local archive independently from
    # the network route, substituting a one-entry, inert miniature archive.
    $InstallDirectory=Join-Path $base 'second-target'
    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $zip=[IO.Compression.ZipFile]::Open($badZip,'Create')
    try {
        $file=$zip.CreateEntry('h3-first-frame/runtime/venv/Scripts/python.exe')
        $data=$script:Utf8.GetBytes('inert placeholder')
        $writer=$file.Open()
        try { $writer.Write($data,0,$data.Length) } finally { $writer.Dispose() }
    } finally { $zip.Dispose() }
    $script:mini=[pscustomobject]@{file='runtime.zip';role='runtime';format='zip';bytes=(Get-Item $badZip).Length;
        expanded_bytes=$data.Length;sha256=(Get-VEFileHash $badZip)}
    function Get-VELegacyPackage { return $script:mini }
    $old=Get-VERelease
    $budget=Get-VEInstallPlan
    Check ($budget.ReusedBytes -eq $mini.bytes -and $budget.DirectDownloadEstimate -eq 0) 'local archive budget without upstream traffic'
    Expand-VEPackage $old $pkg
    Check ((Test-VEPackageComplete $old $pkg) -and ($script:launches -eq 2)) 'local archive without bootstrap or direct invocation'
    $actual=Read-VEJson (Join-Path $old.Slot 'state/direct-runtime.json')
    Check ($actual.archive_sha256 -ceq $mini.sha256 -and $actual.plan_sha256 -ceq $pkg.sha256) 'separate archive and recipe identities'
    # The runtime identity checker is tested separately with real on-disk
    # fingerprints. Ensure all three discovery paths delegate to it and
    # refuse a redirected cache rather than silently re-downloading.
    $script:sharedSlot=Join-Path $base 'legacy/versions/111111111111111111111111'
    $script:switched=[pscustomobject]@{channel='stable';root=(Join-Path $base 'daily');slot='versions/222222222222222222222222';
        manifest=('2'*64);cache=(Join-Path $sharedSlot 'cache')}
    function Get-VERuntimeSlot($Release,$Slot) {
        if ($Release.cache -ne (Join-Path $script:sharedSlot 'cache') -or $Slot -ne (Join-Path $Release.root $Release.slot)) {
            throw 'cache mismatch'
        }
        return $script:sharedSlot
    }
    function Find-VEPreviousRelease($Root,$Channel) {}
    function Read-VEChannelRelease($Channel) { if ($Channel -eq 'stable') { return $script:switched } }
    function Read-VEActivation($Root,$Channel) { return $script:switched }
    $stored=Join-Path $sharedSlot ('packages/'+$mini.sha256+'.zip')
    [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($stored))
    [void][IO.Directory]::CreateDirectory($switched.cache)
    [IO.File]::Copy($badZip,$stored)
    Save (Join-Path $sharedSlot ('state/'+$mini.sha256+'.ok')) $mini.sha256
    Check (@(Get-VEModelSources) -contains $switched.cache) 'shared verified cache in model and FFmpeg sources'
    Check ((Find-VEArchiveCache $old $mini) -eq $stored) 'shared archive can be read in place'
    Check ((Get-VERuntimePeer $old $mini) -eq $switched.cache) 'shared runtime found through bound old slot'
    $switched.cache=Join-Path $base 'foreign'
    Refuse { Get-VEModelSources } 'reject redirected model source' 'cache mismatch'
    Refuse { Find-VEArchiveCache $old $mini } 'reject redirected package root' 'cache mismatch'
    Refuse { Get-VERuntimePeer $old $mini } 'reject redirected runtime peer' 'cache mismatch'
    Write-Output "Direct installer checks passed: $script:checks (isolated fixtures only)"
} finally {
    if ([IO.Path]::GetDirectoryName($base) -eq $dir -and [IO.Path]::GetFileName($base) -ceq $name -and
        $name -cmatch '^ve-direct-test-[a-f0-9]{32}$' -and [IO.Directory]::Exists($base) -and
        (Resolve-Path -LiteralPath $base).Path -eq $base) {
        Remove-Item -LiteralPath $base -Force -Recurse
    }
}

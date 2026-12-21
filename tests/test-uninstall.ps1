#requires -Version 5.1
$ErrorActionPreference = 'Stop'
. (Join-Path (Split-Path -Parent $PSScriptRoot) 'tools/uninstall/Uninstall-VIDEOENGINE.ps1')

# Exercise filesystem removal without inspecting or changing the test runner's
# processes, Start menu, or actual installations.
function Stop-VEInstallProcesses { param($Root, $Slots) }
function Remove-VEInstalledShortcut { param($Root) }
function Get-VEInstalledShortcutRoot { return $null }

$tempRoot = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\')
$testRoot = Join-Path $tempRoot ('ve-uninstall-test-' + [guid]::NewGuid().ToString('N'))
if (Test-Path -LiteralPath $testRoot) { throw 'Unexpected existing fixture path' }
$savedRegistry = $env:VIDEOENGINE_REGISTRY_DIR
$savedPrograms = $env:VIDEOENGINE_PROGRAMS_DIR
$savedDesktop = $env:VIDEOENGINE_DESKTOP_DIR
$env:VIDEOENGINE_REGISTRY_DIR = Join-Path $testRoot 'isolated-registry'
$env:VIDEOENGINE_PROGRAMS_DIR = Join-Path $testRoot 'isolated-programs'
$env:VIDEOENGINE_DESKTOP_DIR = Join-Path $testRoot 'isolated-desktop'
$encoding = [Text.UTF8Encoding]::new($false)
$junction = $null
$longFile = $null
$script:checks = 0

function Assert-Test($Condition, $Comment) {
    if (!$Condition) { throw "FAIL: $Comment" }
    $script:checks++
}
function Assert-TestDenied([scriptblock]$Run, $Comment) {
    $denied = $false
    try { & $Run | Out-Null } catch { $denied = $true }
    Assert-Test $denied $Comment
}
function Set-TestFile($Path, $Value = 'test bytes') {
    [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($Path))
    [IO.File]::WriteAllText($Path, $Value, $encoding)
}
function Set-TestJson($Path, $Value) {
    Set-TestFile $Path (ConvertTo-Json $Value -Depth 5)
}
function New-TestSlot($Root, $Hash, [switch]$Active, $Version = '1.6-step7') {
    $leaf = $Hash.Substring(0, 24)
    $slot = Join-Path $Root ("versions\" + $leaf)
    $installTime = '2026-01-01T12:00:01.0000000Z'
    $receipt = @{
        version = $Version
        manifest = $Hash
        root = $slot
        selfcheck = Join-Path $slot 'selfcheck\verified.json'
        started = '2026-01-01T12:00:00.0000000Z'
        finished = $installTime
        license_acceptance = @{ accepted = $true; manifest = $Hash; h3 = '1'*64; h3_image = '2'*64 }
    }
    Set-TestJson (Join-Path $slot 'install-receipt.json') $receipt
    Set-TestJson (Join-Path $slot 'selfcheck\verified.json') @{state='passed'}
    Set-TestFile (Join-Path $slot 'selfcheck\shot.mp4')
    Set-TestFile (Join-Path $slot 'user-observation.json')
    Set-TestFile (Join-Path $slot 'app\videoengine\app.py')
    Set-TestFile (Join-Path $slot 'cache\test-model.bin')
    Set-TestFile (Join-Path $slot 'packages\download.zip.part')
    if ($Active) {
        Set-TestJson (Join-Path $Root 'active.json') @{slot="versions/$leaf";version=$receipt.version;installed=$installTime;gpu_uuid='test'}
        Set-TestFile (Join-Path $Root 'VIDEOENGINE.exe')
        Set-TestFile (Join-Path $Root 'installer\open.ps1')
    }
    return $slot
}
function New-TestPartial($Root, $Media) {
    $packages = @(
        @{role='app';format='zip';file='app.zip';bytes=100;expanded_bytes=200;sha256='4'*64}
        @{role='runtime';format='zip';file='runtime.zip';bytes=100;expanded_bytes=200;sha256='5'*64}
    )
    $manifest = Join-Path $Media 'manifest.json'
    Set-TestJson $manifest @{schema=1;version='1.6-step7';packages=$packages}
    Set-TestFile (Join-Path $Media 'Setup.exe')
    Set-TestFile (Join-Path $Media 'installer\setup.ps1')
    $hash = (Get-FileHash -LiteralPath $manifest -Algorithm SHA256).Hash.ToLowerInvariant()
    $slot = Join-Path $Root ('versions\' + $hash.Substring(0,24))
    $marker = Join-Path $slot ('state\' + $packages[0].sha256 + '.ok')
    Set-TestFile $marker $packages[0].sha256
    Set-TestFile (Join-Path $slot 'app\installer\models.json')
    Set-TestFile (Join-Path $slot 'cache\pending-model.bin')
    Set-TestFile (Join-Path $Root 'setup.lock') ''
    return @{Slot=$slot; Marker=$marker; Manifest=$manifest}
}

try {
    [void][IO.Directory]::CreateDirectory($testRoot)
    [void][IO.Directory]::CreateDirectory($env:VIDEOENGINE_REGISTRY_DIR)
    [void][IO.Directory]::CreateDirectory($env:VIDEOENGINE_PROGRAMS_DIR)
    [void][IO.Directory]::CreateDirectory($env:VIDEOENGINE_DESKTOP_DIR)
    $root = Join-Path $testRoot 'install with [literal] name'
    $activeSlot = New-TestSlot $root ('a'*64) -Active
    $oldSlot = New-TestSlot $root ('b'*64)
    $unknown = Join-Path $root ('versions\' + ('e'*24) + '\cache\user.bin')
    $sharedModel = Join-Path $testRoot 'external-cache\model.bin'
    $keep = @('workspace\my-film.mp4','recovery\backup.db','unrelated\keep.txt','installer\private.txt')
    foreach ($item in $keep) { Set-TestFile (Join-Path $root $item) }
    Set-TestFile $unknown
    Set-TestFile $sharedModel
    $hardLink = Join-Path $activeSlot 'cache\existing-model.bin'
    try {
        New-Item -ItemType HardLink -Path $hardLink -Target $sharedModel -ErrorAction Stop | Out-Null
        $sharedLabel = 'hardlink and junction cleanup'
    } catch {
        if (!($_.Exception -is [UnauthorizedAccessException] -or
            ($_.Exception -is [ComponentModel.Win32Exception] -and $_.Exception.NativeErrorCode -eq 5))) { throw }
        Write-Host 'SKIP actual hardlink (access denied on fixture volume); using an independent cache copy.'
        [IO.File]::Copy($sharedModel, $hardLink)
        $sharedLabel = 'independent cache cleanup'
    }
    $longDirectory = Join-Path $activeSlot ('cache\' + ('nested' * 14))
    [void][IO.Directory]::CreateDirectory($longDirectory)
    $longFile = '\\?\' + $longDirectory + '\' + ('long' * 40) + '.dat'
    [IO.File]::WriteAllText($longFile, 'long path payload')
    Assert-Test ($longFile.Length -gt 260 -and [IO.File]::Exists($longFile)) 'Fixture exceeds WinPS MAX_PATH'
    $checksPlan = Get-VEUninstallPlan -Root $root
    Assert-Test ($checksPlan.HasWork -and $checksPlan.Slots -contains $activeSlot -and $checksPlan.Slots -contains $oldSlot) 'Identifies completed versions'
    Assert-Test (![IO.File]::Exists((Join-Path $root 'setup.lock'))) 'Planning makes no locks'

    foreach ($lockName in @('setup.lock','launch.lock')) {
        $held = [IO.File]::Open((Join-Path $root $lockName), 'OpenOrCreate', 'ReadWrite', 'None')
        try {
            Assert-TestDenied { Invoke-VEUninstall -Root $root } "Rejects concurrent $lockName"
            Assert-Test ([IO.File]::Exists((Join-Path $activeSlot 'cache\test-model.bin'))) 'Busy install still intact'
        } finally { $held.Dispose() }
    }
    $lockedModel = Join-Path $activeSlot 'cache\test-model.bin'
    $heldPayload = [IO.File]::Open($lockedModel, 'Open', 'Read', 'None')
    try {
        Assert-TestDenied { Invoke-VEUninstall -Root $root } 'Reports a locked payload rather than marking success'
        Assert-Test ([IO.File]::Exists((Join-Path $root 'active.json'))) 'An interrupted cleanup keeps the active pointer'
        Assert-Test ([IO.File]::Exists((Join-Path $activeSlot 'install-receipt.json'))) 'An interrupted cleanup retains the matching receipt'
    } finally { $heldPayload.Dispose() }

    $junctionPath = Join-Path $activeSlot 'cache\linked-directory'
    try {
        New-Item -ItemType Junction -Path $junctionPath -Target ([IO.Path]::GetDirectoryName($sharedModel)) -ErrorAction Stop | Out-Null
        $junction = $junctionPath
    } catch {
        Write-Host 'SKIP actual junction (not permitted on fixture volume); checking the no-traversal branch with a simulated directory reparse flag.'
        # Deleting a nonempty real directory nonrecursively must fail. Mark it as
        # a reparse point in the attribute reader, then prove the child survives.
        $simulated = '\\?\' + (Join-Path $testRoot 'simulated-junction')
        $sentinel = $simulated + '\keep.txt'
        [void][IO.Directory]::CreateDirectory($simulated)
        [IO.File]::WriteAllText($sentinel, 'keep')
        $readAttributes = (Get-Command Get-VEUninstallAttributes).ScriptBlock
        function Get-VEUninstallAttributes([string]$Path) {
            if ($Path -eq $simulated) { return ([IO.FileAttributes]::Directory -bor [IO.FileAttributes]::ReparsePoint) }
            return (& $readAttributes $Path)
        }
        try {
            Assert-TestDenied { Remove-VEUninstallEntry $simulated ('\\?\' + $testRoot + '\') } 'Reparse directory is never traversed'
            Assert-Test ([IO.File]::Exists($sentinel)) 'Simulated link target retained'
        } finally { Set-Item Function:\Get-VEUninstallAttributes -Value $readAttributes }
    }

    Invoke-VEUninstall -Root $root | Out-Null
    foreach ($slot in @($activeSlot, $oldSlot)) {
        foreach ($item in @('app','cache','packages')) {
            Assert-Test (![IO.Directory]::Exists((Join-Path $slot $item))) "Removed installed $item"
        }
        foreach ($item in @('install-receipt.json','user-observation.json','selfcheck\shot.mp4','selfcheck\verified.json')) {
            Assert-Test ([IO.File]::Exists((Join-Path $slot $item))) "Retained acceptance evidence $item"
        }
    }
    foreach ($item in $keep) { Assert-Test ([IO.File]::Exists((Join-Path $root $item))) "Retained $item" }
    foreach ($item in @('active.json','VIDEOENGINE.exe','installer\open.ps1')) {
        Assert-Test (![IO.File]::Exists((Join-Path $root $item))) "Removed registered $item"
    }
    Assert-Test ([IO.File]::Exists($unknown)) 'Preserved unverified slot'
    Assert-Test (![IO.File]::Exists($longFile)) 'Removed a runtime file longer than MAX_PATH'
    Assert-Test ([IO.File]::ReadAllText($sharedModel) -eq 'test bytes') "Preserved shared model through $sharedLabel"
    Assert-Test (!(Get-VEUninstallPlan -Root $root).HasWork) 'Second plan has no remaining work'
    Invoke-VEUninstall -Root $root | Out-Null

    $badRoot = Join-Path $testRoot 'wrong instance'
    $foreign = New-TestSlot $badRoot ('c'*64) -Active
    $receiptFile = Join-Path $foreign 'install-receipt.json'
    $record = [IO.File]::ReadAllText($receiptFile) | ConvertFrom-Json
    $record.root = $activeSlot
    Set-TestJson $receiptFile $record
    Assert-TestDenied { Invoke-VEUninstall -Root $badRoot } 'Foreign receipt cannot authorize removal'
    Set-TestFile $receiptFile '{broken'
    Assert-TestDenied { Invoke-VEUninstall -Root $badRoot } 'Malformed active receipt blocks cleanup'
    Assert-Test ([IO.File]::Exists((Join-Path $foreign 'cache\test-model.bin'))) 'Invalid receipt leaves payload in place'
    Assert-TestDenied { Get-VEUninstallPlan -Root ([IO.Path]::GetPathRoot($testRoot)) } 'Drive root rejected at planning'

    $partialRoot = Join-Path $testRoot 'partial'
    $partial = New-TestPartial $partialRoot (Join-Path $testRoot 'media')
    Set-TestFile $partial.Marker ('9'*64)
    Assert-TestDenied { Invoke-VEUninstall -Root $partialRoot -ManifestPath $partial.Manifest } 'Mismatched partial-package marker refused'
    Assert-Test ([IO.File]::Exists((Join-Path $partial.Slot 'cache\pending-model.bin'))) 'Unverified unfinished download preserved'
    Set-TestFile $partial.Marker ('4'*64)
    $plan = Get-VEUninstallPlan -Root $partialRoot -ManifestPath $partial.Manifest
    Assert-Test ($plan.PartialSlots -contains $partial.Slot) 'Media and marker identify unfinished slot'
    $part = Join-Path $partial.Slot 'packages\direct\component.part'
    Set-TestFile $part
    Invoke-VEUninstall -Root $partialRoot -ManifestPath $partial.Manifest -KeepCache | Out-Null
    Assert-Test ([IO.File]::Exists($part) -and [IO.File]::Exists($partial.Marker)) 'Retaining partial downloads keeps their ownership markers'
    Invoke-VEUninstall -Root $partialRoot -ManifestPath $partial.Manifest | Out-Null
    Assert-Test (![IO.File]::Exists((Join-Path $partial.Slot 'cache\pending-model.bin'))) 'Verified unfinished download removed'
    Assert-Test ([IO.File]::Exists($partial.Manifest)) 'Release media retained'

    $multiRoot = Join-Path $testRoot 'previous releases'
    $current = New-TestSlot $multiRoot ('a'*64) -Active
    $obsolete = New-TestSlot $multiRoot ('b'*64)
    $pending = New-TestPartial $multiRoot (Join-Path $testRoot 'more-media')
    $activeFile = Join-Path $multiRoot 'active.json'
    $identity = [IO.File]::ReadAllText($activeFile) | ConvertFrom-Json
    $identity | Add-Member -MemberType NoteProperty -Name manifest -Value (('a'*24)+('f'*40))
    Set-TestJson $activeFile $identity
    Assert-TestDenied { Get-VEUninstallPlan -Root $multiRoot } 'Rejects a conflicting full manifest even if the slot prefix matches'
    $identity.manifest = 'a'*64
    Set-TestJson $activeFile $identity
    $damaged = New-TestSlot $multiRoot ('d'*64)
    Set-TestFile (Join-Path $damaged 'install-receipt.json') '{bad json'
    $plan = Get-VEUninstallPlan -Root $multiRoot -ObsoleteOnly -ManifestPath $pending.Manifest
    Assert-Test ($plan.Slots.Count -eq 1 -and $plan.Slots -contains $obsolete) 'Old-only cleanup excludes pending downloads even with matching media'
    Assert-Test ($plan.UnverifiedSlots -contains $damaged) 'Isolates a damaged inactive record'
    $previewRecord = Join-Path $env:VIDEOENGINE_REGISTRY_DIR 'preview.json'
    $alternate = Join-Path $testRoot 'other installation'
    $registered = @{root=$alternate; slot=('versions/'+('c'*24)); cache=($obsolete.Replace('\','/')+'/cache')}
    Set-TestJson $previewRecord $registered
    Assert-TestDenied { Invoke-VEUninstall -Root $multiRoot -ObsoleteOnly } 'Refuses a shared cache with alternate directory separators'
    Assert-Test ([IO.File]::Exists((Join-Path $obsolete 'cache\test-model.bin'))) 'Shared cache retained'
    [IO.File]::Delete($previewRecord)
    $stable = Join-Path $env:VIDEOENGINE_REGISTRY_DIR 'stable.json'
    Set-TestJson $stable @{root=$multiRoot; slot=$identity.slot; workspace=(Join-Path $obsolete 'cache\workspace')}
    Assert-TestDenied { Invoke-VEUninstall -Root $multiRoot } 'Workspace protection also applies to the current installation'
    Set-TestJson $stable @{root=$multiRoot; slot=$identity.slot; workspace=(Join-Path $multiRoot 'workspace')}
    $recoverySelection=Join-Path $multiRoot 'recovery\active.json'
    $restored=Join-Path $obsolete 'cache\restored'
    Set-TestFile (Join-Path $restored 'workspace.sqlite3') 'saved project'
    Set-TestJson $recoverySelection @{id=('1'*32);home=$restored}
    Assert-TestDenied { Invoke-VEUninstall -Root $multiRoot -ObsoleteOnly } 'Restored project selected in a legacy root blocks removal'
    Assert-TestDenied { Invoke-VEUninstall -Root $multiRoot } 'Restored project protected during full uninstall'
    Assert-Test ([IO.File]::ReadAllText((Join-Path $restored 'workspace.sqlite3')) -eq 'saved project') 'Work retained before any slot write'
    [IO.File]::Delete($recoverySelection)
    $external=Join-Path $testRoot 'original-root\recovery'
    Set-TestJson $stable @{root=$multiRoot;slot=$identity.slot;workspace=(Join-Path $multiRoot 'workspace');recovery=$external}
    Set-TestJson (Join-Path $external 'active.json') @{id=('1'*32);home=$restored}
    Assert-TestDenied { Invoke-VEUninstall -Root $multiRoot -ObsoleteOnly } 'Cross-root recovery location protected'
    Set-TestJson (Join-Path $external 'active.json') @{id=('1'*32);home=(Join-Path $multiRoot 'workspace')}
    $another = New-TestSlot $multiRoot ('f'*64)
    Assert-TestDenied { Invoke-VEUninstall -Root $multiRoot -ObsoleteOnly -ConfirmedPlan $plan } 'Refuses slots added after user confirmation'
    Assert-Test ([IO.File]::Exists((Join-Path $another 'cache\test-model.bin'))) 'Newly added slot was not removed'
    $fresh = Get-VEUninstallPlan -Root $multiRoot -ObsoleteOnly -ManifestPath $pending.Manifest
    Invoke-VEUninstall -Root $multiRoot -ObsoleteOnly -ManifestPath $pending.Manifest -ConfirmedPlan $fresh | Out-Null
    Assert-Test (![IO.Directory]::Exists((Join-Path $obsolete 'cache'))) 'Removed obsolete cache'
    Assert-Test ([IO.File]::Exists((Join-Path $current 'cache\test-model.bin'))) 'Active cache retained'
    Assert-Test ([IO.File]::Exists((Join-Path $pending.Slot 'cache\pending-model.bin'))) 'Resumable download retained'
    Assert-Test ([IO.File]::Exists((Join-Path $damaged 'cache\test-model.bin'))) 'Damaged inactive slot retained'
    Assert-Test ([IO.File]::Exists($activeFile) -and [IO.File]::Exists($stable)) 'Activation and channel registration retained'

    # Windows Settings and Start menu use isolated stand-ins for this test.
    . (Join-Path (Split-Path -Parent $PSScriptRoot) 'installer/uninstall-entry.ps1')
    $entryRoot = Join-Path $testRoot 'preview [test] 安装'
    $entryHash = '8'*64
    $otherHash = ('8'*24) + ('9'*40)
    $entryVersion = '1.6.6-rc.23'
    $entrySlot = New-TestSlot $entryRoot $entryHash -Active -Version $entryVersion
    $entryActive = Join-Path $entryRoot 'active.json'
    $entryState = [IO.File]::ReadAllText($entryActive) | ConvertFrom-Json
    $entryState | Add-Member NoteProperty manifest $entryHash
    $entryState | Add-Member NoteProperty channel 'preview'
    $entryState | Add-Member NoteProperty root $entryRoot
    Set-TestJson $entryActive $entryState
    Set-TestJson $previewRecord $entryState
    $stableBefore = [IO.File]::ReadAllText($stable)
    $project = Join-Path $entryRoot 'workspace\my-film.mp4'
    Set-TestFile $project 'my film'
    $entryHelper = Join-Path $entryRoot 'installer\uninstall-entry.ps1'
    $entryScript = Join-Path $entryRoot 'installer\Uninstall-VIDEOENGINE.ps1'
    Set-TestFile $entryHelper
    Set-TestFile $entryScript
    $registration = Join-Path $env:VIDEOENGINE_REGISTRY_DIR 'uninstall-preview.json'
    $startLink = Join-Path $env:VIDEOENGINE_PROGRAMS_DIR '卸载 videoenging 测试版.lnk'
    Register-VEUninstallEntryPoints -Root $entryRoot -Manifest $entryHash -Version $entryVersion -Channel 'preview' | Out-Null
    $entry = [IO.File]::ReadAllText($registration) | ConvertFrom-Json
    Assert-Test ($entry.DisplayName -match 'videoenging' -and $entry.DisplayVersion -eq $entryVersion) 'Installed apps lists the preview and version'
    Assert-Test ($entry.InstallLocation -eq $entryRoot -and $entry.Manifest -ceq $entryHash -and $entry.Channel -eq 'preview') 'Registration identifies the correct installation'
    Assert-Test ($entry.UninstallString.Contains('"' + $entryScript + '"') -and $entry.UninstallString.Contains('-FromWindows') -and $entry.UninstallString.Contains($entryHash)) 'Uninstall command quotes the script and identifies the build'
    Assert-Test ([IO.File]::Exists($startLink)) 'Start menu contains a preview uninstall shortcut'
    $shell = New-Object -ComObject WScript.Shell
    $linkArgs = $shell.CreateShortcut($startLink).Arguments
    Assert-Test ($linkArgs.Contains('"' + $entryScript + '"') -and $linkArgs.Contains('-FromWindows') -and $linkArgs.Contains($entryHash)) 'The shortcut launches the same build-specific uninstaller'
    $confirmed = Get-VEUninstallPlan -Root $entryRoot
    Assert-Test ($confirmed.ActiveManifest -ceq $entryHash) 'Confirmed plan identifies the full active manifest'
    Assert-TestDenied { Invoke-VEUninstall -Root $entryRoot -ExpectedManifest $otherHash -ConfirmedPlan $confirmed } 'A stale Windows entry cannot uninstall a build with the same slot prefix'

    # Replace the active build between confirmation and execution. Its own
    # receipt is valid, and the directory and visible version are unchanged.
    $receiptFile = Join-Path $entrySlot 'install-receipt.json'
    $receiptBefore = [IO.File]::ReadAllText($receiptFile)
    $changed = $receiptBefore | ConvertFrom-Json
    $changed.manifest = $otherHash
    $changed.license_acceptance.manifest = $otherHash
    Set-TestJson $receiptFile $changed
    $entryState.manifest = $otherHash
    Set-TestJson $entryActive $entryState
    Assert-Test ((Get-VEUninstallPlan -Root $entryRoot).ActiveManifest -ceq $otherHash) 'Replacement build has a valid independent plan'
    Assert-TestDenied { Invoke-VEUninstall -Root $entryRoot -ExpectedManifest $entryHash -ConfirmedPlan $confirmed } 'Changed manifest after confirmation stops uninstall'
    Assert-Test ([IO.File]::Exists((Join-Path $entrySlot 'app\videoengine\app.py')) -and [IO.File]::Exists((Join-Path $entrySlot 'cache\test-model.bin'))) 'Changed build and its cache stay intact'
    Assert-Test ([IO.File]::Exists($registration) -and [IO.File]::Exists($startLink)) 'Refused removal preserves both entry points'
    Set-TestFile $receiptFile $receiptBefore
    $entryState.manifest = $entryHash
    Set-TestJson $entryActive $entryState

    # The helper is already loaded by the time uninstall removes its files.
    [IO.File]::Delete($entryScript)
    [IO.File]::Delete($entryHelper)
    $runtimeHash = '9'*64
    Set-TestJson (Join-Path $entrySlot 'state\direct-owner.json') @{manifest=$entryHash;plan=$runtimeHash;root=$entrySlot}
    $proofs = @('state\direct-runtime.json',('state\'+$runtimeHash+'.ok'),('state\transfers\runtime-'+('b'*32)+'.json'))
    foreach ($file in $proofs) { Set-TestFile (Join-Path $entrySlot $file) }
    Invoke-VEUninstall -Root $entryRoot -KeepCache -ExpectedManifest $entryHash -ConfirmedPlan $confirmed | Out-Null
    foreach ($file in $proofs) {
        Assert-Test ([IO.File]::ReadAllText((Join-Path $entrySlot $file)) -ceq 'test bytes') "KeepCache preserves $file"
    }
    & {
        . (Join-Path (Split-Path -Parent $PSScriptRoot) 'installer/setup-core.ps1')
        $InstallDirectory = $entryRoot
        $reinstall = @{Slot=$entrySlot;Cache=(Join-Path $entrySlot 'cache');Manifest=@{channel='preview'};Sha256=$entryHash}
        $target = Initialize-VEDirectCache $reinstall @{sha256=$runtimeHash}
        Assert-Test ($target -eq (Join-Path $entrySlot 'packages/direct')) 'Same-build reinstall recognizes the retained cache'
    }
    Assert-Test ([IO.File]::ReadAllText((Join-Path $entrySlot 'cache\test-model.bin')) -eq 'test bytes') 'KeepCache preserves the model'
    Assert-Test (![IO.Directory]::Exists((Join-Path $entrySlot 'app')) -and ![IO.File]::Exists((Join-Path $entryRoot 'VIDEOENGINE.exe'))) 'KeepCache still removes the application'
    Assert-Test ([IO.File]::ReadAllText($project) -eq 'my film' -and [IO.File]::Exists((Join-Path $entrySlot 'selfcheck\shot.mp4'))) 'Project and verification media survive uninstall'
    Assert-Test (![IO.File]::Exists($previewRecord) -and ![IO.File]::Exists($registration) -and ![IO.File]::Exists($startLink)) 'Uninstall clears only its own release and Windows entries'
    Assert-Test ([IO.File]::ReadAllText($stable) -ceq $stableBefore) 'Other channel registration is unchanged'

    # An older installation cannot delete entries now assigned to another root.
    Set-TestFile (Join-Path $alternate 'VIDEOENGINE.exe')
    Set-TestFile (Join-Path $alternate 'installer\Uninstall-VIDEOENGINE.ps1')
    Set-TestFile (Join-Path $alternate 'installer\uninstall-entry.ps1')
    Register-VEUninstallEntryPoints -Root $alternate -Manifest $entryHash -Version $entryVersion -Channel 'preview' | Out-Null
    $otherRegistration = [IO.File]::ReadAllText($registration)
    $otherLink = (Get-FileHash -LiteralPath $startLink).Hash
    Remove-VEUninstallEntryPoints -Root $entryRoot -Manifest $entryHash | Out-Null
    Remove-VEUninstallEntryPoints -Root $alternate -Manifest $otherHash | Out-Null
    Assert-Test ([IO.File]::ReadAllText($registration) -ceq $otherRegistration) 'A different installation or manifest preserves the Windows registration'
    Assert-Test ((Get-FileHash -LiteralPath $startLink).Hash -ceq $otherLink) 'A different installation or manifest preserves the Start menu shortcut'
    $changedLink = $shell.CreateShortcut($startLink)
    $changedLink.TargetPath = Join-Path $alternate 'VIDEOENGINE.exe'
    $changedLink.Save()
    $foreignLinkHash = (Get-FileHash -LiteralPath $startLink).Hash
    Assert-Test ($foreignLinkHash -cne $otherLink) 'Shortcut target changed independently of the registration'
    $changedHelper = Join-Path $alternate 'installer\uninstall-entry.ps1'
    Set-TestFile $changedHelper 'different file'
    Remove-VEUninstallEntryPoints -Root $alternate -Manifest $entryHash | Out-Null
    Assert-Test ((Get-FileHash -LiteralPath $startLink).Hash -ceq $foreignLinkHash) 'A changed shortcut target is preserved even if its arguments match'
    Assert-Test ([IO.File]::ReadAllText($changedHelper) -ceq 'different file') 'Modified helper retained on cleanup'
    Assert-Test (![IO.File]::Exists((Join-Path $alternate 'installer\Uninstall-VIDEOENGINE.ps1')) -and ![IO.File]::Exists($registration)) 'Unchanged uninstaller and matching registration cleaned up'
    Write-Host "PASS: $checks install-removal assertions ($($PSVersionTable.PSVersion))."
} finally {
    $env:VIDEOENGINE_REGISTRY_DIR = $savedRegistry
    $env:VIDEOENGINE_PROGRAMS_DIR = $savedPrograms
    $env:VIDEOENGINE_DESKTOP_DIR = $savedDesktop
    # If the test aborted before unlinking the junction, remove the link itself.
    if ($junction -and [IO.Directory]::Exists($junction)) { [IO.Directory]::Delete($junction, $false) }
    $verified = [IO.Path]::GetFullPath($testRoot)
    if ([IO.Path]::GetDirectoryName($verified) -eq $tempRoot -and
        [IO.Path]::GetFileName($verified) -match '^ve-uninstall-test-[a-f0-9]{32}$' -and
        [IO.Directory]::Exists($verified) -and
        !([IO.File]::GetAttributes($verified) -band [IO.FileAttributes]::ReparsePoint)) {
        if ($longFile -and $longFile.StartsWith(('\\?\'+$verified+'\')) -and [IO.File]::Exists($longFile)) {
            [IO.File]::Delete($longFile)
        }
        Remove-Item -LiteralPath $verified -Force -Recurse
    }
}

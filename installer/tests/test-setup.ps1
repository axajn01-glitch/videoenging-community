param([string]$Output = (Join-Path ([IO.Path]::GetTempPath()) 've-setup-integration.json'))
$ErrorActionPreference='Stop'
$installer=Split-Path -Parent $PSScriptRoot
$script:Utf8=[Text.UTF8Encoding]::new($false)
. (Join-Path $installer 'setup-core.ps1')
$tests=[Collections.Generic.List[string]]::new()
function Verify([bool]$condition,[string]$label) { if (!$condition) { throw $label }; $tests.Add($label) }
Verify ((Get-VEProgressPercent 0 0) -eq 0.0) 'Empty payload progress avoids division by zero'
Verify ((Get-VEProgressPercent 2301815276 9207261103) -eq 25.0) 'Extraction progress supports the 9207261103-byte runtime'
Verify ((Get-VEProgressPercent 5934057930 5934057930) -eq 100.0) 'Download progress supports a ZIP larger than 4 GiB'
$base=Join-Path ([IO.Path]::GetTempPath()) ('ve-setup-test-'+[guid]::NewGuid().ToString('n'))
$SessionDirectory=Join-Path $base 'session'
$ReleaseDirectory=Join-Path $base 'media'
$InstallDirectory=Join-Path $base 'target'
foreach($dir in @($SessionDirectory,$ReleaseDirectory,$InstallDirectory,(Join-Path $ReleaseDirectory 'installer/licenses'))) { [IO.Directory]::CreateDirectory($dir) | Out-Null }
$long='libs/'+(('example-directory/'*16))+'payload.dat'
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
function New-TestZip($role,$name) {
    $target=Join-Path $ReleaseDirectory ($role+'.zip')
    $zip=[IO.Compression.ZipFile]::Open($target,[IO.Compression.ZipArchiveMode]::Create)
    try{
        $entry=$zip.CreateEntry($name)
        $s=$entry.Open()
        try{$s.WriteByte(65)}finally{$s.Dispose()}
    }finally{$zip.Dispose()}
    return @{role=$role;sha256=(Get-VEFileHash $target);file=($role+'.zip');bytes=(Get-Item -LiteralPath $target).Length;expanded_bytes=1}
}
$manifest=@{schema=1;version='tests';packages=@((New-TestZip 'app' 'sample.txt'),(New-TestZip 'runtime' $long))}
[IO.File]::WriteAllText((Join-Path $ReleaseDirectory 'manifest.json'),($manifest|ConvertTo-Json -Depth 5),$script:Utf8)
$r=Get-VERelease
foreach($file in @('setup.ps1','setup-core.ps1','setup-ui.ps1','open.ps1','environment.ps1','preflight.ps1')) {
    $tokens=$errors=$null
    [void][Management.Automation.Language.Parser]::ParseFile((Join-Path $installer $file),[ref]$tokens,[ref]$errors)
    Verify ($errors.Count -eq 0) ("WinPS parses "+$file)
}
foreach ($pkg in $r.Manifest.packages){Expand-VEPackage $r $pkg}
Verify ([IO.File]::ReadAllText((Join-Path $r.App 'sample.txt')) -eq 'A') 'Checked app archive extraction'
$longFile='\\?\'+$r.Cache+'\'+$long.Replace('/','\')
Verify ($longFile.Length -gt 260 -and [IO.File]::ReadAllText($longFile) -eq 'A') 'Windows long ZIP paths over 260 characters'
$stamp=[IO.File]::GetLastWriteTimeUtc($longFile).Ticks
Expand-VEPackage $r $r.Manifest.packages[1]
Verify ([IO.File]::GetLastWriteTimeUtc($longFile).Ticks -eq $stamp) 'Completed package reopens without extraction'
$hashRecord=Get-ChildItem -LiteralPath (Join-Path $r.Slot 'state/transfers') -File
Verify ($hashRecord.Count -eq 2) 'Local archive transfers recorded once per extracted package'
$appPackage=$r.Manifest.packages[0]
$appMarker=Join-Path $r.Slot ('state/'+$appPackage.sha256+'.ok')
Verify (Test-VEPackageComplete $r $appPackage) 'Exact deployment marker and installed files verified'
[IO.File]::WriteAllText($appMarker,('f'*64))
Verify (!(Test-VEPackageComplete $r $appPackage)) 'Wrong marker rejected'
[IO.File]::WriteAllText($appMarker,$appPackage.sha256)
$sample=Join-Path $r.App 'sample.txt'
[IO.File]::WriteAllText($sample,'B')
Verify (!(Test-VEPackageComplete $r $appPackage)) 'Changed installed member rejected'
Expand-VEPackage $r $appPackage
Verify ((Test-VEPackageComplete $r $appPackage) -and [IO.File]::ReadAllText($sample) -ceq 'A') 'Interrupted installation repairs application from verified media'
$bad=($r.Manifest.packages[0]|ConvertTo-Json|ConvertFrom-Json)
$bad.sha256='0'*64
$reject=$false
try{Expand-VEPackage $r $bad}catch{$reject=$true}
Verify $reject 'Altered archive hash rejected'
$target=Join-Path $SessionDirectory 'state.json'
Write-VEAtomicFile $target 'first'
Write-VEAtomicFile $target 'second'
Verify ([IO.File]::ReadAllText($target) -eq 'second') 'Published state replaced with verified state'
$reject=$false
try{Install-VERelease}catch{$reject=$true}
Verify $reject 'Worker rejects missing interactive license record before any model download'
$captured=@()
foreach($fn in @('MiniMax-H3.txt','MiniMax-H3-Image.txt')) {
    Copy-Item -LiteralPath (Join-Path $installer ('licenses/'+$fn)) -Destination (Join-Path $ReleaseDirectory ('installer/licenses/'+$fn))
}
$captured=@(Get-VELicenseRecords)
Verify ($captured.Count -eq 2 -and $captured[0].sha256 -match '^[0-9a-f]{64}$') 'Both license files resolve locally with hashes'
$childExe=Join-Path $env:SystemRoot 'System32/WindowsPowerShell/v1.0/powershell.exe'
Invoke-VEChild $childExe @('-NoProfile','-Command','exit 0') $base 'success'
Verify $true 'Child success exit code captured by Windows PowerShell'
$rejected=$false
try { Invoke-VEChild $childExe @('-NoProfile','-Command','exit 5') $base 'failure' }
catch { $rejected=$_.Exception.Message -match '5' }
Verify $rejected 'Child nonzero exit code propagated by Windows PowerShell'
$body=[ordered]@{passed=$true;framework=[Environment]::Version.ToString();powershell=$PSVersionTable.PSVersion.ToString();checked=$tests;
 scope='Synthetic archives and production installer functions; no model licenses accepted, no GPU generation or user acceptance claimed.';at=(Get-Date).ToUniversalTime().ToString('o')}
[IO.File]::WriteAllText($Output,($body|ConvertTo-Json -Depth 4),$script:Utf8)
Write-Output ("Installer checks passed: " + $tests.Count)

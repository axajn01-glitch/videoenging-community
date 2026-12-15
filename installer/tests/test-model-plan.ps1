# Run in a fresh PowerShell process. Only synthetic model files are used.
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '../setup-core.ps1')
$base = Join-Path ([IO.Path]::GetTempPath()) ('ve-plan-' + [guid]::NewGuid().ToString('n'))
$ReleaseDirectory = $base
$InstallDirectory = Join-Path $base 'target'
$media = Join-Path $base 'media'
$local = Join-Path $base 'local'
$mediaFile = Join-Path $media 'model.bin'
$localFile = Join-Path $local 'model.bin'
$partFile = Join-Path $InstallDirectory 'model.bin.part'
function Get-VERelease {
    [pscustomobject]@{Manifest=@{packages=@(); version='fixture'}; Cache=$InstallDirectory}
}
function Get-VEModelSources { $media; $local }
function Test-VEHardLink($Source) { return $Source -eq $localFile }
function Test-VEFFmpegFiles { return $true }
function Find-VEPreviousRelease {}
function Assert-VEUpgradeHandoff {}
function Get-VELicenseRecords {}
function Write-VEStatus {}
function Get-VEPreflight { [pscustomobject]@{Ready=$true; Issues=@()} }
function Read-VEJson($Path) {
    if ($Path -like '*models.json') {
        return @{files=@(@{path='model.bin'; bytes=8; sha256=$expected})}
    }
    return @{installed_bytes=0}
}
function Assert-ModelBudget($name, $required, $network, $reused) {
    $plan = Get-VEInstallPlan
    if (!$plan.Ready -or $plan.RequiredFreeBytes -ne (2GB + $required) -or
        $plan.DownloadBytes -ne $network -or $plan.ReusedBytes -ne $reused) {
        throw "Unexpected budget for $name $($plan | ConvertTo-Json -Compress)"
    }
}
try {
    foreach ($directory in @($InstallDirectory,$media,$local)) {
        [void][IO.Directory]::CreateDirectory($directory)
    }
    [IO.File]::WriteAllText($mediaFile,'12345678')
    [IO.File]::WriteAllText($localFile,'12345678')
    [IO.File]::WriteAllText($partFile,'123')
    $expected = Get-VEFileHash $mediaFile
    Assert-ModelBudget 'link preferred over copy' 0 0 8
    [IO.File]::WriteAllText($localFile,'abcdefgh')
    Assert-ModelBudget 'bad link source, staged copy protects partial' 8 0 8
    [IO.File]::WriteAllText($mediaFile,'abcdefgh')
    Assert-ModelBudget 'no valid source, download remaining bytes' 5 5 0
    [IO.File]::WriteAllText($partFile,'12345678')
    Assert-ModelBudget 'complete verified partial' 0 0 8
    [IO.File]::WriteAllText($partFile,'abcdefgh')
    Assert-ModelBudget 'bad complete partial' 8 8 0
    Write-Output '5 synthetic model budget checks passed'
} finally {
    foreach ($file in @($partFile,$mediaFile,$localFile)) { [IO.File]::Delete($file) }
    foreach ($directory in @($InstallDirectory,$media,$local,$base)) {
        if ([IO.Directory]::Exists($directory)) { [IO.Directory]::Delete($directory) }
    }
}

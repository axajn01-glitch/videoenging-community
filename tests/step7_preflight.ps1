# Run this test in its own Windows PowerShell process. The native readings are
# fixtures, allowing disk, driver, memory pressure and multi-GPU edge cases.
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '../installer/preflight.ps1')
. (Join-Path $PSScriptRoot '../installer/setup-core.ps1')
if ('VideoEngine.InstallProbe' -as [type]) { throw 'Launch in a fresh PowerShell process.' }
Add-Type @'
namespace VideoEngine {
    public class TestMemory {
        public long TotalPhysical = 16L << 30;
        public long AvailablePhysical = 4L << 30;
    }
    public static class InstallProbe {
        public static int Api = 13000;
        public static long Bytes = 100L << 30;
        public static string Format = "NTFS";
        public static TestMemory Ram = new TestMemory();
        public static TestMemory Memory() { return Ram; }
        public static int Cuda() { return Api; }
        public static long FreeBytes(string path, out string volume, out string format) {
            volume = "C:\\"; format = Format; return Bytes;
        }
    }
}
'@

function New-TestGpu([int]$Index, [string]$Name, [string]$Capability, [int]$Free, [int]$Total=8192) {
    [pscustomobject]@{Index=$Index; Name=$Name; Uuid=('GPU-' + $Index); Driver='fixture'; Readable=$true
        Capability=$Capability; TotalMiB=$Total; FreeMiB=$Free}
}
$script:Inventory = @()
function Get-VEGpuInventory { $script:Inventory }
# This process models a volume, including drive-root paths. Never write there.
# Real write/lock behavior is exercised by installer/tests/test-direct-media.ps1.
function Test-VEInstallWrite([string]$Target,[string]$ExistingParent) { }
function Inspect { Get-VEPreflight -InstallDirectory $PSScriptRoot -DownloadBytes 11GB -RequiredFreeBytes 12GB }
$checked = New-Object 'System.Collections.Generic.List[string]'
function Check([string]$Name, [bool]$Passed) {
    if (!$Passed) { throw ('Failed case ' + $Name) }
    $checked.Add($Name)
}
$r = Inspect
Check 'absent GPU reports an issue' (!$r.Ready -and !$r.Gpu)
$script:Inventory = @((New-TestGpu 0 'Busy card' '8.9' 3071), (New-TestGpu 1 'Another 8GB model' '8.6' 4000))
$r = Inspect
Check 'another compatible model and second adapter accepted' ($r.Ready -and $r.Gpu.Index -eq 1)
Check 'remaining transfer and peak-space values preserved' ($r.DownloadBytes -eq 11GB -and $r.RequiredFreeBytes -eq 12GB)
# The pinned DLL is 163 UTF-16 code units past the install root. No files are created.
$drive = [IO.Path]::GetPathRoot($PSScriptRoot)
$shortRoot = $drive + ('a' * (87 - $drive.Length))
$longRoot = $shortRoot + '长'
$shortPlan = Get-VEPreflight -InstallDirectory ($shortRoot + '\') -DownloadBytes 11GB -RequiredFreeBytes 12GB
$longPlan = Get-VEPreflight -InstallDirectory $longRoot -DownloadBytes 11GB -RequiredFreeBytes 12GB
Check '250 characters including longest DLL does not warn' ($shortPlan.Ready -and !($shortPlan.SummaryLines -match 'NumPy DLL'))
Check '251 characters including longest DLL warns without blocking' ($longPlan.Ready -and !$longPlan.Issues.Count -and
    ($longPlan.SummaryLines -match 'NumPy DLL.*251') -and $longPlan.Profile -eq 'standard-cu130')
Check 'short writable path suggested on same volume' (($longPlan.SummaryLines -join ' ').Contains($drive + 'VE'))
$script:Inventory += New-TestGpu 2 'Another eligible card' '12.0' 5000
$r = Inspect
Check 'more available dedicated memory selected' ($r.Ready -and $r.Gpu.Index -eq 2)
$script:Inventory = @((New-TestGpu 0 'Low capability' '7.0' 6000), (New-TestGpu 1 'Unsupported architecture' '11.0' 6000))
$r = Inspect
Check 'unsupported compute architecture rejected per card' (!$r.Ready -and $r.Issues.Count -eq 2)
$script:Inventory = @((New-TestGpu 0 'Insufficient total memory' '8.9' 5000 6144))
Check 'unqualified 6 GiB card rejected' (!(Inspect).Ready)
$script:Inventory = @((New-TestGpu 0 'VRAM pressure' '8.9' 3071))
Check 'insufficient free dedicated VRAM rejected' (!(Inspect).Ready)
$script:Inventory = @((New-TestGpu 0 'Eligible minimum' '7.5' 3072 7808))
Check 'sufficient VRAM at bounds accepted' ((Inspect).Ready)
[VideoEngine.InstallProbe]::Api = 12080
Check 'older CUDA driver rejected' (!(Inspect).Ready)
[VideoEngine.InstallProbe]::Api = 13000
[VideoEngine.InstallProbe]::Ram.TotalPhysical = 15GB - 1
Check 'below minimum system memory rejected' (!(Inspect).Ready)
[VideoEngine.InstallProbe]::Ram.TotalPhysical = 15GB
[VideoEngine.InstallProbe]::Bytes = 12GB - 1
Check 'one byte below peak disk budget rejected' (!(Inspect).Ready)
[VideoEngine.InstallProbe]::Bytes = 12GB
Check 'exactly sufficient disk space accepted' ((Inspect).Ready)
[VideoEngine.InstallProbe]::Format = 'FAT32'
Check 'FAT32 model file limit rejected' (!(Inspect).Ready)
[VideoEngine.InstallProbe]::Format = 'exFAT'
Check 'exFAT supports large assets' ((Inspect).Ready)
$script:Inventory[0].Readable = $false
Check 'unavailable NVIDIA statistics rejected' (!(Inspect).Ready)
$script:Inventory[0].Readable = $true
$r = Get-VEPreflight -InstallDirectory $PSCommandPath -DownloadBytes 0 -RequiredFreeBytes 0
Check 'existing file cannot be install directory' (!$r.Ready)

# 07-B. The old driver is eligible for a real probe only on the designated SKU.
$laptop = New-TestGpu 0 'NVIDIA GeForce RTX 3060 Laptop GPU' '8.6' 5000 6144
$laptop.Driver = '546.30'
$script:Inventory = @($laptop)
[VideoEngine.InstallProbe]::Api = 12030
$candidate = Inspect
Check '3060 Laptop with 546.30 selects experimental runtime' ($candidate.Ready -and $candidate.Profile -ceq 'compat6-cu128')
$longPlan = Get-VEPreflight -InstallDirectory ($longRoot + ('x' * 15)) -DownloadBytes 11GB -RequiredFreeBytes 12GB
Check 'long-path hint preserves 6 GB profile' ($longPlan.Ready -and $longPlan.Profile -ceq 'compat6-cu128' -and
    ($longPlan.SummaryLines -match 'NumPy DLL.*266'))
$laptop.Driver = '528.32'
Check 'pre-528.33 Windows driver rejected' (!(Inspect).Ready)
$laptop.Driver = '528.33'
[VideoEngine.InstallProbe]::Api = 11999
Check 'CUDA API below 12 rejected' (!(Inspect).Ready)
[VideoEngine.InstallProbe]::Api = 12000
Check 'Windows CUDA 12 minimum eligible for probe' ((Inspect).Ready)
$laptop.Driver = '546.30'
$laptop.FreeMiB = 3071
Check 'compat VRAM pressure rejected' (!(Inspect).Ready)
$laptop.FreeMiB = 5000
$laptop.TotalMiB = 5999
Check 'too little physical VRAM rejected' (!(Inspect).Ready)
$laptop.TotalMiB = 6144
$laptop.Name = 'NVIDIA GeForce RTX 3060 GPU'
Check 'desktop name cannot unlock laptop profile' (!(Inspect).Ready)
$laptop.Name = 'NVIDIA GeForce RTX 3060 Laptop GPU'
$laptop.Capability = '8.9'
Check 'inconsistent laptop compute capability rejected' (!(Inspect).Ready)
$laptop.Capability = '8.6'
$laptop.Driver = 'n/a'
Check 'invalid laptop driver rejected' (!(Inspect).Ready)
$laptop.Driver = '546.30'
$standard = New-TestGpu 1 'NVIDIA GeForce RTX 4060 Laptop GPU' '8.9' 3600 8188
$script:Inventory = @($laptop, $standard)
Check 'CUDA 12 cannot select unsupported standard card' ((Inspect).Gpu.Index -eq 0)
[VideoEngine.InstallProbe]::Api = 13000
$r = Inspect
Check 'qualified standard GPU preferred over more free VRAM' ($r.Gpu.Index -eq 1 -and $r.Profile -ceq 'standard-cu130')
$script:Inventory = @($standard, $laptop)
Check 'standard GPU preferred in either order' ((Inspect).Gpu.Index -eq 1)
$standard.FreeMiB = 2000
Check 'compat mode available with newer driver and busy standard card' ((Inspect).Profile -ceq 'compat6-cu128')

# Validate the exact release gate using synthetic reports, without starting Python.
$fixture = '{"passed":true,"profile":"compat6-cu128","gpu":"GPU-0","checks":[{"backend":"h3","torch":"2.10.0+cu128","sdpa":true,"w4a8":256.0},{"backend":"ming","torch":"2.10.0+cu128","sdpa":true,"w4a8":256.0}]}'
$report = $fixture | ConvertFrom-Json
Check 'complete report on selected GPU accepted' (Test-VECompatReport $report $candidate)
Check 'missing report rejected' (!(Test-VECompatReport $null $candidate))
Check 'standard profile cannot use compat report' (!(Test-VECompatReport $report $r))
foreach ($mutation in @(
    { $report.passed = $false },
    { $report.passed = 'true' },
    { $report.profile = 'standard-cu130' },
    { $report.gpu = 'GPU-1' },
    { $report.checks = @($report.checks[0]) },
    { $report.checks[1].backend = 'h3' },
    { $report.checks[0].torch = '2.10.0+cu130' },
    { $report.checks[1].sdpa = $false },
    { $report.checks[0].w4a8 = [double]::NaN },
    { $report.checks[0].w4a8 = '256' },
    { $report.checks[0].w4a8 = 15.0 }
)) {
    $report = $fixture | ConvertFrom-Json
    & $mutation
    Check ('reject report mutation: ' + $mutation.ToString().Trim()) (!(Test-VECompatReport $report $candidate))
}
[pscustomobject]@{scope='Synthetic boundary cases'; powershell=$PSVersionTable.PSVersion.ToString(); passed=$true
    cases=$checked.ToArray()} | ConvertTo-Json -Depth 3

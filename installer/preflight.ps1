# Dot-source this file from Windows PowerShell 5.1 or later. No downloads here.
function Initialize-VEHardwareProbe {
    if ('VideoEngine.InstallProbe' -as [type]) { return }
    Add-Type -ErrorAction Stop -TypeDefinition @'
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
using System.Text;
namespace VideoEngine {
    public static class InstallProbe {
        [StructLayout(LayoutKind.Sequential)]
        public struct MemoryStatus {
            public uint Length, Load;
            public ulong TotalPhysical, AvailablePhysical, TotalPageFile, AvailablePageFile;
            public ulong TotalVirtual, AvailableVirtual, AvailableExtendedVirtual;
        }
        [DllImport("kernel32.dll", SetLastError=true)]
        static extern bool GlobalMemoryStatusEx(ref MemoryStatus status);
        [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
        static extern bool GetDiskFreeSpaceEx(string path, out ulong available, out ulong total, out ulong free);
        [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
        static extern bool GetVolumePathName(string path, StringBuilder volume, uint length);
        [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
        static extern bool GetVolumeInformation(string root, StringBuilder label, uint labelLength,
            out uint serial, out uint maxComponent, out uint flags, StringBuilder fs, uint fsLength);
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        [DllImport("nvcuda.dll")] static extern int cuInit(uint flags);
        [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
        [DllImport("nvcuda.dll")] static extern int cuDriverGetVersion(out int version);
        public static int Cuda() {
            int version;
            int code = cuInit(0);
            if (code != 0) throw new InvalidOperationException("cuInit " + code);
            code = cuDriverGetVersion(out version);
            if (code != 0) throw new InvalidOperationException("cuDriverGetVersion " + code);
            return version;
        }
        public static MemoryStatus Memory() {
            var status = new MemoryStatus();
            status.Length = (uint)Marshal.SizeOf(typeof(MemoryStatus));
            if (!GlobalMemoryStatusEx(ref status)) throw new Win32Exception();
            return status;
        }
        public static ulong FreeBytes(string path, out string volume, out string format) {
            ulong avail, total, free; uint serial, maxComponent, flags;
            var root = new StringBuilder(32768);
            var name = new StringBuilder(256);
            if (!GetDiskFreeSpaceEx(path, out avail, out total, out free) ||
                !GetVolumePathName(path, root, (uint)root.Capacity) ||
                !GetVolumeInformation(root.ToString(), null, 0, out serial, out maxComponent, out flags,
                    name, (uint)name.Capacity)) throw new Win32Exception();
            volume = root.ToString(); format = name.ToString();
            return avail;
        }
    }
}
'@
}

function Get-VEGpuInventory {
    $smi = Join-Path ([Environment]::SystemDirectory) 'nvidia-smi.exe'
    if (!(Test-Path -LiteralPath $smi -PathType Leaf)) {
        $smi = Join-Path $env:ProgramFiles 'NVIDIA Corporation/NVSMI/nvidia-smi.exe'
    }
    if (!(Test-Path -LiteralPath $smi -PathType Leaf)) { throw '系统中缺少 NVIDIA 驱动工具 nvidia-smi。' }
    $process = New-Object System.Diagnostics.Process
    try {
        $process.StartInfo.FileName = $smi
        $process.StartInfo.UseShellExecute = $false
        $process.StartInfo.CreateNoWindow = $true
        $process.StartInfo.RedirectStandardOutput = $true
        $process.StartInfo.RedirectStandardError = $true
        $process.StartInfo.Arguments = '--query-gpu=index,uuid,name,driver_version,compute_cap,memory.total,memory.free --format=csv,noheader,nounits'
        [void]$process.Start()
        $output = $process.StandardOutput.ReadToEndAsync()
        $errors = $process.StandardError.ReadToEndAsync()
        if (!$process.WaitForExit(15000)) {
            $process.Kill()
            throw 'NVIDIA 驱动查询超时。'
        }
        if ($process.ExitCode -ne 0) { throw ("nvidia-smi 返回 {0}。{1}" -f $process.ExitCode,$errors.Result.Trim()) }
        foreach ($line in ($output.Result -split '\r?\n')) {
            if (!$line.Trim()) { continue }
            $row = $line | ConvertFrom-Csv -Header Index,Uuid,Name,Driver,Capability,Total,Free
            $valid = $row.Index.Trim() -match '^\d+$' -and $row.Uuid.Trim() -match '^GPU-[0-9a-f-]+$' -and
                $row.Capability.Trim() -match '^\d+\.\d+$' -and $row.Total.Trim() -match '^\d+$' -and
                $row.Free.Trim() -match '^\d+$'
            [pscustomobject]@{
                Index = $row.Index.Trim(); Uuid = $row.Uuid.Trim(); Name = $row.Name.Trim()
                Driver = $row.Driver.Trim(); Capability = $row.Capability.Trim(); Readable = $valid
                TotalMiB = if ($valid) { [long]$row.Total.Trim() } else { $null }
                FreeMiB = if ($valid) { [long]$row.Free.Trim() } else { $null }
            }
        }
    } finally { $process.Dispose() }
}

function Get-VEGpuProfile($Gpu) {
    # Keep the experimental path scoped to the one 6 GB laptop SKU under test.
    if ($Gpu.Name -match '^(?:NVIDIA\s+)?(?:GeForce\s+)?RTX\s+3060\s+Laptop(?:\s+GPU)?$' -and
        $Gpu.Capability -eq '8.6' -and $Gpu.TotalMiB -ge 6000 -and $Gpu.TotalMiB -le 6144) {
        return 'compat6-cu128'
    }
    return 'standard-cu130'
}

function Test-VEGpu {
    param($Gpu, [int]$CudaDriverApi=13000)
    if (!$Gpu.Readable) { return '驱动未提供有效的显存、计算能力或设备标识，请更新驱动后重试。' }
    $cc = [version]$Gpu.Capability
    # Architectures compiled into the installed torch 2.10.0+cu130 Windows wheel:
    # sm_75, sm_80, sm_86, sm_90, sm_100, sm_120. Cubins run on later minor SMs.
    if ($cc.Major -notin @(7,8,9,10,12) -or ($cc.Major -eq 7 -and $cc.Minor -lt 5)) {
        return ('随包 PyTorch 未包含计算能力 {0} 对应的 CUDA 内核，请选择兼容显卡。' -f $Gpu.Capability)
    }
    if ((Get-VEGpuProfile $Gpu) -eq 'compat6-cu128') {
        # Windows CUDA 12.x minor compatibility is conditional. Verify actual
        # math and quantization with the bundled runtime before model transfer.
        if ($CudaDriverApi -lt 12000 -or $Gpu.Driver -notmatch '^\d{3}\.\d{2}$' -or
            [version]$Gpu.Driver -lt [version]'528.33') {
            return '6 GB 实验模式要求驱动支持 CUDA 12.x 或更高版本，且 Windows 驱动版本至少为 528.33。'
        }
    } else {
        # The 5A/6 workstation exposed 8188 MiB and reached 7808 MiB in step 6.
        if ($Gpu.TotalMiB -lt 7808) { return '此型号需要 8 GB 级独显。6 GB 实验模式仅针对 RTX 3060 Laptop。' }
        if ($CudaDriverApi -lt 13000) { return '标准模式需要支持 CUDA 13.0 的 NVIDIA 驱动。' }
    }
    # The recorded step 6 launch had 3419 MiB available (with CPU offload).
    if ($Gpu.FreeMiB -lt 3072) { return '当前可用独立显存不足 3 GiB，请关闭占用显卡的应用并重新检测。' }
}

function Test-VEInstallWrite([string]$Target,[string]$ExistingParent) {
    # Probe the selected root (or its nearest existing parent) without creating
    # the installation or opening a setup.lock already held by this worker.
    $folder=$null
    try {
        $name='.ve-write-'+[guid]::NewGuid().ToString('n')
        $probe=Join-Path $ExistingParent $name
        if ([IO.Directory]::Exists($Target)) {
            $lock=Join-Path $Target 'setup.lock'
            if ([IO.Directory]::Exists($lock) -or ([IO.File]::Exists($lock) -and
                ([IO.File]::GetAttributes($lock) -band [IO.FileAttributes]::ReadOnly))) {
                throw "安装锁无法写入：$lock"
            }
        } else {
            # Creating files on a drive root can be denied even if the user
            # may create and write their own directory there.
            if (Test-Path -LiteralPath $probe) { throw '写入检查目录已被占用。' }
            $folder=[IO.Directory]::CreateDirectory($probe)
            $probe=Join-Path $folder.FullName 'test'
        }
        $file=[IO.File]::Open($probe,'CreateNew','Write','None')
        try { $file.WriteByte(1) } finally {
            $file.Dispose()
            [IO.File]::Delete($probe)
        }
    } finally {
        if ($folder) { $folder.Delete($false) }
    }
}

function Get-VEPreflight {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory=$true)][ValidateNotNullOrEmpty()][string]$InstallDirectory,
        [Parameter(Mandatory=$true)][ValidateRange(0,9223372036854775807)][long]$DownloadBytes,
        [Parameter(Mandatory=$true)][ValidateRange(0,9223372036854775807)][long]$RequiredFreeBytes
    )
    $issues = New-Object 'System.Collections.Generic.List[string]'
    $lines = New-Object 'System.Collections.Generic.List[string]'
    $cuda = 0
    $gpus = @()
    $gpu = $null
    $selectedProfile = $null
    $memory = $null
    $disk = $null
    $arch = $env:PROCESSOR_ARCHITECTURE
    if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT -or
        [Environment]::OSVersion.Version.Major -lt 10 -or $arch -ne 'AMD64') {
        $issues.Add('请在 Windows 10/11 x64 电脑使用 64 位安装程序。')
    }
    try {
        Initialize-VEHardwareProbe
        $cuda = [VideoEngine.InstallProbe]::Cuda()
        $cudaText = '{0}.{1}' -f ([math]::Floor($cuda / 1000)),([math]::Floor(($cuda % 1000) / 10))
        $lines.Add(('驱动支持 CUDA {0}。' -f $cudaText))
    } catch { $issues.Add('CUDA 驱动初始化失败，请安装或更新 NVIDIA 显卡驱动后重试。' + $_.Exception.Message) }
    try {
        $gpus = @(Get-VEGpuInventory)
        if (!$gpus.Count) { throw '未检测到 NVIDIA 显卡。' }
        $reasons = New-Object 'System.Collections.Generic.List[string]'
        foreach ($item in $gpus) {
            $reason = Test-VEGpu $item $cuda
            $lines.Add(('GPU {0} {1}，驱动 {2}，计算能力 {3}，可用/总显存 {4}/{5} MiB' -f
                $item.Index,$item.Name,$item.Driver,$item.Capability,$item.FreeMiB,$item.TotalMiB))
            if ($reason) { $reasons.Add(('GPU {0} {1}：{2}' -f $item.Index,$item.Name,$reason)); continue }
            $candidate = Get-VEGpuProfile $item
            if (!$gpu -or ($candidate -eq 'standard-cu130' -and $selectedProfile -ne $candidate) -or
                ($candidate -eq $selectedProfile -and $item.FreeMiB -gt $gpu.FreeMiB)) {
                $gpu = $item
                $selectedProfile = $candidate
            }
        }
        if (!$gpu) { $issues.AddRange($reasons) }
        else {
            $lines.Add(('本次使用 GPU {0} {1}。' -f $gpu.Index,$gpu.Name))
            if ($selectedProfile -eq 'compat6-cu128') {
                $lines.Add('6 GB 实验模式 · CUDA 12.8。下载模型前将测试显卡运算。生成速度可能较慢，也可能因驱动或内存不足而失败。')
            } else { $lines.Add('标准模式 · 运行组件使用 CUDA 13.0。') }
        }
    } catch { $issues.Add('显卡信息读取失败，请确认 NVIDIA 显卡与驱动可用后重试。' + $_.Exception.Message) }
    try {
        $state = [VideoEngine.InstallProbe]::Memory()
        $memory = [pscustomobject]@{ TotalBytes=[long]$state.TotalPhysical; AvailableBytes=[long]$state.AvailablePhysical }
        $lines.Add(('系统物理内存可用 {0:N2} GiB，共 {1:N2} GiB。' -f ($memory.AvailableBytes / 1GB),($memory.TotalBytes / 1GB)))
        # The reference machine sold as 16 GB reported 15.63 GiB OS-visible.
        if ($memory.TotalBytes -lt 15GB) { $issues.Add('当前配置需要 16 GB 级系统内存（Windows 可用总量至少 15 GiB），请在满足要求的电脑重试。') }
    } catch { $issues.Add('无法读取系统物理内存，请在本机 Windows 会话中重试。' + $_.Exception.Message) }
    try {
        $probe = [IO.Path]::GetFullPath($InstallDirectory)
        # LongPathsEnabled does not cover every dependency loader. A pinned
        # SentencePiece wheel already failed at 251 characters in a local probe.
        # Warn on the longest DLL, but reject only an actual import failure.
        $numpyDll = '\versions\' + ('0' * 24) + '\cache\h3-first-frame\runtime\venv\Scripts\Lib\site-packages\numpy.libs\libscipy_openblas64_-63c857e738469261263c764a36be9436.dll'
        $dllLength = $probe.TrimEnd('\').Length + $numpyDll.Length
        if ($dllLength -gt 250) {
            $example = [IO.Path]::Combine([IO.Path]::GetPathRoot($probe),'VE')
            $lines.Add(('提示：此目录下 NumPy DLL 路径长 {0} 个字符，部分 Windows 组件可能无法加载。首次安装建议选择较短的可写空目录（如 {1}）。将先检查实际组件，再下载模型。请保留已有安装及断点。' -f $dllLength,$example))
        }
        if ([IO.File]::Exists($probe)) { throw '安装目录与已有文件重名。' }
        while (![IO.Directory]::Exists($probe)) {
            $parent = [IO.Directory]::GetParent($probe)
            if ($null -eq $parent) { throw '找不到目标驱动器。' }
            $probe = $parent.FullName
            if ([IO.File]::Exists($probe)) { throw '路径的上级与已有文件重名。' }
        }
        $volume = ''; $format = ''
        $available = [VideoEngine.InstallProbe]::FreeBytes($probe.TrimEnd('\') + '\', [ref]$volume, [ref]$format)
        $disk = [pscustomobject]@{ Volume=$volume; Format=$format; AvailableBytes=[long]$available }
        $lines.Add(('安装卷 {0}（{1}），当前可用 {2:N2} GiB。' -f $volume,$format,($available / 1GB)))
        if ($available -lt $RequiredFreeBytes) {
            $issues.Add(('还需释放 {0:N2} GiB 空间，或选择容量足够的安装位置。' -f (($RequiredFreeBytes - $available) / 1GB)))
        }
        if ($format -in @('FAT','FAT32')) { $issues.Add('模型含超过 4 GiB 的单文件，请选择 NTFS 或 exFAT 安装卷。') }
        try { Test-VEInstallWrite $InstallDirectory $probe }
        catch { $issues.Add('安装目录无法写入，请检查权限或选择其他可写目录。' + $_.Exception.Message) }
    } catch { $issues.Add('无法检查安装位置，请确认目标磁盘已连接且目录可访问。' + $_.Exception.Message) }
    $lines.Add(('待下载 {0:N2} GiB（{1:N0} 字节），安装期间还需可用空间 {2:N2} GiB。' -f
        ($DownloadBytes / 1GB),$DownloadBytes,($RequiredFreeBytes / 1GB)))
    [pscustomobject]@{
        Ready=($issues.Count -eq 0); Passed=($issues.Count -eq 0); Issues=$issues.ToArray()
        SummaryLines=$lines.ToArray(); Gpu=$gpu; Profile=$selectedProfile; Gpus=$gpus; Memory=$memory; Disk=$disk
        CudaDriverApi=$cuda; InstallDirectory=$InstallDirectory; DownloadBytes=$DownloadBytes
        RequiredFreeBytes=$RequiredFreeBytes; Architecture=$arch
    }
}

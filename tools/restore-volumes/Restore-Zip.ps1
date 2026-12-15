#requires -Version 5.1
$ErrorActionPreference = 'Stop'
$lock = $null
$partial = $null
$output = $null

function Get-Hex([byte[]]$Bytes) {
    [BitConverter]::ToString($Bytes).Replace('-', '').ToLowerInvariant()
}

function Get-StreamHash([IO.Stream]$Stream) {
    $hasher = [Security.Cryptography.SHA256]::Create()
    try { Get-Hex ($hasher.ComputeHash($Stream)) } finally { $hasher.Dispose() }
}

try {
    $root = $PSScriptRoot
    $manifest = [IO.Path]::Combine($root, 'volumes.json')
    $record = [IO.File]::ReadAllText($manifest, [Text.Encoding]::UTF8) | ConvertFrom-Json
    if ($record.schema -ne 1 -or
        $record.file -cnotin @('VIDEOENGINE-Windows-x64.zip', 'VIDEOENGINE-Windows-x64-Tester.zip') -or
        $record.sha256 -notmatch '^[0-9a-fA-F]{64}$' -or [long]$record.bytes -le 0) {
        throw '分卷清单格式错误，请核对 volumes.json。'
    }
    $parts = @($record.parts)
    if ($parts.Count -lt 1 -or $parts.Count -gt 999) { throw '分卷数量无效。' }
    $zip = [IO.Path]::Combine($root, $record.file)
    $lock = [IO.FileStream]::new($zip + '.restore.lock', [IO.FileMode]::CreateNew,
        [IO.FileAccess]::ReadWrite, [IO.FileShare]::None, 4096, [IO.FileOptions]::DeleteOnClose)
    if ([IO.File]::Exists($zip)) {
        $existing = [IO.File]::OpenRead($zip)
        try {
            if ($existing.Length -ne [long]$record.bytes -or
                (Get-StreamHash $existing) -ne $record.sha256) {
                throw '已存在同名 ZIP，但与清单不符。请先把已有文件移到别处，再重新运行。'
            }
        } finally { $existing.Dispose() }
        Write-Host "已有相同的安装包，SHA-256 校验通过。请完整解压后双击 Setup.exe。`n$zip"
        exit 0
    }

    [long]$total = 0
    for ($i = 0; $i -lt $parts.Count; $i++) {
        $part = $parts[$i]
        $name = '{0}.{1:D3}' -f $record.file, ($i + 1)
        if ($part.file -cne $name -or $part.sha256 -notmatch '^[0-9a-fA-F]{64}$' -or
            [long]$part.bytes -le 0 -or [long]$part.bytes -ge 2GB) {
            throw "分卷清单记录无效：$name"
        }
        $info = [IO.FileInfo]::new([IO.Path]::Combine($root, $name))
        if (!$info.Exists -or $info.Length -ne [long]$part.bytes) {
            throw "分卷缺失或大小不符，请重新接收：$name"
        }
        $total += [long]$part.bytes
    }
    if ($total -ne [long]$record.bytes) { throw '清单内分卷总大小与原包不符。' }
    $volume = [IO.DriveInfo]::new([IO.Path]::GetPathRoot($zip))
    if ($volume.AvailableFreeSpace -lt [long]$record.bytes) {
        throw "还原 ZIP 需要额外 $total 字节可用空间。请将整套分卷移到空间足够的磁盘。"
    }
    if ($volume.DriveFormat -eq 'FAT32' -and $total -ge 4GB) {
        throw "此卷无法保存超过 4 GiB 的文件。请将整套分卷移到 NTFS 或 exFAT 磁盘。"
    }
    $candidate = $zip + '.restoring'
    $output = [IO.File]::Open($candidate, [IO.FileMode]::CreateNew,
        [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
    $partial = $candidate

    $buffer = New-Object byte[] (1024 * 1024)
    $empty = [byte[]]@()
    foreach ($part in $parts) {
        Write-Host ("正在还原并校验 {0}" -f $part.file)
        $piece = [Security.Cryptography.SHA256]::Create()
        $inputFile = $null
        try {
            $inputFile = [IO.File]::OpenRead([IO.Path]::Combine($root, $part.file))
            if ($inputFile.Length -ne [long]$part.bytes) { throw "分卷大小不符：$($part.file)" }
            while (($count = $inputFile.Read($buffer, 0, $buffer.Length)) -gt 0) {
                $output.Write($buffer, 0, $count)
                [void]$piece.TransformBlock($buffer, 0, $count, $null, 0)
            }
            [void]$piece.TransformFinalBlock($empty, 0, 0)
            if ((Get-Hex $piece.Hash) -ne $part.sha256) {
                throw "分卷 SHA-256 不一致，请重新接收：$($part.file)"
            }
        } finally {
            if ($inputFile) { $inputFile.Dispose() }
            $piece.Dispose()
        }
    }
    Write-Host '正在读回整个安装包，核对 SHA-256。'
    $output.Flush($true)
    $output.Position = 0
    if ($output.Length -ne [long]$record.bytes -or (Get-StreamHash $output) -ne $record.sha256) {
        throw '还原内容与原始安装包的大小或 SHA-256 不一致。'
    }
    $output.Dispose()
    $output = $null
    [IO.File]::Move($partial, $zip)
    $partial = $null
    Write-Host "安装包已还原，SHA-256 校验通过。请完整解压后双击 Setup.exe。`n$zip"
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
} finally {
    if ($output) { $output.Dispose() }
    if ($partial) { [IO.File]::Delete($partial) }
    if ($lock) { $lock.Dispose() }
}

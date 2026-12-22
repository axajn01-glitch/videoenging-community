#requires -Version 5.1
$ErrorActionPreference='Stop'
$base=Split-Path $PSScriptRoot -Parent
$compiler=Join-Path $env:SystemRoot 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
$target=Join-Path ([IO.Path]::GetTempPath()) ('launcher-build-'+[guid]::NewGuid().ToString('N')+'.exe')
try {
    & $compiler /platform:x64 /nologo /target:winexe /warnaserror+ /r:System.Web.Extensions.dll /r:System.IO.Compression.dll /r:System.Drawing.dll /r:System.Windows.Forms.dll /r:System.Security.dll ("/out:"+$target) ("/win32manifest:"+(Join-Path $base 'app.manifest')) (Join-Path $base 'Launcher.cs') (Join-Path $base 'Updates.cs')
    if ($LASTEXITCODE -ne 0 -or ![IO.File]::Exists($target)) { throw 'Launcher build failed' }
    Write-Output 'Launcher compilation passed'
} finally {
    if ([IO.File]::Exists($target)) { [IO.File]::Delete($target) }
}

#requires -Version 5.1
# Operates on the actual EXE in a fresh user-profile fixture. Never starts a real installation.
param(
    [Parameter(Mandatory)][string]$Exe,
    [Parameter(Mandatory)][string]$Build,
    [Parameter(Mandatory)][string]$Scratch,
    [Parameter(Mandatory)][string]$Report
)
$ErrorActionPreference='Stop'
$utf8=[Text.UTF8Encoding]::new($false)
$checks=[Collections.Generic.List[string]]::new()
function Confirm-Package($ok,$name) {
    if (!$ok) { throw "Launcher package test failed: $name" }
    $checks.Add($name)
}
$root=Join-Path ([IO.Path]::GetFullPath($Scratch)) ('pack-'+[guid]::NewGuid().ToString('n').Substring(0,8))
if ([IO.Directory]::Exists($root)) { throw 'Existing test path' }
$env:LOCALAPPDATA=Join-Path $root 'local'
$env:USERPROFILE=Join-Path $root 'user'
$env:VIDEOENGINE_REGISTRY_DIR=Join-Path $root 'registry'
$env:VIDEOENGINE_PROGRAMS_DIR=Join-Path $root 'menu'
$env:VIDEOENGINE_DESKTOP_DIR=Join-Path $root 'desktop'
$env:VIDEOENGINE_NO_BROWSER='1'
$env:TEMP=$env:TMP=Join-Path $root 'temp'
$env:PYTHONPATH=$env:PYTHONHOME='Z:\missing-interpreter-for-test'
$env:PATH=[Environment]::SystemDirectory
foreach ($p in @($env:LOCALAPPDATA,$env:USERPROFILE,$env:VIDEOENGINE_REGISTRY_DIR,
        $env:VIDEOENGINE_PROGRAMS_DIR,$env:VIDEOENGINE_DESKTOP_DIR,$env:TEMP)) {
    [void][IO.Directory]::CreateDirectory($p)
}
function Read-Record($path) { [IO.File]::ReadAllText($path,$utf8)|ConvertFrom-Json }
function Save-Record($path,$obj) { [IO.File]::WriteAllText($path,($obj|ConvertTo-Json -Depth 8),$utf8) }
$meta=Read-Record $Build
$exePath=(Resolve-Path -LiteralPath $Exe).Path
Confirm-Package ((Get-FileHash $exePath).Hash -eq $meta.exe_sha256) 'Exact release executable'
$assembly=[Reflection.Assembly]::LoadFrom($exePath)
Confirm-Package ($assembly.GetName().ProcessorArchitecture -eq 'Amd64') 'Windows x64'
$info=[Diagnostics.FileVersionInfo]::GetVersionInfo($exePath)
Confirm-Package ($info.ProductVersion -ceq ($meta.launcher_version+'+'+$meta.launcher_commit)) 'Launcher source commit'
$names=$assembly.GetManifestResourceNames()
Confirm-Package ($names.Count -eq 5) 'Embedded resource count'
foreach ($name in $names) {
    $stream=$assembly.GetManifestResourceStream($name)
    try { $hash=(Get-FileHash -InputStream $stream).Hash.ToLowerInvariant() }
    finally { $stream.Dispose() }
    Confirm-Package ($hash -ceq $meta.resources.$name) "Resource $name"
}
$store=$assembly.GetType('Videoenging.Launcher.Store',$true)
$method=[Reflection.BindingFlags]'Static,NonPublic'
$installed=$store.GetMethod('Current',$method).Invoke($null,$null)
$identity=$installed.GetType().GetField('Info',[Reflection.BindingFlags]'NonPublic,Instance').GetValue($installed)
Confirm-Package ($identity.ManifestSha256 -ceq $meta.payload_manifest) 'Original direct manifest'
$stageMethod=$store.GetMethod('Stage',$method)
$stage=$stageMethod.Invoke($null,@($installed))
$media=Join-Path $stage 'VIDEOENGINE-Windows-x64'
$worker=Join-Path $stage 'launcher\setup.ps1'
$sessionRoot=Join-Path $root 'session'
[void][IO.Directory]::CreateDirectory($sessionRoot)
$target=Join-Path $root '中文 安装'
Save-Record (Join-Path $sessionRoot 'launcher.json') @{commit=$meta.payload_commit;manifest=$meta.payload_manifest;channel='preview'}
function Invoke-IsolatedWorker($mode,$name,$expect,[bool]$only=$false) {
    $session=Join-Path $sessionRoot $name
    [void][IO.Directory]::CreateDirectory($session)
    Save-Record (Join-Path $session 'options.json') @{upstream_only=$only}
    $ps=Join-Path ([Environment]::SystemDirectory) 'WindowsPowerShell\v1.0\powershell.exe'
    $command=@('-NoLogo','-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',('"'+$worker+'"'),
        '-Mode',$mode,'-InstallDirectory',('"'+$target+'"'),'-SessionDirectory',('"'+$session+'"'),'-ReleaseDirectory',('"'+$media+'"'))
    $child=Start-Process -FilePath $ps -ArgumentList $command -WindowStyle Hidden -PassThru
    $handle=$child.Handle
    if (!$child.WaitForExit(45000)) { throw "Timeout $name" }
    $code=$child.ExitCode
    $child.Dispose()
    $err=Join-Path $session 'error.txt'
    $message=if ([IO.File]::Exists($err)) { [IO.File]::ReadAllText($err,$utf8) } else { '' }
    if ($expect) {
        Confirm-Package ($code -eq 1 -and $message -match $expect) "$name rejected ($message)"
        return
    }
    if ($code -notin @(0,2)) { throw "$mode exit $code $message" }
    $plan=Read-Record (Join-Path $session 'result.json')
    Confirm-Package (($code -eq 0) -eq $plan.Ready -and $plan.ManifestHash -ceq $meta.payload_manifest -and
        $plan.InstallAction -eq 'Install' -and ($plan.Ready -or $plan.Issues.Count)) "$name valid preflight"
    return $plan
}
[Videoenging.Launcher.Feed]::ValidateMedia($media,$meta.payload_manifest)
$first=Invoke-IsolatedWorker 'Inspect' 'first' ''
Confirm-Package ($first.DownloadBytes -eq 80563235826L -and $first.ReusedBytes -eq 0) 'Fresh estimate'
Invoke-IsolatedWorker 'Install' 'no-consent' 'consent|许可'
Confirm-Package (![IO.File]::Exists((Join-Path $target 'active.json')) -and
    ![IO.File]::Exists((Join-Path $target 'setup.lock'))) 'No consent means no deployment'
$foreign=Join-Path $root '旧版本\cache'
[void][IO.Directory]::CreateDirectory($foreign)
$model=(Read-Record (Join-Path $media 'installer\models.json')).files[0]
$sample=Join-Path $foreign ($model.path+'.part')
[void][IO.Directory]::CreateDirectory((Split-Path $sample -Parent))
[IO.File]::WriteAllText($sample,'small test prefix')
Save-Record (Join-Path $sessionRoot 'import.json') @{manifest=$meta.payload_manifest;path=$foreign}
$withImport=Invoke-IsolatedWorker 'Inspect' 'import' ''
Confirm-Package ($withImport.ImportSummary.Models -eq 1 -and $withImport.DownloadBytes -eq $first.DownloadBytes) 'Untrusted partial is never credited'
$only=Invoke-IsolatedWorker 'Inspect' 'only' '' $true
Confirm-Package (!$only.ImportSummary -and $only.DownloadBytes -eq $first.DownloadBytes) 'Upstream only ignores migration inputs'
Confirm-Package ([IO.File]::ReadAllText($sample) -ceq 'small test prefix') 'Source unchanged'
$bad=Join-Path $media 'installer\preflight.ps1'
[IO.File]::WriteAllText($bad,'throw "untrusted input executed"',$utf8)
Invoke-IsolatedWorker 'Inspect' 'tampered' '安装文件已改变'
$restored=$stageMethod.Invoke($null,@($installed))
[Videoenging.Launcher.Feed]::ValidateMedia((Join-Path $restored 'VIDEOENGINE-Windows-x64'),$meta.payload_manifest)
Confirm-Package ($stageMethod.Invoke($null,@($installed)) -eq $restored) 'Cleaned stage is reusable'
Confirm-Package (!@(Get-ChildItem $env:VIDEOENGINE_PROGRAMS_DIR -File).Count -and
    !@(Get-ChildItem $env:VIDEOENGINE_DESKTOP_DIR -File).Count) 'No system entry before selfcheck'
Save-Record $Report @{passed=$true;exe=$meta.exe_sha256;launcher_commit=$meta.launcher_commit;payload_manifest=$meta.payload_manifest;
    tests=$checks.ToArray();ready=$first.Ready;hardware_issues=$first.Issues;measured=$first.Hardware.SummaryLines;
    scope='Real packaged staging, preflight, consent refusal and repair of an isolated cache. No model or system install.'}
Write-Output "Launcher package checks passed: $($checks.Count)"

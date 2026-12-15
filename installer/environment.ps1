function Set-VEInstalledEnvironment($Cache, $Python, $Gpu, $Slot, [switch]$ExistingOnly,
        [ValidateSet('standard-cu130','compat6-cu128')][string]$RuntimeProfile='standard-cu130') {
    $portsFile = Join-Path $Slot 'state/service-ports.json'
    $names=@('TEXT','MING','H3_IMAGE','H3','WAN')
    if ([IO.File]::Exists($portsFile)) {
        $ports=[IO.File]::ReadAllText($portsFile,[Text.Encoding]::UTF8) | ConvertFrom-Json
    } else {
        if ($ExistingOnly) { throw '安装记录缺少本地服务端口，请重新运行安装器。' }
        $listeners=@()
        $values=[ordered]@{}
        try {
            foreach ($name in $names) {
                $l=[Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback,0)
                $l.Start()
                $listeners+=$l
                $values[$name]=$l.LocalEndpoint.Port
            }
            $json=$values | ConvertTo-Json
            $temp=$portsFile + '.writing'
            [IO.File]::WriteAllText($temp,$json,[Text.UTF8Encoding]::new($false))
            [IO.File]::Move($temp,$portsFile)
            $ports=$json | ConvertFrom-Json
        } finally { foreach ($l in $listeners) { $l.Stop() } }
    }
    $taken=@()
    foreach ($name in $names) {
        $port=[int]$ports.$name
        if ($port -lt 1024 -or $port -gt 65535 -or $taken -contains $port) { throw '本地服务端口记录无效，请检查安装记录。' }
        $taken+=$port
        [Environment]::SetEnvironmentVariable(('VIDEOENGINE_'+$name+'_PORT'),$port.ToString(),'Process')
    }
    # Setup and open resolve the registry before this call, then publish activation
    # or reopen the browser after it. Keep their explicit scope across the switch.
    $launcherKeys = @('VIDEOENGINE_REGISTRY_DIR','VIDEOENGINE_PROGRAMS_DIR','VIDEOENGINE_DESKTOP_DIR','VIDEOENGINE_NO_BROWSER')
    foreach ($name in @([Environment]::GetEnvironmentVariables('Process').Keys)) {
        if (($name -match '^VIDEOENGINE_' -and $name -notin $launcherKeys -and
             $name -notmatch '^VIDEOENGINE_(TEXT|MING|H3_IMAGE|H3|WAN)_PORT$') -or
            $name -match '^(PYTHON.*|VIRTUAL_ENV|CONDA_PREFIX|CUDA_HOME|CUDA_PATH(_V[0-9_]+)?|TORCH_HOME|HF_HOME|COMFYUI_PATH)$') {
            [Environment]::SetEnvironmentVariable($name,$null,'Process')
        }
    }
    $env:VIDEOENGINE_CACHE_ROOT=$Cache
    $env:VIDEOENGINE_PROFILE=$RuntimeProfile
    $env:VIDEOENGINE_PYTHON=$Python
    $env:VIDEOENGINE_GPU_UUID=[string]$Gpu
    if ($Gpu) { $env:CUDA_VISIBLE_DEVICES=[string]$Gpu }
    if ($RuntimeProfile -eq 'compat6-cu128' -and !$Gpu) { throw '兼容模式缺少已选择的显卡标识，请重新检查安装。' }
    # All process-local caches belong to this slot, including first-run GPU tests.
    $paths = @{
        TEMP='temp'; TMP='temp'; TMPDIR='temp'; XDG_CACHE_HOME='xdg'; CUDA_CACHE_PATH='cuda'
        TORCH_HOME='torch'; TORCH_EXTENSIONS_DIR='torch-ext'; TORCHINDUCTOR_CACHE_DIR='torchinductor'
        TRITON_CACHE_DIR='triton'; HF_HOME='hf'; HF_HUB_CACHE='hf/hub'; HUGGINGFACE_HUB_CACHE='hf/hub'
        HF_ASSETS_CACHE='hf/assets'; HF_XET_CACHE='hf/xet'; PIP_CACHE_DIR='pip'
        NUMBA_CACHE_DIR='numba'; MPLCONFIGDIR='matplotlib'
    }
    foreach ($key in $paths.Keys) {
        $folder = Join-Path $Cache ('workbench/process-cache/' + $paths[$key])
        [void][IO.Directory]::CreateDirectory($folder)
        [Environment]::SetEnvironmentVariable($key,$folder,'Process')
    }
    $env:VIDEOENGINE_SELFCHECK_DIR=Join-Path $Slot 'selfcheck'
    $env:PYTHONUTF8='1'
    $env:PYTHONIOENCODING='utf-8'
    $env:PYTHONNOUSERSITE='1'
    $env:PYTHONDONTWRITEBYTECODE='1'
    $env:PATH=((Join-Path $Cache 'bin'),([IO.Path]::GetDirectoryName($Python)),(Join-Path $env:SystemRoot 'System32'),$env:SystemRoot,
        (Join-Path $env:SystemRoot 'System32/WindowsPowerShell/v1.0')) -join ';'
}

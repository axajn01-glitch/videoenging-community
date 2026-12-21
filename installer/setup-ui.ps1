function Add-VEControl($Owner,$Type,$Text,$X,$Y,$Width,$Height) {
    $c = New-Object ('System.Windows.Forms.' + $Type)
    $c.Text = $Text
    $c.Location = [Drawing.Point]::new($X,$Y)
    $c.Size = [Drawing.Size]::new($Width,$Height)
    $Owner.Controls.Add($c)
    return $c
}

function Show-VEObservation($Result) {
    $f = New-Object Windows.Forms.Form
    $f.Text='本机安装验收'
    $f.ClientSize=[Drawing.Size]::new(670,420)
    $f.Font=[Drawing.Font]::new('Microsoft YaHei UI',10)
    $f.FormBorderStyle='FixedDialog'
    $f.StartPosition='CenterParent'
    $qs = @('本次是否使用干净的目标环境，且没有配置开发工具？','是否亲眼看到了本机新生成的自检短片？','是否已成功进入本地聊天工作台？','是否需要自己进入终端补装依赖？','是否需要手填模型路径？','是否需要申请或输入 API 密钥？')
    $responses=@()
    for ($i=0;$i -lt $qs.Count;$i++) {
        $top=17+$i*41
        [void](Add-VEControl $f Label $qs[$i] 18 $top 490 28)
        $choice=Add-VEControl $f ComboBox '' 512 ($top-3) 130 29
        $choice.DropDownStyle='DropDownList'
        [void]$choice.Items.AddRange(@('是','否','未确认'))
        $responses += $choice
    }
    [void](Add-VEControl $f Label '实际遇到的问题或得到的帮助（可留空）' 18 267 578 26)
    $notes=Add-VEControl $f TextBox '' 18 294 624 57
    $notes.Multiline=$true
    $ok=Add-VEControl $f Button '保存观察结果' 487 365 155 36
    $ok.Add_Click({
        if (@($responses | Where-Object { $_.SelectedIndex -lt 0 }).Count) {
            [void][Windows.Forms.MessageBox]::Show('请分别选择实际结果。','本机安装验收')
            return
        }
        $keys=@('clean_without_development_tools','saw_real_selfcheck_clip','entered_chat','needed_terminal','needed_manual_model_paths','needed_api_key')
        $record=[ordered]@{reported_by='interactive user';at=(Get-Date).ToUniversalTime().ToString('o');install_receipt=$Result.Receipt;notes=$notes.Text}
        for($j=0;$j -lt $keys.Count;$j++) { $record[$keys[$j]]=@($true,$false,$null)[$responses[$j].SelectedIndex] }
        $file=Join-Path ([IO.Path]::GetDirectoryName($Result.Receipt)) 'user-observation.json'
        Write-VEAtomicFile $file ($record | ConvertTo-Json)
        $f.DialogResult='OK'
    })
    [void]$f.ShowDialog()
    $f.Dispose()
}

function Test-VECanConsent($Ui) {
    # Only the explicit in-territory choice qualifies. Do not infer location.
    return ($Ui.Plan -and $Ui.Plan.Ready -and !$Ui.Worker -and !$Ui.Result -and $Ui.Territory.SelectedIndex -eq 2)
}

function Start-VEWorker([string]$Action) {
    $u=$script:VeUi
    if ($u.Worker -and !$u.Worker.HasExited) { return }
    if ($Action -eq 'Install' -and (!(Test-VECanConsent $u) -or !$u.Consent.Checked)) { return }
    if ($Action -eq 'Inspect') { $u.Consent.Checked=$false }
    $session=Join-Path $SessionDirectory ([guid]::NewGuid().ToString('n'))
    [IO.Directory]::CreateDirectory($session) | Out-Null
    [IO.File]::WriteAllText((Join-Path $session 'options.json'),(@{upstream_only=$u.Upstream.Checked}|ConvertTo-Json),$script:Utf8)
    if ($Action -eq 'Install') {
        $consent=[ordered]@{accepted=$true;at=(Get-Date).ToUniversalTime().ToString('o');manifest=$u.Plan.ManifestHash;
            territory='allowed';component_rights=$true;
            statement=$u.Consent.Text;upstream_only=[bool]$u.Upstream.Checked;
            h3=$u.Plan.Licenses[0].sha256;h3_image=$u.Plan.Licenses[1].sha256;method='user checked both terms in setup GUI'}
        if ($u.Plan.DirectPlan) {
            if (!$u.DirectShown -or !$u.Plan.DirectNotice) { throw '请重新打开安装器，核对第三方许可与联网获取说明。' }
            $consent.direct_accepted=$true
            $consent.direct_plan=$u.Plan.DirectPlan
            $consent.direct_notice=$u.Plan.DirectNotice
            $consent.method='user checked model terms and direct acquisition notice in setup GUI'
        }
        [IO.File]::WriteAllText((Join-Path $session 'consent.json'),($consent|ConvertTo-Json),$script:Utf8)
    }
    $exe=Join-Path $env:SystemRoot 'System32/WindowsPowerShell/v1.0/powershell.exe'
    $arguments=@('-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',(Join-Path $PSScriptRoot 'setup.ps1'),
        '-Mode',$Action,'-InstallDirectory',$u.Path.Text,'-ReleaseDirectory',$ReleaseDirectory,'-SessionDirectory',$session)
    $u.Phase=$Action
    $u.Session=$session
    $u.Last=''
    $u.Button.Enabled=$false
    $u.Browse.Enabled=$false
    $u.Upstream.Enabled=$false
    $u.Recheck.Enabled=$false
    $u.Territory.Enabled=$false
    $u.Consent.Enabled=$false
    $u.Pause.Visible=($Action -eq 'Install')
    $u.Pause.Enabled=($Action -eq 'Install')
    $u.State.Text=if($Action -eq 'Install'){'正在部署。网络中断后可在同一目录继续。'}else{'正在检测硬件、核对本地文件并计算剩余下载量……'}
    $u.Worker=Start-Process -FilePath $exe -ArgumentList (ConvertTo-VEArgumentString $arguments) -WindowStyle Hidden -PassThru
    $u.WorkerHandle=$u.Worker.Handle
    $u.Timer.Start()
}

function Update-VEWorker {
    $u=$script:VeUi
    if (!$u.Worker) { return }
    try {
        $path=Join-Path $u.Session 'status.log'
        if ([IO.File]::Exists($path)) {
            $last=@(Get-Content -Encoding utf8 -LiteralPath $path -Tail 1 -ErrorAction SilentlyContinue)
            if ($last.Length -and $last[-1] -ne $u.Last) {
                $u.Last=$last[-1]; $u.State.Text=$u.Last
                if ($u.Phase -eq 'Install' -and $u.Last -match '正在用本机模型生成自检短片') { $u.Pause.Visible=$false }
            }
        }
        if (!$u.Worker.HasExited) { return }
        $u.Timer.Stop()
        $code=$u.Worker.ExitCode
        $u.Worker.Dispose()
        $u.Worker=$null
        $u.Pause.Visible=$false
        $u.Browse.Enabled=$true
        $u.Upstream.Enabled=$true
        $u.Recheck.Enabled=$true
        $resultPath=Join-Path $u.Session 'result.json'
        if ($u.Phase -eq 'Inspect' -and [IO.File]::Exists($resultPath)) {
            $u.Plan=Read-VEJson $resultPath
            if ([bool]$u.Plan.DirectPlan -ne [bool]$u.DirectShown) { $u.Plan=$null; throw '安装介质已改变，请重新打开安装器。' }
            $u.Territory.Enabled=[bool]$u.Plan.Ready
            $u.Consent.Enabled=Test-VECanConsent $u
            $u.State.Text=if(!$u.Plan.Ready){'请处理以下缺项后重新检查。'}
                elseif ($u.Plan.Hardware.Profile -eq 'compat6-cu128') {'6 GB 实验模式。安装时会先验证驱动与运算兼容性，仍需实机生成自检。'}
                else {'检查通过。请选择安装、使用与展示地区，再确认协议。'}
            $edition=if ($u.Plan.Channel -eq 'preview') { '测试版' } else { '正式版' }
            $summary=@("版本  $($u.Plan.Version) ($edition)") + @($u.Plan.Hardware.SummaryLines)
            if ($u.Plan.DirectDownloadEstimate) {
                $summary+=('运行组件按首次联网预留 {0:N1} GiB 计入下方估算。重试时按已校验缓存复用。' -f ($u.Plan.DirectDownloadEstimate/1GB))
            }
            $summary+=('待联网下载  {0:N2} GiB  ·  已匹配本地文件  {1:N2} GiB' -f ($u.Plan.DownloadBytes/1GB),($u.Plan.ReusedBytes/1GB))
            $summary+=('安装卷需保留  {0:N2} GiB（含 {1:N0} GiB 制作临时空间）' -f ($u.Plan.RequiredFreeBytes/1GB),($u.Plan.WorkingReserveBytes/1GB))
            if($u.Plan.ModelSource) { $summary+='本地来源  ' + $u.Plan.ModelSource }
            $u.Log.Text=($summary + @($u.Plan.Issues)) -join [Environment]::NewLine
            $u.Button.Enabled=$u.Consent.Enabled -and $u.Consent.Checked
        } elseif ($code -eq 0 -and [IO.File]::Exists($resultPath)) {
            $u.Result=Read-VEJson $resultPath
            $u.State.Text='自检片已生成。正在打开本地聊天工作台。'
            $u.Log.Text="安装收据  $($u.Result.Receipt)" + [Environment]::NewLine + "自检片  $($u.Result.SelfCheck)" + [Environment]::NewLine + '下次可从开始菜单打开 VIDEOENGINE。'
            if ($u.Result.PSObject.Properties['UninstallAvailable']) {
                if ($u.Result.UninstallAvailable) {
                    $u.Log.Text += [Environment]::NewLine + '如需卸载，在 Windows「已安装的应用」中选择「videoenging 测试版」。'
                } else {
                    $u.Log.Text += [Environment]::NewLine + '请保留安装包，卸载入口在 tools\uninstall 文件夹中。'
                }
            }
            $u.Consent.Enabled=$false
            $u.Browse.Enabled=$false
            $u.Upstream.Enabled=$false
            $u.Recheck.Text='打开工作台'
            $u.Button.Text='记录本次验收'
            $u.Button.Enabled=$true
            Start-Process -FilePath $u.Result.Launcher -WindowStyle Hidden
        } else {
            $u.Plan=$null
            $u.Consent.Checked=$false
            $u.Consent.Enabled=$false
            $u.State.Text='此项未完成。修正后可重新检查并继续。'
            $errorFile=Join-Path $u.Session 'error.txt'
            $message=if([IO.File]::Exists($errorFile)){[IO.File]::ReadAllText($errorFile,$script:Utf8)}else{"安装进程返回 $code"}
            $u.Log.Text=$message + [Environment]::NewLine + '本次日志  ' + $u.Session
        }
    } catch { $u.State.Text=$_.Exception.Message }
}

function Show-VESetup {
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing
    [Windows.Forms.Application]::EnableVisualStyles()
    # Opening existing software is a separate action. Keep Inspect/Install, including
    # consent, hardware checks, integrity checks and real self-check, unchanged.
    $existing = $null
    try { $existing = Get-VEInstalledEntry } catch { Write-VEStatus ("无法确认已有入口，转入安装检查。" + $_.Exception.Message) }
    if ($existing) {
        $prompt = @(
            "已找到相同版本 $($existing.Version) 和已核验的自检片。",
            $existing.Launcher,
            '',
            '选择「是」直接打开工作台，不重新安装、下载或生成自检片。',
            '选择「否」进入安装检查，可更改位置或重新安装。选择「取消」退出。'
        ) -join [Environment]::NewLine
        $choice = [Windows.Forms.MessageBox]::Show($prompt,'VIDEOENGINE · 打开已有安装','YesNoCancel','Question')
        if ($choice -eq 'Cancel') { return }
        if ($choice -eq 'Yes') {
            Start-Process -FilePath $existing.Launcher -WindowStyle Hidden
            return
        }
    }
    $f=New-Object Windows.Forms.Form
    $f.Text='VIDEOENGINE · 安装'
    $f.Font=[Drawing.Font]::new('Microsoft YaHei UI',10)
    $f.ClientSize=[Drawing.Size]::new(740,586)
    $f.FormBorderStyle='FixedDialog'
    $f.MaximizeBox=$false
    $f.StartPosition='CenterScreen'
    $head=Add-VEControl $f Label '安装视频引擎' 22 16 675 42
    $head.Font=[Drawing.Font]::new('Microsoft YaHei UI',19,[Drawing.FontStyle]::Bold)
    [void](Add-VEControl $f Label '安装位置' 23 66 106 26)
    $location=Add-VEControl $f TextBox $InstallDirectory 23 92 581 32
    $location.ReadOnly=$true
    $choose=Add-VEControl $f Button '更改位置' 617 90 99 33
    $source=Add-VEControl $f CheckBox '仅从上游下载缺项，跳过模型镜像、外部介质和旧版缓存' 23 130 690 26
    [void](Add-VEControl $f Label '默认先复用本地文件，模型下载可访问 Hugging Face、hf-mirror.com 和 modelscope.cn。' 23 158 690 26)
    $state=Add-VEControl $f Label '正在启动安装检查……' 23 187 694 38
    $log=Add-VEControl $f TextBox '' 23 228 693 120
    $log.Multiline=$true
    $log.ReadOnly=$true
    $log.ScrollBars='Vertical'
    $log.WordWrap=$true
    $region=Add-VEControl $f Label 'MiniMax H3 和 MiniMax-H3-Image 社区许可禁止在欧盟、英国、韩国和美国使用、复制、修改、分发或展示模型及其输出。公开发布须显著标明 AI 生成。商用与托管另有要求。' 23 355 690 49
    [void](Add-VEControl $f Label '请选择安装、使用与展示地区' 23 411 240 30)
    $territory=Add-VEControl $f ComboBox '' 267 408 446 34
    $territory.DropDownStyle='DropDownList'
    [void]$territory.Items.AddRange(@('尚不确定，暂不能安装','包括欧盟、英国、韩国或美国，不能安装','我确认全部位于许可地区'))
    $territory.SelectedIndex=-1
    $territory.Enabled=$false
    $link1=Add-VEControl $f LinkLabel '阅读 H3 协议' 23 454 146 27
    $link2=Add-VEControl $f LinkLabel '阅读 H3-Image 协议' 186 454 221 27
    $consent=Add-VEControl $f CheckBox '我已阅读并接受两份模型协议（含第 V 节和附件 A），确认有权取得并使用各组件，对素材和输出负责。' 23 481 690 47
    $directShown=@((Get-VERelease).Manifest.packages | Where-Object format -CEQ 'direct-v1').Count -eq 1
    if ($directShown) {
        $link3=Add-VEControl $f LinkLabel '第三方许可与联网获取说明' 414 454 300 27
        $link3.Add_LinkClicked({Start-Process -FilePath 'notepad.exe' -ArgumentList ('"' + (Join-Path $ReleaseDirectory 'installer/licenses/DIRECT.txt') + '"') -WindowStyle Normal})
        $consent.Text='我已阅读并接受两份模型协议（含第 V 节和附件 A）及第三方说明，确认有权取得和使用 W006、W007 及其余组件，同意联网下载缺项，对素材和输出负责。'
    }
    $consent.Enabled=$false
    $pause=Add-VEControl $f Button '暂停下载' 23 535 123 37
    $pause.Visible=$false
    $recheck=Add-VEControl $f Button '重新检查' 427 535 122 37
    $start=Add-VEControl $f Button '安装并自检' 563 535 153 37
    $start.Enabled=$false
    $f.AcceptButton=$start
    $timer=New-Object Windows.Forms.Timer
    $timer.Interval=550
    $script:VeUi=@{Path=$location;Browse=$choose;Upstream=$source;Territory=$territory;Consent=$consent;DirectShown=$directShown;State=$state;Log=$log;Recheck=$recheck;
        Button=$start;Pause=$pause;Timer=$timer;Worker=$null;Plan=$null;Result=$null;Session='';Phase='';Last=''}
    $timer.Add_Tick({Update-VEWorker})
    $link1.Add_LinkClicked({Start-Process -FilePath 'notepad.exe' -ArgumentList ('"' + (Join-Path $ReleaseDirectory 'installer/licenses/MiniMax-H3.txt') + '"') -WindowStyle Normal})
    $link2.Add_LinkClicked({Start-Process -FilePath 'notepad.exe' -ArgumentList ('"' + (Join-Path $ReleaseDirectory 'installer/licenses/MiniMax-H3-Image.txt') + '"') -WindowStyle Normal})
    $territory.Add_SelectedIndexChanged({
        $u=$script:VeUi
        $u.Consent.Checked=$false
        $u.Consent.Enabled=Test-VECanConsent $u
    })
    $consent.Add_CheckedChanged({$u=$script:VeUi; $u.Button.Enabled=((Test-VECanConsent $u) -and $u.Consent.Checked)})
    $recheck.Add_Click({
        $u=$script:VeUi
        if ($u.Result) {Start-Process -FilePath $u.Result.Launcher -WindowStyle Hidden}
        else {Start-VEWorker 'Inspect'}
    })
    $choose.Add_Click({
        $browser=New-Object Windows.Forms.FolderBrowserDialog
        $browser.Description='选择视频引擎的安装目录。项目与新版本程序分开保存。'
        $browser.SelectedPath=$script:VeUi.Path.Text
        if($browser.ShowDialog() -eq 'OK'){$script:VeUi.Path.Text=$browser.SelectedPath; $script:VeUi.Consent.Checked=$false; Start-VEWorker 'Inspect'}
        $browser.Dispose()
    })
    $source.Add_CheckedChanged({if (!$script:VeUi.Worker){ $script:VeUi.Consent.Checked=$false; Start-VEWorker 'Inspect' }})
    $start.Add_Click({if($script:VeUi.Result){Show-VEObservation $script:VeUi.Result}else{Start-VEWorker 'Install'}})
    $pause.Add_Click({
        $u=$script:VeUi
        [IO.File]::WriteAllText((Join-Path $u.Session 'pause.requested'),'pause',$script:Utf8)
        $u.Pause.Enabled=$false
        $u.State.Text='已请求暂停，正在保存当前进度。'
    })
    $f.Add_Shown({Start-VEWorker 'Inspect'})
    $f.Add_FormClosing({
        param($sender,$eventArgs)
        $u=$script:VeUi
        if ($u.Worker -and !$u.Worker.HasExited -and $u.Phase -eq 'Install') {
            $eventArgs.Cancel=$true
            $u.State.Text='安装正在进行，请保持窗口打开。网络中断后可在同一目录重试。'
        }
    })
    [void]$f.ShowDialog()
    $timer.Dispose()
    $f.Dispose()
}

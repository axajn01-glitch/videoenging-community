# The display is advisory. Only the worker exit code and receipt complete setup.
function Read-VETransfer([string]$Session) {
    try {
        $path=Join-Path $Session 'transfer.json'
        $s=[IO.File]::Open($path,'Open','Read',([IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete))
        try {
            if ($s.Length -gt 8192) { return }
            $reader=[IO.StreamReader]::new($s,[Text.Encoding]::UTF8)
            try { $v=$reader.ReadToEnd() | ConvertFrom-Json } finally { $reader.Dispose() }
        } finally { $s.Dispose() }
        if ($v.scope -notin @('prepare','runtime','models','ffmpeg','deploy','selfcheck','activate') -or
            $v.state -notin @('download','check','copy','retry','unpack','render','activate','probe','repair','waiting') -or
            $v.name -isnot [string] -or $v.name.Length -gt 260) { return }
        foreach ($key in 'index','count','done','total','net') {
            $n=$v.$key
            if (($n -isnot [int] -and $n -isnot [long]) -or $n -lt 0) { return }
        }
        if ($null -ne $v.session_net -and (($v.session_net -isnot [int] -and $v.session_net -isnot [long]) -or $v.session_net -lt 0)) { return }
        if ($v.total -gt 0 -and $v.done -gt $v.total) { return }
        if ($v.index -lt 1 -or $v.index -gt $v.count) { return }
        return $v
    } catch { return }
}

function Format-VEAmount([double]$Value) {
    if ($Value -ge 1e9) { return ('{0:0.00} GB' -f ($Value/1e9)) }
    if ($Value -ge 1e6) { return ('{0:0.0} MB' -f ($Value/1e6)) }
    if ($Value -ge 1e3) { return ('{0:0.0} KB' -f ($Value/1e3)) }
    return ('{0:0} B' -f $Value)
}

function Get-VETransferView($Ui,$Data,[double]$Seconds) {
    $step=@{prepare=1;runtime=2;models=3;ffmpeg=4;deploy=4;selfcheck=5;activate=5;complete=6}[$Data.scope]
    $tag=@{download='下载中';check='核验中';retry='重试中';copy='复用中';unpack='解压中';render='自检中';activate='配置中';complete='已完成';probe='测速中';repair='修复中';waiting='等待中'}[$Data.state]
    $heading=@('准备安装','配置运行环境','下载生成资源','部署应用','检查运行状态','安装完成')[$step-1]
    $detail=@{download='正在连接';check='校验文件';retry='等待重连';copy='本地文件';unpack='部署文件';render='本机生成';activate='写入设置';complete='自检通过';probe='选择来源';repair='修复组件';waiting='等待恢复'}[$Data.state]
    $identity="$($Data.scope)|$($Data.index)|$($Data.name)"
    $net=[long]$Data.net
    # Independent workers report cumulative counters. Older snapshots supply
    # per-file counters only. Never add the same snapshot or resume offset twice.
    if ($null -eq $Ui.Counters) { $Ui.Counters=@{} }
    $key=$identity
    $current=$net
    if ($null -ne $Data.session_net) { $key=$Data.scope; $current=[long]$Data.session_net }
    if ($current -gt $Ui.Counters[$key]) {
        $Ui.Received=[long]$Ui.Received+($current-[long]$Ui.Counters[$key])
        $Ui.Counters[$key]=$current
    }
    $eta=''
    if ($Data.state -eq 'download') {
        $eta='本文件剩余时间待估算'
        if (!$Ui.Samples -or $Ui.TransferId -cne $identity -or $net -lt $Ui.Samples[-1].Bytes) {
            $Ui.Samples=@()
            $Ui.TransferId=$identity
        }
        # A short rolling window smooths parallel responses. Only newly received
        # payload bytes count. On a stall the rate decays to zero.
        $Ui.Samples=@($Ui.Samples | Where-Object { $Seconds-$_.At -le 3.0 }) + @(@{At=$Seconds;Bytes=$net})
        $dt=$Seconds-$Ui.Samples[0].At
        if ($dt -ge 0.4) {
            $rate=($net-$Ui.Samples[0].Bytes)/$dt
            $detail=(Format-VEAmount $rate)+'/s'
            if ($rate -gt 0 -and $dt -ge 1 -and $Data.total -gt $Data.done) {
                $remaining=[Math]::Ceiling(($Data.total-$Data.done)/$rate)
                if ($remaining -lt 864000) {
                    $eta='本文件预计还需  '+[TimeSpan]::FromSeconds($remaining).ToString()
                }
            }
        } elseif ($net -gt 0) { $detail='测速中' }
    } else { $Ui.Samples=@() }
    $percent=-1
    $amount=''
    if ($Data.total -gt 0) {
        $percent=[int][Math]::Floor(100.0*$Data.done/$Data.total)
        $amount=(Format-VEAmount $Data.done)+'  /  '+(Format-VEAmount $Data.total)
    }
    if ($Data.scope -eq 'complete') { $amount=''; $percent=100 }
    $files=if ($Data.index -ge 1 -and $Data.count -gt 1) { '文件  {0:00} / {1:00}' -f $Data.index,$Data.count } else { '' }
    $finished=$Data.scope -eq 'complete'
    $overall=if ($finished) { '总进度  100%' } else { '总进度  已完成 {0} / 6 阶段' -f ($step-1) }
    $traffic='本轮接收约  '+(Format-VEAmount $Ui.Received)
    if ($Ui.Plan.DownloadBytes) { $traffic+='    ·    预计下载  '+(Format-VEAmount $Ui.Plan.DownloadBytes) }
    if ($Ui.PausePending -and $step -lt 5) {
        $tag=if ($Ui.CancelPending) { '取消中' } else { '暂停中' }
        $detail='保存进度'
        $eta=''
    } elseif ($Ui.Paused) { $tag='已暂停'; $detail='进度已保存'; $eta='' }
    return @{Step=$step;Tag=$tag;Detail=$detail;Percent=$percent;Amount=$amount;Files=$files;
             Heading=$heading;Name=($Data.name -replace '[\x00-\x1F]',' ');Finished=$finished;
             Overall=$overall;Traffic=$traffic;Eta=$eta}
}

function Set-VETransferFrame($Ui,$Data) {
    $Ui.Current=$Data
    $v=Get-VETransferView $Ui $Data $Ui.Clock.Elapsed.TotalSeconds
    $Ui.Meter.Tag=$v
    $readable=if ($v.Percent -ge 0 -and !$v.Finished) { "当前文件 $($v.Percent)%" } else { '' }
    $Ui.Meter.AccessibleName="$($v.Overall) $($v.Heading) $($v.Files) $($v.Name) $($v.Tag) $($v.Detail) $($v.Amount) $readable $($v.Traffic) $($v.Eta)"
    $Ui.Meter.Invalidate()
    $Ui.Pause.Visible=$Ui.Cancel.Visible=($v.Step -lt 5)
    $Ui.LiveNote.Text=if ($Ui.PausePending -and $v.Step -lt 5) { '正在等待当前操作安全结束并保存进度。' }
        elseif ($Ui.Paused) { '可继续安装，也可以关闭窗口。下次打开时请选择原安装位置。' }
        elseif ($Data.state -in @('retry','waiting')) { '正在等待网络或下载来源恢复。已下载的文件将保留。' }
        elseif ($Data.scope -eq 'prepare' -and ($Data.name -match '微软|Visual C\+\+' -or $Ui.Last -match '微软安装窗口')) { '系统运行库需要你的授权，请在微软安装窗口阅读许可并确认。' }
        elseif ($Data.state -eq 'repair') { '正在自动修复安装组件，请稍候。' }
        elseif ($Data.state -eq 'probe') { '正在检测可用的下载来源。' }
        elseif ($Data.state -eq 'render') { '正在用本机模型生成自检短片，请保持窗口打开。' }
        elseif ($Data.state -eq 'activate') { '自检通过，正在配置工作台入口。' }
        elseif ($Data.state -eq 'unpack') { '正在解压和部署文件，完成后会逐项核验。' }
        elseif ($Data.state -eq 'download') { '网速仅统计新接收的数据。重试可能增加流量，预计时间随网速变化。' }
        else { '正在核验本地文件，可用的资源将直接复用。' }
    $Ui.Elapsed.Text='已用时  '+$Ui.Clock.Elapsed.ToString('hh\:mm\:ss')
}

# Draw at a 680 px design width. The standard Windows dark controls stay native,
# while a single buffered PictureBox paints the steps and the current-file meter.
function New-VEOutline([single]$X,[single]$Y,[single]$Width,[single]$Height) {
    $p=[Drawing.Drawing2D.GraphicsPath]::new()
    $p.AddArc($X,$Y,$Height,$Height,90,180)
    $p.AddArc(($X+$Width-$Height),$Y,$Height,$Height,270,180)
    $p.CloseFigure()
    return $p
}

function Write-VEGraphicText($G,$Text,$Font,$Color,$X,$Y,$Width,$Height,$Align='Near') {
    $fmt=[Drawing.StringFormat]::new()
    $b=[Drawing.SolidBrush]::new([Drawing.ColorTranslator]::FromHtml($Color))
    try {
        $fmt.Alignment=$Align
        $fmt.LineAlignment='Center'
        $fmt.FormatFlags='NoWrap'
        $fmt.Trimming='EllipsisCharacter'
        $G.DrawString([string]$Text,$Font,$b,[Drawing.RectangleF]::new($X,$Y,$Width,$Height),$fmt)
    } finally { $b.Dispose(); $fmt.Dispose() }
}

function Draw-VEBrand($G,$Box,$Fonts) {
    $G.SmoothingMode='AntiAlias'
    $G.TextRenderingHint='ClearTypeGridFit'
    $G.ScaleTransform(($Box.Width/680.0),($Box.Height/44.0))
    $b=[Drawing.SolidBrush]::new([Drawing.Color]::FromArgb(166,217,255))
    try {
        # Same three facets as the workbench favicon.
        $G.TranslateTransform(0,6)
        foreach ($points in @(
            @(0,5,7.4,5,14.5,19.7,10.7,27),
            @(12,5,19.2,5,20.9,8.6,17.2,16.1),
            @(24.6,5,32,5,21.3,27,13.9,27))) {
            $polygon=for ($i=0;$i -lt 8;$i+=2) { [Drawing.PointF]::new($points[$i],$points[$i+1]) }
            $G.FillPolygon($b,[Drawing.PointF[]]$polygon)
        }
        $G.TranslateTransform(0,-6)
        Write-VEGraphicText $G 'videoenging' $Fonts.Brand '#F2F5FC' 38 0 204 42
        Write-VEGraphicText $G $Box.Tag $Fonts.Small '#A4ADBC' 282 1 398 42 'Far'
    } finally { $b.Dispose() }
}

function Draw-VEMeter($G,$Box,$Fonts) {
    $v=$Box.Tag
    if (!$v) { return }
    $G.SmoothingMode='AntiAlias'
    $G.TextRenderingHint='ClearTypeGridFit'
    $G.ScaleTransform(($Box.Width/680.0),($Box.Height/274.0))
    $ice=[Drawing.Color]::FromArgb(166,217,255)
    $line=[Drawing.Color]::FromArgb(57,65,78)
    $stroke=[Drawing.Pen]::new($line,3)
    $chip=[Drawing.SolidBrush]::new($ice)
    $track=New-VEOutline 1 149 678 80
    $badge=New-VEOutline 20 171 88 36
    $base=[Drawing.SolidBrush]::new([Drawing.Color]::FromArgb(13,16,22))
    $fill=[Drawing.Drawing2D.LinearGradientBrush]::new([Drawing.Rectangle]::new(0,149,680,80),
           [Drawing.Color]::FromArgb(35,56,76),[Drawing.Color]::FromArgb(58,99,132),0.0)
    try {
        $labels=@('准备安装','配置运行环境','下载生成资源','部署应用','检查运行状态','安装完成')
        $stroke.StartCap='Round'
        $stroke.EndCap='Round'
        for ($i=0;$i -lt 6;$i++) {
            $x=$i*115
            $stroke.Color=if ($i+1 -lt $v.Step -or $v.Finished) { $ice } elseif ($i+1 -eq $v.Step) { [Drawing.Color]::FromArgb(242,245,252) } else { $line }
            $G.DrawLine($stroke,($x+2),6,($x+103),6)
            $color=if ($i+1 -eq $v.Step) { '#F2F5FC' } elseif ($i+1 -lt $v.Step) { '#A6D9FF' } else { '#919BAA' }
            Write-VEGraphicText $G $labels[$i] $Fonts.Small $color $x 13 105 29 'Center'
        }
        Write-VEGraphicText $G $v.Heading $Fonts.Title '#F2F5FC' -2 62 460 40
        Write-VEGraphicText $G $v.Overall $Fonts.Body '#A6D9FF' 460 64 220 36 'Far'
        Write-VEGraphicText $G $v.Name $Fonts.Body '#B1BBC9' -1 103 545 30
        Write-VEGraphicText $G $v.Files $Fonts.Body '#B1BBC9' 545 103 135 30 'Far'
        Write-VEGraphicText $G $v.Traffic $Fonts.Small '#DCE8F4' -1 244 436 29
        Write-VEGraphicText $G $v.Eta $Fonts.Small '#DCE8F4' 435 244 245 29 'Far'
        $G.FillPath($base,$track)
        $saved=$G.Save()
        try {
            $G.SetClip($track)
            if ($v.Percent -gt 0) {
                $edge=[single](680*$v.Percent/100.0)
                $G.FillRectangle($fill,0,149,$edge,80)
                $stroke.Width=2
                $stroke.Color=[Drawing.Color]::FromArgb(128,$ice)
                $G.DrawLine($stroke,$edge,149,$edge,229)
            }
        } finally { $G.Restore($saved) }
        $stroke.Width=1.5
        $stroke.Color=[Drawing.Color]::FromArgb(61,75,91)
        $G.DrawPath($stroke,$track)
        $G.FillPath($chip,$badge)
        Write-VEGraphicText $G $v.Tag $Fonts.Chip '#102030' 20 170 88 36 'Center'
        Write-VEGraphicText $G $v.Detail $Fonts.Rate '#D5EBFF' 121 167 225 42
        Write-VEGraphicText $G $v.Amount $Fonts.Body '#DCE8F4' 340 168 248 42 'Far'
        $stroke.Width=3.4
        $stroke.Color=[Drawing.Color]::FromArgb(66,191,222,255)
        $G.DrawEllipse($stroke,603,163,52,52)
        $stroke.Color=$ice
        if ($v.Percent -ge 0) {
            if ($v.Percent -gt 0) { $G.DrawArc($stroke,603,163,52,52,-90,[single](3.6*$v.Percent)) }
            Write-VEGraphicText $G ($v.Percent.ToString()+'%') $Fonts.Ring '#F2F5FC' 602 163 54 52 'Center'
        } else {
            $angle=if ([Windows.Forms.SystemInformation]::IsMenuAnimationEnabled) { ([Environment]::TickCount % 1600)*0.225 } else { -90 }
            $G.DrawArc($stroke,603,163,52,52,[single]$angle,104)
        }
    } finally {
        $stroke.Dispose(); $chip.Dispose(); $track.Dispose(); $badge.Dispose(); $base.Dispose(); $fill.Dispose()
    }
}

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
    return ($Ui.Plan -and $Ui.Plan.Ready -and !$Ui.Launch -and !$Ui.Worker -and !$Ui.Result -and $Ui.Territory.SelectedIndex -eq 2)
}

function Get-VEIssueText([string]$Message) {
    # Keep technical traces, component names and private paths inside details.
    switch -Regex ($Message) {
        '重启 Windows' { return '请先重启 Windows，再打开安装器继续。' }
        '微软运行库|系统运行库' { return '系统运行库尚未就绪。请在微软窗口中完成许可确认和授权后继续。' }
        '保留字符|单独的可写文件夹|参数路径无效' { return '请使用单独的可写文件夹，避免磁盘根目录、保留字符和末尾空格。' }
        '^还需释放 [\d., ]+ GiB' { return $Message.Split('。')[0]+'。' }
        '磁盘|空间不足|disk full|No space' { return '可用空间不足或磁盘不可用，请检查磁盘或更改安装位置。' }
        '写入|权限|拒绝访问|Access denied' { return '无法写入安装位置，请选择你有权限的文件夹。' }
        '路径|文件名或扩展名太长|安装位置|目录无效' { return '请检查安装位置，选择较短、可写的文件夹。' }
        '另一个|正在使用|占用|正在运行|繁忙' { return '请先等待正在进行的任务结束，再重新检查。' }
        '驱动|显卡|显存|系统内存|CUDA' { return '显卡、驱动或内存未通过检查。请查看详情中的设备要求。' }
        '网络|连接|Timeout|HTTP|URLError|IncompleteRead|下载源' { return '暂时无法完成下载。请检查网络后在原位置继续。' }
        '自检|生成短片' { return '未能验证自检短片，安装尚未完成。请查看详情后重试。' }
        '清单|哈希|SHA-?256|校验|核验|介质|完整解压|摘要' { return '文件核验未通过，请确认安装包已完整解压后重新检查。' }
        '正式版和测试版' { return '正式版和测试版需分开安装，请更改安装位置。' }
        default { return '还需要处理一些问题。请查看详情后重新检查。' }
    }
}

function Set-VEPlanView($Ui,$Plan) {
    if ([bool]$Plan.DirectPlan -ne [bool]$Ui.DirectShown) { throw '安装介质已改变，请重新打开安装器。' }
    $Ui.Plan=$Plan
    $action=$Plan.InstallAction
    if ($action -eq 'Launch') {
        if (!$Plan.ExistingLauncher -or $Plan.ExistingLauncher -ine (Join-Path $Ui.Path.Text 'VIDEOENGINE.exe')) { throw '启动入口尚未核实，请重新检查。' }
        if ($Ui.RepairMode) { $action='Repair' }
    }
    $Ui.Launch=($action -eq 'Launch')
    $Ui.Territory.Enabled=($Plan.Ready -and !$Ui.Launch)
    $Ui.Consent.Enabled=Test-VECanConsent $Ui
    $Ui.Desktop.Enabled=!$Ui.Launch
    $Ui.Uninstall.Visible=($Plan.CanUninstall -and $Plan.Channel -eq 'preview')
    $Ui.Repair.Visible=$Ui.Launch
    $Ui.Title.Text=if ($Ui.Launch) { '已安装' } elseif ($action -eq 'Repair') { '检查与修复' } else { '准备安装' }
    $Ui.Button.Text=switch ($action) {
        'Update' { '更新软件' }
        'Resume' { '继续安装' }
        'Launch' { '启动软件' }
        'Repair' { '检查与修复' }
        default { '立即安装' }
    }
    $Ui.State.Text=if ($Ui.Launch) { '已核验当前版本与自检片，可直接打开工作台。' }
        elseif (!$Plan.Ready) { Get-VEIssueText (@($Plan.Issues)[0]) }
        elseif ($Plan.NeedsVC) { '缺少微软运行库，安装时需确认微软许可并允许系统安装。' }
        elseif ($action -eq 'Resume') { '检测到未完成的安装，确认协议后将自动接续有效进度。' }
        elseif ($action -eq 'Repair') { '确认协议后将核验并修复组件，再生成自检短片。' }
        elseif ($action -eq 'Update') { '检测到旧版。更新通过自检后才会切换入口。' }
        elseif ($Plan.Hardware.Profile -eq 'compat6-cu128') { '6 GB 实验模式。下载模型前将先验证驱动和运算兼容性。' }
        else { '检查通过。请选择安装、使用与展示地区，再确认协议。' }
    $edition=if ($Plan.Channel -eq 'preview') { '测试版' } else { '正式版' }
    $summary=@("版本  $($Plan.Version) ($edition)") + @($Plan.Issues) + @($Plan.Hardware.SummaryLines)
    $summary+=('待联网下载  {0:N2} GiB  ·  已匹配本地文件  {1:N2} GiB' -f ($Plan.DownloadBytes/1GB),($Plan.ReusedBytes/1GB))
    $summary+=('安装卷需保留  {0:N2} GiB（含 {1:N1} GiB 制作临时空间）' -f ($Plan.RequiredFreeBytes/1GB),($Plan.WorkingReserveBytes/1GB))
    if ($Plan.ModelSource) { $summary+='本地来源  ' + $Plan.ModelSource }
    $Ui.Log.Text=$summary -join [Environment]::NewLine
    $Ui.Button.Enabled=$Ui.Launch -or ($Ui.Consent.Enabled -and $Ui.Consent.Checked)
    $Ui.Stats.Tag=$Plan
    $Ui.Stats.AccessibleName=($summary -join ' ')
    $Ui.Stats.Invalidate()
}

function Show-VEIssue($Ui,[string]$Message) {
    $Ui.Plan=$null
    $Ui.Launch=$false
    $Ui.Territory.Enabled=$Ui.Consent.Checked=$Ui.Consent.Enabled=$Ui.Button.Enabled=$false
    $Ui.Browse.Enabled=$Ui.Upstream.Enabled=$Ui.Recheck.Enabled=$true
    Set-VELayout $Ui $false
    $Ui.Button.Text='立即安装'
    $Ui.Title.Text='未完成'
    $Ui.State.Text=Get-VEIssueText $Message
    $Ui.Log.Text=$Message + [Environment]::NewLine + '本次日志  ' + $Ui.Session
}

function Start-VEWorker([string]$Action) {
    $u=$script:VeUi
    if ($u.Worker) { return }
    if ($Action -eq 'Install') {
        if (!(Test-VECanConsent $u) -or !$u.Consent.Checked) { return }
        if ($u.Plan.NeedsVC -and !$u.InstallVC) {
            $reply=[Windows.Forms.MessageBox]::Show($u.Form,
                '需要下载并打开微软官方 Visual C++ 运行库安装程序。请在微软安装窗口亲自阅读并接受许可，按系统提示授权。是否继续？',
                '安装微软运行库','YesNo','Question','Button2')
            if ($reply -ne 'Yes') { return }
            $u.InstallVC=$true
        }
    }
    if ($Action -eq 'Uninstall' -and (!$u.Plan.CanUninstall -or $u.Plan.Channel -ne 'preview')) { return }
    try {
        if ($Action -eq 'Inspect') {
            $u.Plan=$null
            $u.InstallVC=$u.Launch=$u.Paused=$u.PausePending=$u.CancelPending=$false
            $u.Consent.Checked=$false
            $u.Stats.Tag=$null
            $u.Stats.Invalidate()
            $u.Title.Text=if ($u.RepairMode) { '检查与修复' } else { '准备安装' }
            $u.Button.Text='立即安装'
            $u.State.Text='正在检测硬件、核对已有文件并计算下载量…'
            $u.Log.Text=$u.State.Text
        }
        $session=Join-Path $SessionDirectory ([guid]::NewGuid().ToString('n'))
        [IO.Directory]::CreateDirectory($session) | Out-Null
        $opts=@{upstream_only=$u.Upstream.Checked;desktop_shortcut=$u.Desktop.Checked;install_vc=[bool]$u.InstallVC;repair=[bool]$u.RepairMode}
        [IO.File]::WriteAllText((Join-Path $session 'options.json'),($opts|ConvertTo-Json),$script:Utf8)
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
        $arguments=@('-NoProfile','-NonInteractive','-STA','-ExecutionPolicy','Bypass','-File')
        if ($Action -eq 'Uninstall') {
            $arguments+=@((Join-Path $ReleaseDirectory 'tools/uninstall/Uninstall-VIDEOENGINE.ps1'),'-InstallDirectory',$u.Path.Text)
            $u.State.Text='请在卸载窗口核对范围。默认保留项目、成片、模型和运行组件。'
        } else {
            $arguments+=@((Join-Path $PSScriptRoot 'setup.ps1'),'-Mode',$Action,'-InstallDirectory',$u.Path.Text,
                '-ReleaseDirectory',$ReleaseDirectory,'-SessionDirectory',$session)
        }
        $u.Phase=$Action
        $u.Session=$session
        $u.Last=''
        $u.Button.Enabled=$u.Browse.Enabled=$u.Desktop.Enabled=$u.Upstream.Enabled=$u.Recheck.Enabled=$false
        $u.Territory.Enabled=$u.Consent.Enabled=$u.Uninstall.Visible=$u.Repair.Visible=$false
        $u.Worker=Start-Process -FilePath $exe -ArgumentList (ConvertTo-VEArgumentString $arguments) -WindowStyle Hidden -PassThru
        $u.WorkerHandle=$u.Worker.Handle
        $u.Timer.Start()
        if ($Action -eq 'Install') {
            $u.Log.AppendText([Environment]::NewLine+'本次日志  '+$session+[Environment]::NewLine)
            Set-VELayout $u $true
        }
    } catch {
        if (!$u.Worker) { Show-VEIssue $u $_.Exception.Message }
        else { $u.Log.AppendText([Environment]::NewLine+$_.Exception.Message) }
    }
}

function Request-VEPause($Ui,[bool]$Cancel) {
    if ($Ui.Paused -and $Cancel) { $Ui.Form.Close(); return }
    if (!$Ui.Worker -or $Ui.PausePending -or !$Ui.Pause.Visible) { return }
    try {
        [IO.File]::WriteAllText((Join-Path $Ui.Session 'pause.requested'),'pause',$script:Utf8)
        $Ui.Pause.Enabled=$Ui.Cancel.Enabled=$false
        $Ui.PausePending=$true
        $Ui.CancelPending=$Cancel
        Set-VETransferFrame $Ui $Ui.Current
    } catch {
        $Ui.LiveNote.Text='无法保存暂停请求，请检查临时目录的可用空间后重试。'
        $Ui.Log.AppendText([Environment]::NewLine+$_.Exception.Message)
    }
}

function Confirm-VECompletion($Ui,$Completed) {
    # A 100% file, a successful child exit or a stale result cannot sign off a release.
    if ($Ui.Phase -ne 'Install' -or $Completed.Ready -isnot [bool] -or !$Completed.Ready -or
        !$Completed.Receipt -or !$Completed.SelfCheck -or !$Completed.Launcher -or
        $Completed.Launcher -ine (Join-Path $Ui.Path.Text 'VIDEOENGINE.exe') -or ![IO.File]::Exists($Completed.Launcher)) {
        throw '安装结果不完整，请重新检查。'
    }
    $receipt=Read-VEJson $Completed.Receipt
    if ($receipt.manifest -cne $Ui.Plan.ManifestHash -or !$receipt.selfcheck) { throw '安装回执与清单不一致。' }
    $proof=Read-VEJson $receipt.selfcheck
    if ($proof.state -cne 'passed' -or $proof.video_sha256 -cne (Get-VEFileHash $Completed.SelfCheck)) {
        throw '无法核实安装自检结果。'
    }
}

function Update-VEWorker {
    $u=$script:VeUi
    if (!$u.Worker) { return }
    try {
        $path=Join-Path $u.Session 'status.log'
        if ([IO.File]::Exists($path)) {
            $last=@(Get-Content -Encoding utf8 -LiteralPath $path -Tail 1 -ErrorAction SilentlyContinue)
            if ($last.Length -and $last[-1] -ne $u.Last) {
                $u.Last=$last[-1]
                $u.Log.AppendText([Environment]::NewLine+$u.Last)
                if ($u.Phase -eq 'Inspect' -and $u.Last -match '检查本地文件') { $u.State.Text='正在检查已有文件，可用资源将直接复用。' }
            }
        }
        if ($u.Phase -eq 'Install') {
            $new=Read-VETransfer $u.Session
            if (!$new) { $new=$u.Current }
            Set-VETransferFrame $u $new
        }
        if (!$u.Worker.HasExited) { return }
        $u.Timer.Stop()
        $u.Clock.Stop()
        $u.Motion.Stop()
        $code=$u.Worker.ExitCode
        $u.Worker.Dispose()
        $u.Worker=$null
        if ($u.Phase -eq 'Uninstall') { $u.RepairMode=$false; Start-VEWorker 'Inspect'; return }
        $resultPath=Join-Path $u.Session 'result.json'
        if ($u.Phase -eq 'Inspect' -and $code -in @(0,2) -and [IO.File]::Exists($resultPath)) {
            $u.Browse.Enabled=$u.Upstream.Enabled=$u.Recheck.Enabled=$true
            $plan=Read-VEJson $resultPath
            if (($code -eq 0) -ne [bool]$plan.Ready) { throw '预检结果与状态不一致，请重新检查。' }
            Set-VEPlanView $u $plan
        } elseif ($code -eq 0 -and [IO.File]::Exists($resultPath)) {
            $completed=Read-VEJson $resultPath
            Confirm-VECompletion $u $completed
            $u.Result=$completed
            Set-VETransferFrame $u @{scope='complete';state='complete';net=0;total=0;name='已生成并核验本机自检短片。'}
            $u.LiveNote.Text=if ($u.Result.UninstallAvailable) { '下次可从开始菜单启动。卸载时默认保留项目、模型和运行组件。' }
                else { '下次可从开始菜单启动。请保留安装包中的卸载工具。' }
            $u.Log.AppendText([Environment]::NewLine+"安装收据  $($u.Result.Receipt)" + [Environment]::NewLine + "自检片  $($u.Result.SelfCheck)")
            $u.Recheck.Text='记录本次验收'
            $u.Button.Text='启动软件'
            foreach ($c in @($u.Button,$u.Recheck)) { $c.Top=$u.Pause.Top; $c.Enabled=$c.Visible=$true }
        } else {
            $errorFile=Join-Path $u.Session 'error.txt'
            $message=if([IO.File]::Exists($errorFile)){[IO.File]::ReadAllText($errorFile,$script:Utf8)}else{"安装进程返回 $code"}
            if ($u.PausePending -and $message -match '^(安装已暂停|已按请求暂停)。') {
                if ($u.CancelPending) { $u.Form.Close(); return }
                $u.PausePending=$false
                $u.Paused=$true
                $u.Pause.Text='继续安装'
                $u.Pause.Enabled=$u.Cancel.Enabled=$true
                Set-VETransferFrame $u $u.Current
            } else {
                $trace=Join-Path $u.Session 'trace.txt'
                Show-VEIssue $u $message
                if ([IO.File]::Exists($trace)) { $u.Log.AppendText([Environment]::NewLine+[IO.File]::ReadAllText($trace,$script:Utf8)) }
            }
        }
    } catch {
        if (!$u.Worker -and !$u.Result) { Show-VEIssue $u $_.Exception.Message }
        else { $u.Log.AppendText([Environment]::NewLine+$_.Exception.Message) }
    }
}

function New-VERect([int]$Width,[int]$Height,[int]$Radius) {
    $p=[Drawing.Drawing2D.GraphicsPath]::new()
    $side=2*$Radius
    $x=$Width-2-$side
    $y=$Height-2-$side
    $p.AddArc(1,1,$side,$side,180,90)
    $p.AddArc($x,1,$side,$side,270,90)
    $p.AddArc($x,$y,$side,$side,0,90)
    $p.AddArc(1,$y,$side,$side,90,90)
    $p.CloseFigure()
    return $p
}

function Draw-VEButton($G,$Button) {
    $G.SmoothingMode='AntiAlias'
    $G.TextRenderingHint='ClearTypeGridFit'
    $G.Clear($Button.Parent.BackColor)
    $primary=$Button.Tag -eq 'primary'
    $over=$Button.Enabled -and $Button.ClientRectangle.Contains($Button.PointToClient([Windows.Forms.Cursor]::Position))
    $a=if ($primary -and $Button.Enabled) { '#C8E8FF' } elseif ($primary) { '#304A61' } elseif ($over) { '#354459' } else { '#272E38' }
    $b=if ($primary -and $Button.Enabled) { if ($over) { '#A9E3FF' } else { '#83C3FC' } } else { $a }
    $ink=if (!$Button.Enabled) { '#BAD0E3' } elseif ($primary) { '#0D2236' } else { '#E3EDF7' }
    $border=if ($Button.Focused -or $over) { '#D0E9FF' } elseif ($primary -and $Button.Enabled) { $a } else { '#424D5C' }
    $path=New-VERect $Button.Width $Button.Height 8
    $brush=[Drawing.Drawing2D.LinearGradientBrush]::new($Button.ClientRectangle,
        [Drawing.ColorTranslator]::FromHtml($a),[Drawing.ColorTranslator]::FromHtml($b),15.0)
    $pen=[Drawing.Pen]::new([Drawing.ColorTranslator]::FromHtml($border),1)
    try {
        $G.FillPath($brush,$path)
        $G.DrawPath($pen,$path)
        $width=$Button.Width
        if ($primary -and $Button.Enabled) {
            $width-=13
            $x=$Button.Width-30
            $pen.Color=[Drawing.ColorTranslator]::FromHtml($ink)
            $pen.Width=2
            if ($Button.Text -eq '暂停') {
                $G.DrawLine($pen,$x,14,$x,26)
                $G.DrawLine($pen,($x+5),14,($x+5),26)
            } else {
                $G.DrawLines($pen,[Drawing.Point[]]@([Drawing.Point]::new($x,15),
                    [Drawing.Point]::new(($x+5),20),[Drawing.Point]::new($x,25)))
            }
        }
        Write-VEGraphicText $G $Button.Text $Button.Font $ink 0 0 $width $Button.Height 'Center'
    } finally { $path.Dispose(); $brush.Dispose(); $pen.Dispose() }
}

function Draw-VEStats($G,$Box,$Fonts) {
    $G.SmoothingMode='AntiAlias'
    $G.TextRenderingHint='ClearTypeGridFit'
    $plan=$Box.Tag
    $panel=New-VERect 680 127 12
    $brush=[Drawing.Drawing2D.LinearGradientBrush]::new([Drawing.Rectangle]::new(0,0,680,127),
        [Drawing.Color]::FromArgb(40,54,69),[Drawing.Color]::FromArgb(33,39,48),18.0)
    $pen=[Drawing.Pen]::new([Drawing.Color]::FromArgb(66,79,95),1)
    try {
        $G.FillPath($brush,$panel)
        $G.DrawPath($pen,$panel)
        $G.DrawLine($pen,20,74,658,74)
        $keys=@('DownloadBytes','ReusedBytes','RequiredFreeBytes')
        $labels=@('预计下载','可复用文件','安装所需空间（含临时空间）')
        for ($i=0;$i -lt 3;$i++) {
            $key=$keys[$i]
            $x=18+($i*212)
            $value=if ($plan) { '{0:N2} GiB' -f ($plan.$key/1GB) } else { '—' }
            $ink=if ($i) { '#F2F5FC' } else { '#A6D9FF' }
            Write-VEGraphicText $G $labels[$i] $Fonts.Small '#C5CFDB' $x 8 220 24
            Write-VEGraphicText $G $value $Fonts.Rate $ink $x 30 204 34
        }
        $note=if (!$plan) { '设备与安装位置' }
            elseif ($plan.Hardware.Gpu.Name) { $plan.Hardware.Gpu.Name }
            else { '显卡信息请查看详情' }
        if ($plan.Hardware.Disk) { $note+=('     ·     磁盘可用  {0:N2} GiB' -f ($plan.Hardware.Disk.AvailableBytes/1GB)) }
        Write-VEGraphicText $G $note $Fonts.Small '#DCE8F4' 18 83 642 34
    } finally { $panel.Dispose(); $brush.Dispose(); $pen.Dispose() }
}

function Set-VELayout($Ui,[bool]$Running) {
    $form=$Ui.Form
    $form.SuspendLayout()
    try {
        foreach ($c in $Ui.SetupControls) { $c.Visible=!$Running }
        foreach ($c in @($Ui.Meter,$Ui.LiveNote,$Ui.Elapsed,$Ui.Folder,$Ui.Cancel,$Ui.Pause)) { $c.Visible=$Running }
        $Ui.Repair.Visible=$Ui.Uninstall.Visible=$false
        if ($Running) {
            $form.ClientSize=[Drawing.Size]::new(740,498)
            $Ui.Details.SetBounds(300,433,119,40)
            $Ui.Folder.Text='安装位置    '+$Ui.Path.Text
            $Ui.Samples=@()
            $Ui.Counters=@{}
            $Ui.Pause.Text='暂停'
            $Ui.Pause.Enabled=$Ui.Cancel.Enabled=$true
            $Ui.PausePending=$Ui.CancelPending=$false
            if ($Ui.Paused) { $Ui.Clock.Start() } else { $Ui.Received=0; $Ui.Clock.Restart() }
            $Ui.Paused=$false
            Set-VETransferFrame $Ui @{scope='prepare';state='check';name='安装条件与本地文件';net=0;total=0}
            $Ui.Motion.Start()
        } else {
            $Ui.Motion.Stop()
            $Ui.Clock.Stop()
            $Ui.Details.SetBounds(30,568,108,40)
            $form.ClientSize=[Drawing.Size]::new(740,632)
        }
        if ($form.Visible) {
            $area=[Windows.Forms.Screen]::FromControl($form).WorkingArea
            $form.Top=[math]::Max($area.Top,[math]::Min($form.Top,($area.Bottom-$form.Height)))
        }
    } finally { $form.ResumeLayout() }
}

function New-VESetupWindow {
    $f=New-Object Windows.Forms.Form
    $f.Text='videoenging  ·  安装'
    $f.AutoScaleMode='None'
    $f.Font=[Drawing.Font]::new('Microsoft YaHei UI',14,[Drawing.FontStyle]::Regular,[Drawing.GraphicsUnit]::Pixel)
    $f.ClientSize=[Drawing.Size]::new(740,632)
    $f.FormBorderStyle='FixedDialog'
    $f.MaximizeBox=$false
    $f.StartPosition='CenterScreen'
    $f.BackColor=[Drawing.ColorTranslator]::FromHtml('#1A1D23')
    $f.ForeColor=[Drawing.ColorTranslator]::FromHtml('#F2F5FC')
    $muted=[Drawing.ColorTranslator]::FromHtml('#B0BAC9')
    $accent=[Drawing.ColorTranslator]::FromHtml('#A6D9FF')
    $fonts=@{}
    foreach ($font in @(
        @('Brand','Segoe UI',23,'Bold'), @('Title','Microsoft YaHei UI',23,'Bold'),
        @('Body','Microsoft YaHei UI',14,'Regular'), @('Small','Microsoft YaHei UI',13,'Regular'),
        @('Rate','Microsoft YaHei UI',19,'Bold'), @('Ring','Segoe UI',15,'Bold'),
        @('Chip','Microsoft YaHei UI',15,'Bold'))) {
        $fonts[$font[0]]=[Drawing.Font]::new($font[1],$font[2],[Drawing.FontStyle]$font[3],[Drawing.GraphicsUnit]::Pixel)
    }
    $release=Get-VERelease
    $directShown=@($release.Manifest.packages | Where-Object format -CEQ 'direct-v1').Count -eq 1
    $brand=Add-VEControl $f PictureBox '' 30 14 680 44
    $brand.Tag='Windows x64     /     '+$release.Manifest.version
    if ($release.Manifest.delivery_revision) { $brand.Tag+='   ·   '+$release.Manifest.delivery_revision }
    $brand.AccessibleName='videoenging  '+$brand.Tag
    $brand.Add_Paint({param($sender,$eventArgs) Draw-VEBrand $eventArgs.Graphics $sender $script:VeUi.Fonts})
    $brand.TabStop=$false
    $title=Add-VEControl $f Label '准备安装' 28 69 156 36
    $title.Font=$fonts.Title
    $state=Add-VEControl $f Label '正在启动安装检查…' 181 62 529 45
    $state.TextAlign='MiddleRight'
    $state.ForeColor=$accent
    $state.AutoEllipsis=$true
    $state.UseMnemonic=$false
    [void](Add-VEControl $f Label '安装位置' 30 121 76 27)
    $location=Add-VEControl $f TextBox $InstallDirectory 113 117 474 32
    $location.BorderStyle='FixedSingle'
    $location.ReadOnly=$true
    $location.TabStop=$false
    $location.Font=$fonts.Chip
    $location.AccessibleName='安装位置'
    $choose=Add-VEControl $f Button '更改位置' 600 113 110 33
    $source=Add-VEControl $f CheckBox '仅从上游下载缺项，跳过模型镜像、外部介质和旧版缓存' 30 156 490 24
    $desktop=Add-VEControl $f CheckBox '创建桌面快捷方式' 557 156 153 24
    $hint=Add-VEControl $f Label '默认复用本地文件。模型下载可访问 Hugging Face、hf-mirror.com 和 modelscope.cn。' 30 186 682 24
    $hint.Font=$fonts.Small
    $hint.ForeColor=$muted
    $stats=Add-VEControl $f PictureBox '' 30 221 680 127
    $stats.AccessibleName='安装空间与本地资源'
    $stats.Add_Paint({param($sender,$e) Draw-VEStats $e.Graphics $sender $script:VeUi.Fonts})
    $stats.TabStop=$false
    $viewer=New-Object Windows.Forms.Form
    $viewer.Text='videoenging  ·  安装详情'
    $viewer.StartPosition='CenterParent'
    $viewer.ClientSize=[Drawing.Size]::new(690,380)
    $viewer.BackColor=$f.BackColor
    $log=Add-VEControl $viewer TextBox '' 14 14 662 352
    $log.Anchor='Top,Bottom,Left,Right'
    $log.Multiline=$true
    $log.ReadOnly=$true
    $log.ScrollBars='Vertical'
    $log.WordWrap=$true
    $log.Font=$fonts.Small
    $log.BorderStyle='None'
    $log.BackColor=$f.BackColor
    $log.ForeColor=$f.ForeColor
    $log.AccessibleName='安装检查与日志'
    $viewer.Add_FormClosing({
        param($sender,$e)
        if ($e.CloseReason -eq 'UserClosing') { $e.Cancel=$true; $sender.Hide() }
    })
    $region=Add-VEControl $f Label 'MiniMax H3 和 MiniMax-H3-Image 社区许可禁止在欧盟、英国、韩国和美国使用、复制、修改、分发或展示模型及其输出。公开发布须显著标明 AI 生成。商用与托管另有要求。' 30 372 680 47
    $region.ForeColor=$muted
    $region.Font=$fonts.Small
    [void](Add-VEControl $f Label '安装、使用与展示地区' 30 429 215 26)
    $territory=Add-VEControl $f ComboBox '' 253 424 457 34
    $territory.DropDownStyle='DropDownList'
    $territory.FlatStyle='Flat'
    $territory.DrawMode='OwnerDrawFixed'
    $territory.ItemHeight=23
    $territory.Add_DrawItem({
        param($sender,$e)
        $selected=($e.State -band [Windows.Forms.DrawItemState]::Selected) -ne 0
        $ink=if ($selected) { '#102030' } else { '#E2EBF6' }
        $bg=if ($selected) { '#A6D9FF' } else { '#11151B' }
        $value=if ($e.Index -ge 0) { $sender.Items[$e.Index] } else { '请选择所在地区' }
        $brush=[Drawing.SolidBrush]::new([Drawing.ColorTranslator]::FromHtml($bg))
        try { $e.Graphics.FillRectangle($brush,$e.Bounds) } finally { $brush.Dispose() }
        Write-VEGraphicText $e.Graphics $value $sender.Font $ink ($e.Bounds.X+5) $e.Bounds.Y ($e.Bounds.Width-8) $e.Bounds.Height
    })
    $territory.AccessibleName='请选择安装、使用与展示地区'
    [void]$territory.Items.AddRange(@('尚不确定，暂不能安装','包括欧盟、英国、韩国或美国，不能安装','我确认全部位于许可地区'))
    $territory.SelectedIndex=-1
    $territory.Enabled=$false
    $link1=Add-VEControl $f LinkLabel '阅读 H3 协议' 30 469 124 25
    $link2=Add-VEControl $f LinkLabel '阅读 H3-Image 协议' 161 469 196 25
    $consent=Add-VEControl $f CheckBox '我已阅读并接受两份模型协议（含第 V 节和附件 A），确认有权取得并使用各组件，对素材和输出负责。' 30 496 680 54
    if ($directShown) {
        $link3=Add-VEControl $f LinkLabel '第三方许可与联网获取说明' 365 469 318 25
        $link3.Add_LinkClicked({Start-Process -FilePath 'notepad.exe' -ArgumentList ('"' + (Join-Path $ReleaseDirectory 'installer/licenses/DIRECT.txt') + '"') -WindowStyle Normal})
        $consent.Text='我已阅读并接受两份模型协议（含第 V 节和附件 A）及第三方说明，确认有权取得和使用 W006、W007 及其余组件，同意联网下载缺项，对素材和输出负责。'
    }
    # Keep terms readable on the dark background even before consent is enabled.
    $consent.AccessibleName=$consent.Text
    $consent.Region=[Drawing.Region]::new([Drawing.Rectangle]::new(0,0,17,54))
    $terms=Add-VEControl $f Label $consent.Text 49 496 661 54
    $terms.TextAlign='MiddleLeft'
    $terms.ForeColor=$muted
    $terms.Add_Click({
        $box=$script:VeUi.Consent
        if ($box.Enabled) { $box.Checked=!$box.Checked }
    })
    $consent.Enabled=$false
    $uninstall=Add-VEControl $f Button '卸载软件' 149 568 107 40
    $repair=Add-VEControl $f Button '检查与修复' 300 568 119 40
    $recheck=Add-VEControl $f Button '重新检查' 432 568 119 40
    $start=Add-VEControl $f Button '立即安装' 564 568 146 40
    $start.Enabled=$false
    $f.AcceptButton=$start
    $setupControls=@($f.Controls | Where-Object { $_ -ne $brand })
    $meter=Add-VEControl $f PictureBox '' 30 77 680 274
    $meter.AccessibleRole='ProgressBar'
    $meter.Add_Paint({param($sender,$eventArgs) Draw-VEMeter $eventArgs.Graphics $sender $script:VeUi.Fonts})
    $live=Add-VEControl $f Label '' 31 360 680 25
    $folder=Add-VEControl $f Label '' 31 390 678 24
    $elapsed=Add-VEControl $f Label '' 31 444 170 24
    foreach ($item in @($live,$elapsed,$folder)) {
        $item.AutoEllipsis=$true
        $item.Font=$fonts.Small
        $item.ForeColor=$muted
        $item.UseMnemonic=$false
    }
    $details=Add-VEControl $f Button '查看详情' 30 568 108 40
    $cancel=Add-VEControl $f Button '取消安装' 432 433 119 40
    $pause=Add-VEControl $f Button '暂停' 564 433 146 40
    foreach ($item in $f.Controls) {
        if ($item -is [Windows.Forms.Button]) {
            $item.FlatStyle='Flat'
            $item.FlatAppearance.BorderSize=0
            $item.Cursor='Hand'
            $item.Add_Paint({param($sender,$e) Draw-VEButton $e.Graphics $sender})
        } elseif ($item -is [Windows.Forms.LinkLabel]) {
            $item.LinkColor=$accent
            $item.ActiveLinkColor=$f.ForeColor
            $item.LinkBehavior='HoverUnderline'
        } elseif ($item -is [Windows.Forms.TextBox] -or $item -is [Windows.Forms.ComboBox]) {
            $item.BackColor=[Drawing.ColorTranslator]::FromHtml('#11151B')
            $item.ForeColor=$f.ForeColor
        }
    }
    foreach ($primary in @($start,$pause)) {
        $primary.Tag='primary'
        $primary.Font=$fonts.Chip
    }
    $timer=New-Object Windows.Forms.Timer
    $timer.Interval=500
    $motion=New-Object Windows.Forms.Timer
    $motion.Interval=90
    $script:VeUi=@{Path=$location;Browse=$choose;Upstream=$source;Territory=$territory;Consent=$consent;DirectShown=$directShown;State=$state;Log=$log;Recheck=$recheck;
        Button=$start;Pause=$pause;Timer=$timer;Worker=$null;Plan=$null;Result=$null;Session='';Phase='';Last='';
        Stats=$stats;Viewer=$viewer;Details=$details;Desktop=$desktop;Cancel=$cancel;Repair=$repair;Uninstall=$uninstall;Title=$title;
        Form=$f;Fonts=$fonts;Clock=[Diagnostics.Stopwatch]::new();Folder=$folder;Meter=$meter;Elapsed=$elapsed;LiveNote=$live;SetupControls=$setupControls;Motion=$motion}
    $motion.Add_Tick({
        $u=$script:VeUi
        if ($u.Meter.Tag.Percent -lt 0) { $u.Meter.Invalidate() }
    })
    Set-VELayout $script:VeUi $false
    $timer.Add_Tick({Update-VEWorker})
    $link1.Add_LinkClicked({Start-Process -FilePath 'notepad.exe' -ArgumentList ('"' + (Join-Path $ReleaseDirectory 'installer/licenses/MiniMax-H3.txt') + '"') -WindowStyle Normal})
    $link2.Add_LinkClicked({Start-Process -FilePath 'notepad.exe' -ArgumentList ('"' + (Join-Path $ReleaseDirectory 'installer/licenses/MiniMax-H3-Image.txt') + '"') -WindowStyle Normal})
    $territory.Add_SelectedIndexChanged({
        $u=$script:VeUi
        $u.Consent.Checked=$false
        $u.Consent.Enabled=Test-VECanConsent $u
    })
    $consent.Add_CheckedChanged({$u=$script:VeUi; $u.Button.Enabled=((Test-VECanConsent $u) -and $u.Consent.Checked)})
    $details.Add_Click({
        $u=$script:VeUi
        if ($u.Viewer.Visible) { $u.Viewer.Activate() } else { $u.Viewer.Show($u.Form) }
    })
    $uninstall.Add_Click({Start-VEWorker 'Uninstall'})
    $repair.Add_Click({$script:VeUi.RepairMode=$true; Start-VEWorker 'Inspect'})
    $recheck.Add_Click({
        $u=$script:VeUi
        if ($u.Result) { Show-VEObservation $u.Result }
        else { $u.RepairMode=$false; Start-VEWorker 'Inspect' }
    })
    $choose.Add_Click({
        $browser=New-Object Windows.Forms.FolderBrowserDialog
        $browser.Description='选择视频引擎的安装目录。项目与新版本程序分开保存。'
        $browser.SelectedPath=$script:VeUi.Path.Text
        if ($browser.ShowDialog() -eq 'OK') {
            $script:VeUi.Path.Text=$browser.SelectedPath
            $script:VeUi.RepairMode=$false
            Start-VEWorker 'Inspect'
        }
        $browser.Dispose()
    })
    $source.Add_CheckedChanged({if (!$script:VeUi.Worker){ Start-VEWorker 'Inspect' }})
    $start.Add_Click({
        $u=$script:VeUi
        if ($u.Result -or $u.Launch) {
            $path=if ($u.Result) { $u.Result.Launcher } else { $u.Plan.ExistingLauncher }
            try { Start-Process -FilePath $path -WindowStyle Hidden }
            catch {
                $u.Log.AppendText([Environment]::NewLine+$_.Exception.Message)
                $u.State.Text=$u.LiveNote.Text='暂时无法启动。请查看详情并检查安装位置。'
            }
        } else { Start-VEWorker 'Install' }
    })
    $pause.Add_Click({
        $u=$script:VeUi
        if ($u.Paused) { Start-VEWorker 'Install' } else { Request-VEPause $u $false }
    })
    $cancel.Add_Click({Request-VEPause $script:VeUi $true})
    return $f
}

function Show-VESetup {
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing
    [Windows.Forms.Application]::EnableVisualStyles()
    $f=New-VESetupWindow
    $f.Add_Shown({Start-VEWorker 'Inspect'})
    $f.Add_FormClosing({
        param($sender,$eventArgs)
        $u=$script:VeUi
        if ($u.Worker -and $u.Phase -eq 'Install') {
            $eventArgs.Cancel=$true
            if ($u.Pause.Visible) { Request-VEPause $u $true }
            else { $u.LiveNote.Text='正在完成安装，请保持窗口打开。' }
        }
    })
    try { [void]$f.ShowDialog() }
    finally {
        $script:VeUi.Timer.Dispose()
        $script:VeUi.Motion.Dispose()
        $script:VeUi.Viewer.Dispose()
        $f.Dispose()
        foreach ($font in $script:VeUi.Fonts.Values) { $font.Dispose() }
    }
}

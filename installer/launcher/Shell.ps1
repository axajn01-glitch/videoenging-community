# The published setup form owns all consent, preflight and install actions.
# This host only adds launcher controls. Never infer consent from a prior version.
function New-VELauncherArt {
    $image=[Drawing.Bitmap]::new(260,188)
    $g=[Drawing.Graphics]::FromImage($image)
    $g.SmoothingMode='AntiAlias'
    function Facet($color,[int[]]$xy) {
        $points=for($i=0;$i -lt $xy.Length;$i+=2){ [Drawing.Point]::new($xy[$i],$xy[$i+1]) }
        $brush=[Drawing.SolidBrush]::new([Drawing.ColorTranslator]::FromHtml($color))
        try { $g.FillPolygon($brush,[Drawing.Point[]]$points) } finally { $brush.Dispose() }
    }
    $sky=[Drawing.Drawing2D.LinearGradientBrush]::new([Drawing.Rectangle]::new(0,0,260,146),
        [Drawing.ColorTranslator]::FromHtml('#0C1627'),[Drawing.ColorTranslator]::FromHtml('#8EC7EE'),90.0)
    $star=[Drawing.SolidBrush]::new([Drawing.Color]::FromArgb(157,205,231,255))
    $edge=[Drawing.Pen]::new([Drawing.Color]::FromArgb(104,213,237,255),1)
    try {
        $g.FillRectangle($sky,0,0,260,145)
        $rand=[Random]::new(314)
        for ($i=0; $i -lt 65; $i++) {
            $size=[single](0.45+$rand.NextDouble())
            $g.FillEllipse($star,$rand.Next(260),$rand.Next(99),$size,$size)
        }
        # A small original alpine title plate drawn once at launch. No remote art.
        Facet '#6B99BE' @(0,90,47,79,79,110,92,104,119,119,166,99,181,107,225,75,260,82,260,192,0,192)
        Facet '#3D6485' @(0,82,28,64,45,82,54,84,65,98,71,98,96,123,128,138,167,113,177,114,211,85,219,87,246,52,260,70,260,188,0,188)
        Facet '#9FD0F2' @(28,64,45,82,54,84,65,98,71,98,96,123,47,97,37,83,33,84)
        Facet '#BCDFFB' @(246,52,232,88,225,90,204,111,188,118,211,85,219,87)
        Facet '#557C9C' @(211,85,188,118,185,116,168,121,177,114)
        Facet '#29445F' @(0,103,21,76,34,112,43,101,58,113,108,140,142,148,195,119,225,109,260,60,260,188,0,188)
        Facet '#406683' @(21,76,51,110,85,129,31,111)
        Facet '#20344D' @(260,60,247,114,196,144,160,149,226,107)
        Facet '#15273D' @(0,85,56,126,79,132,125,159,176,141,216,132,260,106,260,188,0,188)
        Facet '#111821' @(0,113,62,148,78,150,115,168,152,159,202,148,260,127,260,188,0,188)
        # The same three facets as the application's V mark.
        Facet '#E1F3FF' @(85,45,106,45,126,86,115,107)
        Facet '#9FD7FF' @(119,45,139,45,144,55,133,76)
        Facet '#A6D9FF' @(154,45,175,45,144,107,123,107)
        Facet '#72B7F0' @(123,107,159,78,144,107)
        $g.DrawEllipse($edge,69,14,122,122)
        $g.DrawLine($edge,61,75,77,75)
        $g.DrawLine($edge,183,75,199,75)
    } finally { $sky.Dispose(); $star.Dispose(); $edge.Dispose(); $g.Dispose() }
    return $image
}

function New-VESideButton($Side,$Caption,$Y) {
    $c=Add-VEControl $Side Button $Caption 22 $Y 216 39
    $c.FlatStyle='Flat'
    $c.FlatAppearance.BorderSize=0
    $c.Cursor='Hand'
    $c.Add_Paint({param($sender,$e) Draw-VEButton $e.Graphics $sender})
    return $c
}

function Add-VESideText($Side,$Caption,$Y,$Height,$Font,$Color) {
    $label=Add-VEControl $Side Label $Caption 24 $Y 212 $Height
    $label.Font=$Font
    $label.UseMnemonic=$false
    $label.TextAlign='MiddleLeft'
    $label.AutoEllipsis=$true
    $label.ForeColor=[Drawing.ColorTranslator]::FromHtml($Color)
    return $label
}

function Set-VESideSource([string]$Path) {
    $u=$script:VeUi
    if ($u.Worker -or $u.Paused -or $u.Result -or ($Path -and $u.Upstream.Checked)) { return }
    try {
        Set-VELauncherImportPath $Path
        Start-VEWorker 'Inspect'
    } catch {
        $u.Launcher.SourceInfo.Text='未能应用来源，请查看详情。'
        $u.Log.AppendText([Environment]::NewLine+$_.Exception.Message)
    }
}

function Select-VESideSource {
    $u=$script:VeUi
    $picker=New-Object Windows.Forms.FolderBrowserDialog
    try {
        $picker.ShowNewFolderButton=$false
        $picker.Description='选择你有权复用的旧安装目录或缓存目录。可使用移动硬盘，或已连接的共享文件夹。仅读取资源，不迁移个人项目。'
        if ($script:ImportPath) { $picker.SelectedPath=$script:ImportPath }
        if ($picker.ShowDialog($u.Form) -eq 'OK') { Set-VESideSource $picker.SelectedPath }
    } finally { $picker.Dispose() }
}

function Invoke-VESideUpdate {
    $u=$script:VeUi
    $side=$u.Launcher
    $feed=$script:Feed
    try {
        if ($u.Paused -or ($u.Worker -and $u.Phase -ne 'Inspect')) { return }
        $state=$feed.State
        if ($state -in @('checking','downloading') -or ($state -eq 'ready' -and $script:AutoRefresh -and $u.Worker)) {
            # Cancel before signalling the feed. A cancelled download goes back
            # to available and must never re-enter the automatic path.
            $script:AutoRefresh=$false
            $side.Stopped=$true
            if ($state -ne 'ready') { [void]$feed.Cancel() }
        } elseif ($state -eq 'ready') {
            if ($u.Worker -or $script:RestartLauncher) { return }
            Save-VELauncherSelection $u.Path.Text
            $script:RestartLauncher=$true
            $u.Form.Close()
        } else {
            $side.Stopped=$false
            $script:AutoRefresh=$side.FirstSession -and !$u.Result
            if ($state -eq 'available' -or ($state -eq 'failed' -and $feed.NextVersion)) {
                [void]$feed.Download()
            } else { [void]$feed.Check() }
        }
    } catch {
        $script:AutoRefresh=$false
        $side.Stopped=$true
        $u.Log.AppendText([Environment]::NewLine+$_.Exception.Message)
        $side.FeedInfo.Text='暂时无法更新。请查看详情。'
    }
}

function Sync-VELauncherPackage($Ui) {
    $side=$Ui.Launcher
    $feed=$script:Feed
    $state=$feed.State
    if (!$Ui.Form.Visible -or $script:RestartLauncher -or $Ui.Result -or $Ui.Paused -or
        ($Ui.Worker -and $Ui.Phase -ne 'Inspect')) { return }

    if ($script:AutoRefresh -and $state -in @('checking','available','downloading','ready')) {
        if (!$Ui.Launch) {
            $Ui.Consent.Checked=$false
            $Ui.Consent.Enabled=$Ui.Button.Enabled=$Ui.Territory.Enabled=$false
            $side.Gated=$true
            $Ui.Button.Text='稍候'
            $Ui.State.Text=switch ($state) {
                'checking' { '正在检查新版，确认版本后即可安装。' }
                'ready' { '新版校验通过，等待本地检查结束后自动切换。' }
                default { '正在获取新版安装包，校验通过后将自动切换。' }
            }
        }
        if ($state -eq 'available') {
            # Start exactly one background download. Only the launcher package
            # is fetched here. The setup worker still needs explicit consent.
            Invoke-VESideUpdate
        } elseif ($state -eq 'ready') {
            if (!$Ui.Worker) { Invoke-VESideUpdate; return }
            # A large old cache may take minutes to inspect. Request a stop at
            # the next safe boundary, never kill a worker or change its result.
            if ($side.PauseProbe -ne $Ui.Session) {
                $side.PauseProbe=$Ui.Session
                try { [IO.File]::WriteAllText((Join-Path $Ui.Session 'pause.requested'),'pause',$script:Utf8) }
                catch { $Ui.Log.AppendText([Environment]::NewLine+$_.Exception.Message) }
            }
        }
        return
    }

    if ($Ui.Worker) { return }
    if ($side.Stopped -and $side.PauseProbe -and $side.PauseProbe -eq $Ui.Session) {
        $side.PauseProbe=''
        Start-VEWorker 'Inspect'
        return
    }
    if ($side.Gated) {
        $side.Gated=$false
        if ($Ui.Plan) { Set-VEPlanView $Ui $Ui.Plan }
    }
    if ($Ui.Plan.Ready -and !$Ui.Launch -and ($side.Stopped -or $state -in @('offline','failed'))) {
        $Ui.Button.Text=switch ($Ui.Plan.InstallAction) {
            'Repair' { '用本地包修复' }
            'Resume' { '继续本地安装' }
            default { '安装本地版' }
        }
        $Ui.State.Text=if ($state -eq 'failed' -and $feed.NextVersion) {
            '新版获取失败，可重试。继续将使用本地安装包 '+$feed.Revision+'。'
        } elseif ($side.Stopped) {
            '更新已停止，继续将使用本地安装包 '+$feed.Revision+'。'
        } else {
            '未能确认最新版本。可重试，或使用本地安装包 '+$feed.Revision+'。'
        }
    }
}

function Open-VESideInstalled {
    $u=$script:VeUi
    if (!$script:Installed -or $u.Paused -or ($u.Worker -and $u.Phase -ne 'Inspect')) { return }
    try {
        $target=Get-VELauncherInstalled
        if (!$target -or !$target.Launcher -or $target.Launcher -ine $script:Installed.Launcher -or
            $target.Version -cne $script:Installed.Version -or $target.Revision -cne $script:Installed.Revision) {
            $script:Installed=$target
            throw '已安装的版本已改变，请重新检查。'
        }
        Start-Process -FilePath $target.Launcher -WindowStyle Hidden
    } catch {
        $u.State.Text='启动未完成，请重新检查或修复。'
        $u.Log.AppendText([Environment]::NewLine+$_.Exception.Message)
    }
}

function Update-VELauncherShell {
    $u=$script:VeUi
    $side=$u.Launcher
    $feed=$script:Feed
    $busy=$u.Paused -or ($u.Worker -and $u.Phase -ne 'Inspect')
    if ($u.Worker -and $u.Phase -in @('Uninstall','Install')) { $side.Refresh=$true }
    if ($side.Refresh -and !$busy) {
        $side.Refresh=$false
        try { $script:Installed=Get-VELauncherInstalled }
        catch {
            $script:Installed=$null
            $u.Log.AppendText([Environment]::NewLine+$_.Exception.Message)
        }
    }
    Sync-VELauncherPackage $u
    if ($script:RestartLauncher) { return }
    $installed=$script:Installed
    $showQuick=[bool]($installed.Launcher -and !$u.Launch -and !$u.Result)
    $side.Quick.Visible=$showQuick
    $side.Quick.Enabled=!$busy
    $side.Local.Text=if ($installed) { "$($installed.Version)  ·  $($installed.Revision)".Trim(' ','·') }
        elseif ($u.Plan.InstallAction -eq 'Resume' -or $u.Paused) { '安装未完成' }
        elseif ($u.Phase -eq 'Install' -and $u.Worker) { '正在安装' }
        elseif ($u.Plan.InstallAction -eq 'Repair') { '需要修复' }
        elseif ($u.Plan.InstallAction -eq 'Update') { '已安装旧版本' }
        elseif ($u.Launch -or $u.Result) { '已安装' }
        else { '尚未安装' }
    $side.Device.Visible=!$showQuick
    if (!$u.Worker -and $u.Plan -and !$u.Launch -and !$u.Plan.Ready -and
        (@($u.Plan.Issues) -match '当前可用独立显存不足 3 GiB')) {
        $u.State.Text='显存正忙，请先关闭占用显卡的应用，再重新检查。'
    }
    $side.Device.Text=if ($u.Plan.Hardware.Gpu.Name) { $u.Plan.Hardware.Gpu.Name }
        elseif ($u.Worker -and $u.Phase -eq 'Inspect') { '正在检查设备…' }
        else { 'Windows x64' }

    $state=$feed.State
    $side.Updates.Enabled=!$busy -and !($u.Worker -and $state -eq 'ready' -and !$script:AutoRefresh)
    $side.Updates.Text=switch ($state) {
        'checking' { '停止检查' }
        'downloading' { '暂停获取' }
        'available' { '获取新版' }
        'ready' { if ($u.Worker -and $script:AutoRefresh) { '取消自动切换' } else { '使用新版' } }
        'failed' { if ($feed.NextVersion) { '重试获取新版' } else { '重新检查更新' } }
        'offline' { '重新检查更新' }
        default { '检查更新' }
    }
    $side.FeedInfo.Text=switch ($state) {
        'checking' { '正在检查预览版更新…' }
        'downloading' {
            if ($feed.Total -gt 0) { '已接收 '+(Format-VEAmount $feed.Done)+' / '+(Format-VEAmount $feed.Total) }
            else { '正在获取新版安装包…' }
        }
        'available' { "发现新版本"+[Environment]::NewLine+$feed.NextVersion }
        'ready' { "已核验，可切换"+[Environment]::NewLine+$feed.NextVersion }
        'current' { '已是最新预览版' }
        default { if ($feed.Message) { [string]$feed.Message } else { '暂时无法更新，可重新检查。' } }
    }
    $side.FeedInfo.ForeColor=if ($state -in @('available','ready')) { $side.Accent } else { $side.Muted }
    if ($state -ne $side.FeedState) {
        $side.FeedState=$state
        $side.Updates.Tag=if ($state -in @('available','ready')) { 'primary' } else { '' }
        $side.Updates.Invalidate()
        if ($feed.Message) { $side.Tips.SetToolTip($side.FeedInfo,[string]$feed.Message) }
    }
    $selected=[bool]$script:ImportPath
    $active=$selected -and !$u.Upstream.Checked
    $side.Forget.Visible=$selected
    $side.Forget.Enabled=!$u.Worker -and !$busy -and !$u.Result
    $side.Choose.Enabled=$side.Forget.Enabled -and !$u.Upstream.Checked
    $side.Choose.Text=if ($selected) { '更改来源文件夹' } else { '选择来源文件夹' }
    $side.SourceInfo.Text=if ($u.Upstream.Checked) { '已选择仅从上游下载，本次不使用其他来源。' }
        elseif ($active -and $u.Plan.ImportSummary.Summary) { $u.Plan.ImportSummary.Summary }
        elseif ($active) { $script:ImportPath }
        else { '从移动硬盘或已连接的共享目录复用你有权使用的模型和组件。' }
    if ($side.LastSource -ne $script:ImportPath) {
        $side.LastSource=$script:ImportPath
        $side.Tips.SetToolTip($side.SourceInfo,[string]$script:ImportPath)
    }
}

function Add-VELauncherShell($Ui,[Drawing.Size]$Available) {
    $f=$Ui.Form
    $f.SuspendLayout()
    try {
        $f.Text='videoenging  ·  启动器'
        # The original form requests 740x632 and 740x498 on stage changes.
        # Keep its controls together and constrain only the outer window.
        $controls=@($f.Controls)
        $view=Add-VEControl $f Panel '' 0 0 1000 632
        $view.Dock='Fill'
        $view.AutoScroll=$true
        $view.AutoScrollMinSize=[Drawing.Size]::new(1000,632)
        $content=Add-VEControl $view Panel '' 260 0 740 632
        $content.SuspendLayout()
        try {
            foreach ($c in $controls) { $content.Controls.Add($c) }
        } finally { $content.ResumeLayout() }
        $f.AcceptButton=$Ui.Button
        $f.ClientSize=[Drawing.Size]::new(1000,632)
        $w=[Math]::Min($Available.Width,$f.Width)
        $h=[Math]::Min($Available.Height,$f.Height)
        if ($h -lt $f.Height) { $w=[Math]::Min($Available.Width,$f.Width+[Windows.Forms.SystemInformation]::VerticalScrollBarWidth) }
        if ($w -lt $f.Width) { $h=[Math]::Min($Available.Height,$f.Height+[Windows.Forms.SystemInformation]::HorizontalScrollBarHeight) }
        $f.Size=[Drawing.Size]::new($w,$h)
        $desired=$f.ClientSize
        # Reapplying ClientSize keeps WinForms' own client metrics in sync.
        # MinimumSize alone constrains the frame but can leave controls clipped.
        $f.Add_ClientSizeChanged({
            param($sender,$eventArgs)
            $target=$script:VeUi.Launcher.Client
            if ($target -and $sender.ClientSize -ne $target) { $sender.ClientSize=$target }
        })
        $sidebar=Add-VEControl $view Panel '' 0 0 260 632
        $sidebar.BackColor=[Drawing.ColorTranslator]::FromHtml('#111821')
        $art=Add-VEControl $sidebar PictureBox '' 0 0 260 188
        $art.TabStop=$false
        $art.Image=New-VELauncherArt
        $art.AccessibleName='videoenging'
        $fonts=$Ui.Fonts
        foreach ($y in 292,430,597) {
            $rule=Add-VEControl $sidebar Panel '' 24 $y 212 1
            $rule.BackColor=[Drawing.ColorTranslator]::FromHtml('#303F4E')
        }
        [void](Add-VESideText $sidebar '本机工作台' 188 27 $fonts.Chip '#F2F5FC')
        $local=Add-VESideText $sidebar '' 217 24 $fonts.Body '#A6D9FF'
        $device=Add-VESideText $sidebar '' 241 44 $fonts.Small '#AFBFD1'
        $quick=New-VESideButton $sidebar '启动已安装的版本' 245
        $quick.Add_Click({ Open-VESideInstalled })
        [void](Add-VESideText $sidebar '安装包更新' 303 27 $fonts.Chip '#F2F5FC')
        $info=Add-VESideText $sidebar '' 328 44 $fonts.Small '#AFBFD1'
        $updates=New-VESideButton $sidebar '检查更新' 378
        $updates.Add_Click({ Invoke-VESideUpdate })
        $sourceTitle=Add-VESideText $sidebar '迁移资源' 442 27 $fonts.Chip '#F2F5FC'
        $sourceTitle.Width=122
        $forget=Add-VEControl $sidebar LinkLabel '取消选择' 158 442 78 27
        $forget.TextAlign='MiddleRight'
        $forget.LinkColor=[Drawing.ColorTranslator]::FromHtml('#A6D9FF')
        $forget.ActiveLinkColor=$f.ForeColor
        $forget.LinkBehavior='HoverUnderline'
        $forget.Add_LinkClicked({Set-VESideSource ''})
        $source=Add-VESideText $sidebar '' 470 63 $fonts.Small '#AFBFD1'
        $choose=New-VESideButton $sidebar '选择来源文件夹' 541
        $choose.Add_Click({Select-VESideSource})
        [void](Add-VESideText $sidebar ('启动器  '+$script:LauncherVersion) 598 33 $fonts.Small '#90A5BB')
        $timer=New-Object Windows.Forms.Timer
        $timer.Interval=250
        $timer.Add_Tick({Update-VELauncherShell})
        $Ui.Launcher=@{
            FirstSession=[bool]$script:AutoRefresh;Client=$desired;Pane=$content;Viewport=$view;Panel=$sidebar;Art=$art;Timer=$timer
            Quick=$quick;Local=$local;Device=$device;Updates=$updates;FeedInfo=$info
            SourceInfo=$source;Choose=$choose;Forget=$forget;Tips=(New-Object Windows.Forms.ToolTip)
            Accent=[Drawing.ColorTranslator]::FromHtml('#A6D9FF')
            Muted=[Drawing.ColorTranslator]::FromHtml('#AFBFD1')
        }
        $Ui.Meter.Add_VisibleChanged({
            $u=$script:VeUi
            $hosted=$u.Launcher
            $hosted.Viewport.AutoScrollPosition=[Drawing.Point]::Empty
            if ($u.Meter.Visible) { $hosted.Pane.SetBounds(260,67,740,498) }
            else { $hosted.Pane.SetBounds(260,0,740,632) }
        })
        Update-VELauncherShell
    } finally { $f.ResumeLayout() }
}

function Show-VELauncherShell {
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing
    [Windows.Forms.Application]::EnableVisualStyles()
    $f=New-VESetupWindow
    $u=$script:VeUi
    try {
        $screen=[Windows.Forms.Screen]::FromPoint([Windows.Forms.Cursor]::Position)
        Add-VELauncherShell $u $screen.WorkingArea.Size
        $f.Add_Shown({
            $script:VeUi.Launcher.Timer.Start()
            if ($script:RestoreUpstream) { $script:VeUi.Upstream.Checked=$true }
            else { Start-VEWorker 'Inspect' }
        })
        $f.Add_FormClosing({
            param($sender,$eventArgs)
            $u=$script:VeUi
            if ($u.Worker -and $u.Phase -eq 'Install') {
                $eventArgs.Cancel=$true
                if ($u.Pause.Visible) { Request-VEPause $u $true }
                else { $u.LiveNote.Text='正在完成安装，请保持窗口打开。' }
            }
        })
        [void]$f.ShowDialog()
    } finally {
        if ($u.Launcher) {
            $u.Launcher.Timer.Dispose()
            $u.Launcher.Tips.Dispose()
            $u.Launcher.Art.Image.Dispose()
        }
        $u.Timer.Dispose()
        $u.Motion.Dispose()
        $u.Viewer.Dispose()
        $f.Dispose()
        foreach ($font in $u.Fonts.Values) { $font.Dispose() }
    }
}

# 构建 videoenging 1.6.6-rc.23 · Windows x64

<a id="launcher"></a>
## 单文件启动器 1.0.0

启动器、安装介质、已激活工作台分别核对。本发布从公开 direct.11 提交 ca9cf90c995d1e3790f778dafead07c9ef9fbc1f 建立独立提交。构建环境使用 Windows x64、.NET Framework 4.8 自带的 64 位 csc、Git 和 Python 3.11+。取得该预发布版原始五件放入独立目录，保留文件名，核对 SHA256-DIRECT.txt 的 SHA-256 为 e5455f7dafd32b373be68c4920edb00f1c34da1036237f178be04094ee1a685d。

```powershell
$commit = git rev-parse HEAD
python -IBX utf8 installer/launcher/build.py --assets $originalFive --commit $commit --output $newFolder > $buildReceipt
```

- 构建器检查干净工作树、父提交、允许变动的文件与内置介质指纹。单 EXE 内含原始预览 ZIP、窗口、工作进程及导入逻辑。仅为该完整清单绑定原分段计数函数的 64 位修订，比较整个原文件以确保无额外替换。原始 ZIP 未变。另产出源码、许可、说明及外层校验表。编译器会生成新的 PE 标识，每次独立核对实际 EXE 哈希。
- 启动器以当前用户权限运行，工作目录为 %LOCALAPPDATA%\videoenging-launcher\preview。首次释放后逐文件复核。通过独立互斥量避免重复打开。安装进程仍持有原目录和通道锁，自检成功才激活。公用开始菜单、正式工作台和项目路径不由启动器改写。
- 查新读取官方仓库最近 100 项 Releases 中符合 vX.Y.Z-rc.N-direct.M 的非草稿预发布版，按五段数字比较。锁定官方域名、SHA-256、Git 标签提交、原生入口、格式、模型、运行依赖与许可。选中的 ZIP 通过核验和独立暂存后，按当前 Windows 用户保护本地选择记录。断网时不能声称已是最新版。改变 direct 协议或原件锁时须另行审查和升级启动器。
- 主流程先运行 tools/maintenance.py --base 和 tools/release_gate.py --scenario development 核对启动器提交。在原始 direct.11 干净检出复核原始两版介质及五件和已核验的远端记录。两个 source_commit 不得互换。执行 tests/test-package.ps1，传入 -Exe、-Build、-Scratch、-Report。将 Updates.cs 与 tests/UpdatesTests.cs 用 x64 csc 编译，引用 System.Web.Extensions.dll 与 System.IO.Compression.dll，传入原版 Windows ZIP 和临时父目录执行。实际运行启动器，验证窗口、未授权状态和重新预检。最后按 installer/launcher/verify.py --help 输入对应报告核对外层五件和可选草稿记录。
- 仅在获准后发布独立预览标签。回读主分支 README、远端 EXE、清单及附件。ZIP 备用入口仍使用原验收记录。下方章节仅用于历史内置 ZIP 的构建，重现原件要切换到原提交。

## 从 rc.1 公开预览包构建 direct.11 自动安装候选包

使用本版本的干净 Git 检出、Python 3.11 或更高版本和 Git。先从 [rc.1 发布页](https://github.com/axajn01-glitch/videoenging-community/releases/tag/v1.6.6-rc.1) 取得原版 Windows ZIP 和 notices ZIP，按旧校验表确认后放入 $previous。保留旧文件。$out 须为空或尚不存在。构建过程离线完成，不执行安装、不下载生产模型。

```powershell
$commit = git rev-parse --verify HEAD
$previous = '.\.videoengine\release-rc\direct.6'
$out = Join-Path '.\.videoengine\release-rc' "direct.11-$commit"
$package = Join-Path $previous 'videoenging-1.6.6-rc.1-direct.6-windows-x64.zip'
$notices = Join-Path $previous 'videoenging-1.6.6-rc.1-notices.zip'
python -IBX utf8 installer/build_direct.py --source-commit $commit --from-direct $package --notices $notices --assets --output $out
if ($LASTEXITCODE -ne 0) { throw '构建未通过。' }
python -IBX utf8 tools/verify_delivery.py --assets $out --source-commit $commit
if ($LASTEXITCODE -ne 0) { throw '附件回读失败。' }
```

旧包 SHA-256 为 36723cdd5a7d8526bc78297e70040c6a206d2ae0ff7b7bbb78a04f0c22ae394e。沿用已锁定的启动器、上游压缩包、运行组件清单和库存。与 direct.10 相比，`runtime-plan.json` 更新四个获取脚本摘要。运行组件的分组、上游地址和文件校验值保持不变。安装器仍按 uv 的规则补齐原始归档缺少的 `BUILD` 和 `Lib/EXTERNALLY-MANAGED`，再以原有的 2,316 项文件组校验。更新许可附件的自有程序版本及校验索引，第三方原文不变。构建器只从已提交的源码读取应用内容。交付时另行确认 SHA256-DIRECT.txt、分支和标签，保留公开预览标记。首次安装与硬件验证范围见 [安装指南](INSTALL.md)。

<a id="direct11"></a>
## direct.11 的安装架构和故障恢复

| 环节 | 正常路径和验证 | 故障处理 |
| --- | --- | --- |
| 启动和检查 | 保留已锁定的 x64 Setup.exe。独立 WinForms 窗口派发 Inspect 和 Install 子进程。读取通道、用户入口、登记、卷、权限、路径、显卡驱动、内存、暂存空间、模型清单和旧文件 | 目录或通道冲突、忙碌、缺少系统 tar、驱动或许可不符均停止。点击安装后再持有目录锁和通道锁重新核对 |
| 系统和私有环境 | 未激活槽内解压锁定 CPython，补两个 uv 标记。已批准的上游提供 75 个预编译 wheel、工作流和文本引擎。按路径、成员及分组摘要复核，不调用系统 pip。微软运行库缺项须独立授权 | 重新取得损坏归档，重建受影响的组件。只有保留来源与内容凭证的旧文件可供核对。先做扩展载入探针，6 GB 另做兼容修复和运算探针 |
| 下载和部署 | 在模型下载前检查 FFmpeg 来源。按缺项选择获准的模型来源。先核对分段再检查完整 SHA-256。旧版的断点只能读，组件先复制到私有暂存。GitHub 源码 ZIP 以成员清单与组摘要为准 | 断网、响应不全或慢速时分段、换源或退避等待。首次等待 1 秒，最长单次 60 秒，单轮累计休眠最多 600 秒，请求用时另计。范围错位不拼接。暂停保留断点。仅从上游模式排除外部缓存与模型镜像 |
| 进度和恢复 | 每槽 state/install-task.json 保存清单指纹、目录、版本、阶段、检查、资源、断点、失败和恢复状态。逐文件传输收据与实际 .part 文件提供阶段内进度。每次恢复前归档上次记录，按当前文件复验 | 崩溃后根据通道的 setup 记录找回目录。进度记录不能充当校验凭证。旧版未登记的自选目录须在新版中选择一次。下载量按缺失项估算，wheel 以展开字节估计，源码 ZIP 用上限，安装卷额外保留暂存和制作空间 |
| 自检和切换 | 核对应用、FFmpeg 和运行组件。生成并核实本机短片、回执及视频 SHA-256。重新检查制作状态和工作区身份，持切换锁更新入口。预览通道使用独立开始菜单和用户级卸载登记 | 同版重建用 .fix 下的独立版本目录。通过自检才交换目录，保留 .prior-* 原件。切换异常恢复原槽。若在两次改名之间断电，下一次启动按事务和旧回执还原原槽。登记冲突保留已有项 |
| 离线运行与卸载 | 已完成安装由 VIDEOENGINE.exe 加载私有环境和本地模型。检查与修复、更新、卸载沿用原项目位置和通道保护 | 默认保留项目、作品、模型、运行组件与资料。原始回执、失败样本、旧备份不得当作本轮成功证明 |

复验入口包括 installer/tests/test-recovery.ps1、test-setup-ui.ps1、test-direct-media.ps1 与 test-incremental.ps1。使用维护工具的 --component-archive 仅抽查本地已核验的 ClipProj。可另在隔离临时目录中设置 VIDEOENGING_ORIGIN_ARCHIVE 和 VIDEOENGING_COMPONENT_ARCHIVE 为匹配的历史原包，单独运行 installer/tests/test_origins.py 做额外对照。勿把历史原包加入交付目录。

## 历史私有整包复现方法

仅供原有内部基线核对。请切换到对应的历史提交后再复现，不能将下列输出作为直取版附件或公开发布。

此候选使用 `preview` 测试通道。8 GB 及 RTX 3060 Laptop 6 GB 共用一套安装介质，安装器根据硬件选择配置。开发机需要 Windows x64、Python 3.11 或更高版本和 Windows .NET Framework 自带的 x64 C# 编译器。使用者无需自行安装编译工具。

## 复用已验证的运行组件

在目标源码提交或该版本 `app.zip` 解压后的目录中操作。使用已核验的 `runtime.zip`，以及同目录或相邻 `installer` 目录下的 `runtime-inventory.json`。运行包必须为 5,934,057,930 字节，SHA-256 为 `4a464053e0af5c03bce4ba8c8a23ad402fff74027c7155c7ec70f0b7a7d21b86`。运行包、13 项模型文件及 FFmpeg 均以锁定清单为准。分段索引依赖模型清单的原始字节，不要转换行尾或改写 JSON。源码仓库不附运行包或生成模型。

以下示例从工程根目录的已核验运行包读取。按实际位置替换输入路径和获准写入的构建目录。目录需可写且空间充足。输出路径应为全新目录，避免与旧候选、安装槽、用户工作区重叠。目录不可访问时先停止，不切换到系统盘。只在完整源码与提交一致时传入 `--source-commit`。

```powershell
$runtime = '.videoengine/step7-build/runtime.zip'
$base = 'Z:\videoenging\step8\1.6.5-rc.1+a1.1'
$media = Join-Path $base 'VIDEOENGINE-Windows-x64'
$refresh = Join-Path $base 'videoenging-1.6.5-rc.1-a1.1-update.zip'
$commit = git rev-parse --verify HEAD
if ($LASTEXITCODE -ne 0 -or (git status --porcelain)) { throw '请使用已提交且干净的发行源码。' }
python -B installer/build_release.py --runtime $runtime --output $media --version 1.6.5-rc.1+a1.1 --channel preview --source-commit $commit --external-runtime --refresh $refresh
if ($LASTEXITCODE -ne 0) { throw '构建失败，请保留现场。' }
python -B installer/verify_release.py $media --runtime $runtime --refresh $refresh --output (Join-Path $base 'verified.json')
if ($LASTEXITCODE -ne 0) { throw '核验未通过，停止交付。' }
```

`--external-runtime` 在原位置读取并验证运行包，输出目录和应用更新 ZIP 均不复制它。更新 ZIP 含 `UPDATE.txt`、`Setup.exe`、应用、许可、说明、卸载入口及绑定运行包的清单。只有已有匹配运行包的用户可直接使用更新介质。未传入该选项时会将运行包加入发行目录，优先同盘硬链接。需要单个完整 ZIP 时可加 `--bundle <新的完整包路径>`，需另留整包空间。

## 完整介质与 GitHub 附件

```powershell
python -B installer/release_assets.py $media --runtime $runtime --output (Join-Path $base 'assets')
if ($LASTEXITCODE -ne 0) { throw '分卷构建或回读校验失败。' }
```

该命令直接写入完整安装 ZIP 的连续分卷。每卷最多 1,900 MiB，符合 [GitHub 单附件小于 2 GiB 的规则](https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases)。完整发行包无自定总量上限。开发机无需另存整包，约需再留一份完整包大小的空间。脚本逐卷回读，验证各卷、整包与合并 ZIP 内每个成员的 SHA-256 及文件列表。只需预估时使用 `--plan-only` 替代 `--output <目录>`，结果中的 `written=false` 表示未写出任何分卷。

将 `assets` 中的全部文件按原名作为同一 Release 的附件。包括 `.001` 起的所有分卷、`volumes.json`、`Restore-Zip.cmd`、`Restore-Zip.ps1`、`SHA256SUMS.txt` 与 `INSTALL.md`。若另附应用更新包及其校验值，在说明中区分所需运行包。标签所指提交应与安装清单的 `source_commit` 一致。发布前独立核对远端附件及运行包第三方许可，候选版须标注实际验收范围。

下载者将全部分卷及还原工具放入同一空目录。保留分卷时，另需原 ZIP 大小的还原空间及解压空间。使用 NTFS 或 exFAT 卷，双击 `Restore-Zip.cmd`。工具逐卷校验并回读整包，匹配后才能得到 `VIDEOENGINE-Windows-x64.zip`。缺卷或哈希错误时仅补齐有问题的文件。遇到同名但不同内容的 ZIP 或中断残留，请另存后重试。完整解压后按 [安装与使用说明](INSTALL.md) 操作。

## 复现与验收边界

仅在缺少可核验运行包且已有全部对应来源时，可按 `installer/build_runtime.py --help` 指定已验证的运行树和基础解释器，将结果写入新的构建目录。脚本核对 [锁定清单](build_runtime.lock.json) 中各组文件数、字节数和内容摘要。变更依赖须单独决策和验证。核对运行包及 [第三方声明](THIRD_PARTY.md) 后再制作新介质。

`verified.json` 记录实际清单、应用成员、运行包、传输文件、文件哈希与全新安装空间估算。空间估算不含原始下载分卷、还原 ZIP、解压介质或后续作品。安装器会按可复用项目重新计算。打包和回读验证只涵盖文件和版本一致性，安装自检、模型运行、创作质量及独立使用仍按项目说明书分别判定。

旧版 `Step7B-Run.cmd` 涉及额外生成测试，`benchmark/step8r/build_release.py` 面向历史 8 GB 候选。两者不用于本次统一候选构建。

## 用户级卸载验收

在隔离目录运行 `tests/test-uninstall.ps1`，核对 Windows 登记、快捷方式归属、确认后版本变化、保留资料及中断续传。测试登记只写模拟目录。实机验收需在测试账户的「已安装的应用」检查版本、取消和默认卸载，随后复装验证模型复用。文件系统禁止创建链接时，记录实际跳过的项目。

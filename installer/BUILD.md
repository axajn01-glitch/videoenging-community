# 构建 videoenging 1.6.6-rc.1 · Windows x64

## 从已验证的 direct.5 构建 direct.6 预览介质

本次保留应用版本与启动器，增加本机协议确认、地域限制、风险提示、投稿前核对与举报说明。介质修订号单独递增。已有的 direct.5、正式入口与工作区保持原样。以下命令使用本地 Git、Python 3.11 或更新版本，不调用安装程序、联网下载或执行推理。

使用已审查的干净提交。输入为已有的 direct.5 Windows ZIP 和对应许可附件，保留两者原件。基线提交为 `fcad0548c2ab8906bfc44158524b24478190966b`，Windows ZIP SHA-256 为 `f46e1d01a35bf761aa8324957e77ff8fcfcbaa9eb2ac40d58d00a0a1cd8140e1`。示例中 `$previous` 指向输入目录，`$out` 位于获准的构建目录。请按实际路径调整，输出目录须为空。

```powershell
$commit = git rev-parse --verify HEAD
if ($LASTEXITCODE -ne 0) { throw '缺少来源提交。' }
$previous = '.\.videoengine\release-rc\direct.5'
$package = Join-Path $previous 'videoenging-1.6.6-rc.1-direct.5-windows-x64.zip'
$notices = Join-Path $previous 'videoenging-1.6.6-rc.1-notices.zip'
$out = Join-Path '.\.videoengine\release-rc' "direct.6-$commit"
python -I -B -X utf8 installer/build_direct.py --source-commit $commit --from-direct $package --notices $notices --assets --output $out
if ($LASTEXITCODE -ne 0) { throw '构建未通过，保留原介质。' }
python -I -B -X utf8 tools/verify_delivery.py --assets $out --source-commit $commit
if ($LASTEXITCODE -ne 0) { throw '附件回读失败，停止交付。' }
```

**基线与增量。** 构建器先核对旧介质的完整 SHA-256、预览清单、启动程序、应用、取得计划、组件锁及许可，再对照所选提交逐文件检查。外层仍为 55 个文件。应用在 direct.5 原 142 个文件上仅增加 `videoengine/terms.py` 和 `videoengine/safety.py` 两个模块。逐字节核对原取得计划、模型锁与双协议。不得夹带新增权重或运行包。旧版 A1 的已核验目录仍可通过 `--a1 <目录>` 替代 `--from-direct <ZIP>`。两条路线都只读小型介质，不读取模型或完整运行包。

**审核变化。** `tools/verify_delivery.py` 的 `REVIEWED_EDITS` 列出可修改文件，`NEW_APPLICATION` 列出新增应用模块，`NEW_SOURCE` 列出这些模块及对应测试。保留其余原件的路径和内容指纹。即使已提交，未审查的笔记、脚本和其他附件也会被拒绝。后续迭代以已核验的上一版介质和源码为输入，用 `fingerprint` 按新批准的可变集合计算基线指纹，逐项审核新增、改名和删除。不可用待发布树自身的摘要自动替换旧基线。不要绕过用户目录、密钥、锁定摘要或 Git 对照检查。

**附件与来源。** `--assets` 生成 Windows ZIP、源码 ZIP、原许可 ZIP、`DIRECT-INSTALL.md` 和 `SHA256-DIRECT.txt`。源码包按提交树逐项核对普通文件与 Git 对象，包含维护工具与测试，不采集工作区内的未跟踪文件。打包前仍须检查提交内的资料已脱敏。应用包只取审定的成员。未传 `--assets` 时只生成 Windows ZIP，可用 `python -I -B -X utf8 tools/verify_delivery.py <Windows ZIP> <许可 ZIP>` 核验。

**交付边界。** 五件目录单独校验。另行制作的差量和差量校验表放在该目录之外，按[工作步骤](../工作步骤.md#maintenance)验证复原结果。校验器检查 ZIP 结构、许可原文与引用、安装许可确认、工作台提示与投稿确认的必要字段、应用清单、源码及安装指南。它不代替界面可见性、实际用户授权或相应设备验证。旧 direct.3、direct.4 和 direct.5 五件可用 `--assets <原目录>` 只读核对，历史摘要表也必须与已确认的原件相符。

**候选交付。** 核对 `manifest.json` 的 preview 通道、介质修订、`source_commit` 和 `runtime-plan.json`。在 GitHub 的独立候选草稿中按原名附上五件，远端回读后比较原始记录中的 `index_sha256`、各附件摘要及目标提交。核验命令附带 `--source-commit` 时交叉检查当前 HEAD 的所有文件与源码 ZIP。省略时仅检查五件间的一致性及锁定摘要。只有内容与部署影响匹配时才沿用原验收，实机与真人范围见[验收方法](../docs/management/QUALITY.md)。`installer/entry/daily.py` 仅接受原始 A1 应用，普通预览介质不能借此接管正式入口。合并和公开发布由用户决定。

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

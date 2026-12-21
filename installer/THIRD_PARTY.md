# videoenging 1.6.6-rc.23 Windows 安装包 · 第三方软件与模型

**direct.11 的交付范围**　[组件表](licenses/DELIVERY/COMPONENTS.csv)的 312 行中，A001–A006 列出实际交付的程序和资源。其余 306 行记录外部依赖、模型与历史运行环境各层级的来源和限制。安装介质和源码均不附带 13 项生产权重、完整运行包、旧分卷、用户数据、第三方 DLL 或 FFmpeg 程序。本地发布辅助没有引入平台 SDK。VC++ v14 x64 缺项须单独授权，安装器从[微软官方入口](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist?view=msvc-170)取得安装程序，核验微软签名、架构和版本，记录实际 SHA-256。用户在微软界面确认条款与系统权限。未在本包中再分发系统运行库。安装前阅读[联网说明](licenses/DIRECT.txt)、[Python 组件来源](direct/WHEELS.md)、[其余来源](direct/ORIGINS.md)及下文的模型使用条件。

项目原创工作台、安装器及构建脚本采用 [MIT](../LICENSE)。安装介质中只有本项目的 `Setup.exe` 是独立可执行文件，其源码位于 `app.zip` 和同版源码包中的 `installer/SetupLauncher.cs`。安装程序调用 Windows 系统环境。`app.zip` 内的 `installer/runtime-inventory.json` 仅用于核对运行环境。下表中的 `third_party` 文件可在解压应用或源码后查阅。

**声明附件**　保留[许可索引](licenses/DELIVERY/README.md)、[版权声明](licenses/NOTICE)和同版 `videoenging-1.6.6-rc.23-notices.zip`。附件内 `NOTICES.csv` 的 226 条记录对应 174 份去重文本，`NATIVE.csv` 的 430 项为历史原生库、字体等文件的核对记录。附件只提供文本与清单。核对 [SHA256.txt](licenses/DELIVERY/SHA256.txt) 及附件内部摘要，另以发行校验表核对整包。任何差量交付都应保留声明和完整包的校验依据。

## 随应用提供的内容

| 来源与版本 | 安装内容、许可和取得方式 |
| --- | --- |
| VIDEOENGINE contributors | 工作台、安装程序、合成音效代码及配套脚本。自有代码采用 [MIT](../LICENSE)。 |
| ViMax 1.2.0，`fd4b72e7` | 编剧和分镜提示模板。保留 MIT 许可及源文件对照。[项目声明](../third_party/vimax/SOURCE.md) · [固定源代码](https://github.com/HKUDS/ViMax/tree/fd4b72e7731be6e5f88486206d25ea59849b0285) |
| pico，`7d550c78` | 人脸定位级联文件，用于剪辑提示。保留 Nenad Markus 的 MIT 许可证。[项目声明](../third_party/pico/SOURCE.md) · [固定源代码](https://github.com/nenadmarkus/pico/tree/7d550c78b2c31a4e1dfc5bcdfe9da013297b5cc8) |
| reventadirecta 的 H3 工作流，`ea4ff39a` | 工作台基于该图调整参考帧、画幅、采样和 MP4 输出，随附 Ando 的许可。[原始工作流](https://github.com/reventadirecta/MiniMax-H3-ComfyUI-8GB-VRAM/tree/ea4ff39a99eb9b599ed361f874231d5fb33ad691) · [MIT](licenses/H3-workflow.txt) |
| Comfy Org 工作流模板 | Wan 引导模板及图像编辑节点参考。保留 Comfy Org 的 MIT 声明。[Wan 固定上游](https://github.com/Comfy-Org/workflow_templates/tree/da38c7a2e38f7bd5f79d2c43252f2ae1625f2e46) · [MIT](licenses/Comfy-workflow-templates.txt) |
| MediaPipe Face Landmarker | Google MediaPipe 的离线面部运动测量组件，由 Comfy-Org 转换为 safetensors。[上游模型卡](https://huggingface.co/Comfy-Org/mediapipe) 标注 Apache-2.0。[固定来源及校验](../third_party/facepose/SOURCE.md) 和 [许可](../third_party/facepose/LICENSE) 保存在应用源码中。仅包含原始 5,423,900 字节的这一份权重，SHA-256 为 `a98c4806081d40eba35102a0f6dc0000c2e1388b72cf24e691703d0605bd888a`。 |
| 声音 | 环境声、铃声、杯底碰桌声和脚步声由 `videoengine/editing.py` 中的 `videoengine_procedural_v1` 在本机合成。选择旁白时调用目标 Windows 已安装的系统语音，语音包由 Windows 提供。 |

**版权和源码义务**　按 [MIT](https://opensource.org/license/mit) 保留 A001–A005 的原版权和许可全文，包括 ViMax、pico 两份独立 LICENSE 以及工作流的两份声明。按 [Apache-2.0 第 4 节](https://www.apache.org/licenses/LICENSE-2.0) 为 A006 保留许可、来源及适用声明。应用沿用 [Comfy-Org 发布的转换文件](https://huggingface.co/Comfy-Org/mediapipe/blob/main/detection/mediapipe_face_fp32.safetensors)，未二次修改。后续若修改文件或分发衍生版本，须标明改动并保留适用的上游署名与 NOTICE。以上两类许可未另外要求提供对应源码。

**旧运行环境的边界**　`videoengine/comfy_worker.py` 在本机加载已取得的 ComfyUI。直取包只提供本项目的适配源码。对外提供整套运行环境或组合程序时，应再按 [GPLv3 第 2、4–6 节](https://opensource.org/license/gpl-3-0) 核对 ComfyUI、Spectrum、前端及相关衍生部分的许可、修改声明与对应源码。对 PyAV 内的 FFmpeg、x264、x265 须先厘清[具体构建的许可组合](https://ffmpeg.org/legal.html)，按适用版本交付对应源码、补丁、构建材料及必要的替换或重链接权利。仅列上游下载地址无法证明这些义务已经履行。不得将旧运行包、分卷、SDK 运行库、缓存或用户自行取得的模型并入本介质。

## 旧版私有运行包的程序

| 程序 | 版本、来源及许可 |
| --- | --- |
| CPython x64 | 3.11.15，python-build-standalone 构建，分发的 `LICENSE.txt` 包含 PSF 及各组成部分声明。运行树保留标准库、Tcl/Tk 和扩展的声明。[CPython 3.11.15](https://github.com/python/cpython/tree/v3.11.15) · [发行构建](https://github.com/astral-sh/python-build-standalone/releases) |
| ComfyUI 与本地节点 | Python 源码随 `runtime.zip` 提供。ComfyUI 使用 GPL-3.0，Ming 树固定 `026ed501`，Wan 树固定 `a277b5bf`，H3 树以运行包组哈希固定。ClipProj 0.1.13 采用 MIT，Spectrum 0.2.30 采用 GPL-3.0-or-later。[ComfyUI](https://github.com/Comfy-Org/ComfyUI) · [Ming 固定版本](https://github.com/Comfy-Org/ComfyUI/tree/026ed501e0acf92f3066cfe5075ca3b85629e31e) · [ClipProj](https://github.com/nicolab28/ComfyUI-ClipProj/tree/c01ba8fb8f41b4f2094dbd0b185cdc238fb6134c) · [Spectrum](https://github.com/xmarre/ComfyUI-Spectrum-MiniMax-H3/tree/7df883bb2361b7884ad789e97effd1dc37c8963a) |
| llama.cpp | Windows CPU 版 b12669，用于本机 Qwen3。原组件采用 MIT，运行包保留 OpenMP 声明。[源码与发行包](https://github.com/ggml-org/llama.cpp/releases/tag/b12669) · [MIT](licenses/llama.cpp.txt) |
| PyTorch / TorchVision / TorchAudio | 8 GB 主线使用 2.10.0+cu130、0.25.0+cu130、2.10.0+cu130，6 GB 配置使用对应 cu128 版本。保留各 wheel 的源码许可、第三方声明及 CUDA/cuDNN 二进制的独立授权。NVIDIA 库随本软件运行时使用，NVIDIA 组件适用其 SDK 和后端条款。NVIDIA 驱动由显卡或电脑厂商提供。[Torch 源码](https://github.com/pytorch/pytorch/tree/v2.10.0) · [官方 wheels](https://download.pytorch.org/whl/) · [CUDA 13.0 许可及可分发清单](https://docs.nvidia.com/cuda/archive/13.0.0/eula/index.html) · [CUDA 12.8 许可](https://docs.nvidia.com/cuda/archive/12.8.0/eula/index.html) · [cuDNN 条款](https://docs.nvidia.com/deeplearning/cudnn/backend/latest/reference/eula.html) |
| comfy-kitchen 与 Python 依赖 | Ming 的独立 comfy-kitchen 0.2.42 覆盖层及其余 wheel 按随包清单定位原始 `.dist-info` 声明和上游。缺少结构化许可证字段的 wheel 可查同条目记录的声明文件。[comfy-kitchen 0.2.42](https://pypi.org/project/comfy-kitchen/0.2.42/) · [运行组校验清单](build_runtime.lock.json) |
| PyAV | Windows x64 18.1.1。其 BSD 授权 Python 绑定加载随 wheel 分发的 FFmpeg 8.1.3 DLL，包括 GPL 编解码器 x264、x265。提供构建该版本的上游补丁、Windows 构建工具说明、依赖源码下载地址和校验和。[PyAV 源码](https://github.com/PyAV-Org/PyAV/tree/v18.1.1) · [对应源码和构建脚本清单](licenses/PyAV-FFmpeg-sources.json) · [GPL](licenses/GPL-2.0.txt) · [LGPL](licenses/LGPL-2.1.txt) |
| Microsoft Visual C++ 运行库 | Microsoft.VC143.CRT 14.44.35211.0 x64，依据 Visual Studio 2022 可再分发文件清单进行应用本地部署。微软对这些文件保留权利。对外分发方须具备相应 Visual Studio 许可。[微软可分发清单](https://learn.microsoft.com/visualstudio/releases/2022/redistribution) · [微软许可说明](https://learn.microsoft.com/cpp/windows/redistributing-visual-cpp-files) |

## 旧版运行包中的界面与库

ComfyUI 前端 1.59.6 的发布资源带有构建提交 `c62d747f378e0fa277cbb5137bffaf282598c64c`。该版本的可编辑前端、依赖锁和构建脚本可按提交下载。ANGLE 的 Chromium 第三方声明位于 `comfy_angle/LICENSES.chromium.html`，相邻的 `electron-LICENSE` 随原包提供。[前端对应源码](https://github.com/Comfy-Org/ComfyUI_frontend/archive/c62d747f378e0fa277cbb5137bffaf282598c64c.tar.gz) · [前端 GPL](licenses/ComfyUI-frontend.txt) · [随版本声明](licenses/ComfyUI-frontend-NOTICES.txt)

ComfyUI 工作流索引及媒体 wheel 的 METADATA 将其许可标为 MIT。其独立发布包名和版本见运行组件清单，发行文件可在 PyPI 的对应版本页获取。绑定库亦保留各自许可及随 DLL 分发的独立声明。[工作流及媒体来源](https://github.com/Comfy-Org/workflow_templates) · [PyOpenGL](licenses/PyOpenGL.txt) · [SentencePiece](licenses/sentencepiece.txt) · [Spandrel](licenses/spandrel.txt) · [Hugging Face Tokenizers](licenses/tokenizers.txt) · [trampoline 0.1.2](https://pypi.org/project/trampoline/0.1.2/)

## 安装时取得的文件

**来源选择**　[模型清单](models.json)固定 13 项 Hugging Face 来源和对应的 hf-mirror.com 镜像，[分段索引](download_ranges.json)为其中 10 项另列 modelscope.cn。默认模式优先检查可用本地原件，缺件时可能探测、选择并切换这些网络来源。选择「仅从上游」会跳过模型镜像和外部复用来源，仍核对目标目录中已有的合格文件及断点。此选项不会把第三方量化发布者变成模型原作者。请先确认相应来源、地区和使用授权。SHA-256 只确认版本与字节，无法代替授权。

| 项目 | 许可与来源 |
| --- | --- |
| FFmpeg 命令行和 ffprobe | 从 Gyan 的 8.1.1-full_build 原始 ZIP 直接取得。该版本启用 GPL、version3 和 x264，安装后原始 LICENSE、README 位于 `cache/bin/ffmpeg-docs/`。安装器也可校验并复用用户已有的同字节副本。[原始二进制](https://github.com/GyanD/codexffmpeg/releases/tag/8.1.1) · [FFmpeg 源码](https://ffmpeg.org/releases/ffmpeg-8.1.1.tar.xz) · [发布者构建说明](https://www.gyan.dev/ffmpeg/builds/) |
| Qwen3-4B-Q4_K_M | Qwen 发布的 GGUF，Apache-2.0，Copyright 2025 Alibaba Cloud。[模型原许可](https://huggingface.co/Qwen/Qwen3-4B-GGUF/blob/bc640142c66e1fdd12af0bd68f40445458f3869b/LICENSE) · [Apache-2.0](licenses/Apache-2.0.txt) |
| Ming-Image-0.2-Design | inclusionAI 原始权重采用 MIT。StudioYebisu 提供三份计算所需的量化权重和 VAE。[原许可](licenses/Ming-Image.txt) · [量化发布方](https://huggingface.co/StudioYebisu-ship-it/Ming-Image-0.2-Design-FineQuant-ComfyUI/tree/464ac77a8490ef559702173ff34e9cdc111f9ac8) |
| MiniMax H3 视频和 H3-Image 图像 | 视频主模型为 starsfriday 量化，[视频 VAE](https://huggingface.co/Kijai/MiniMax-H3-experimental/tree/43680538b2fc75274b1852b41b1e9cc7956b5dfb)由 Kijai 转换，图像主模型和 VAE 由 Comfy Org 发布。分别适用[视频许可](licenses/MiniMax-H3.txt)与[图像许可](licenses/MiniMax-H3-Image.txt)，另附 [NOTICE](licenses/NOTICE)。 |
| H3 共享文本编码器与投影 | Qwen3-VL-4B 基础发布为 Apache-2.0。[编码器量化](https://huggingface.co/Stick9190/qwen3vl_4b_int8_convrot/tree/d9449494156acb47a84c68777d78bd8d9d5df97d)由 Stick9190 发布。[投影](https://huggingface.co/NicoLab28/ClipProj-MiniMax-H3/tree/2ebdbcdc27a29a9607efdb221a9afcb9a0cdd808)作者 NicoLab28 对自身矩阵指定 MIT，底层权重仍受相应协议约束。 |
| Wan 2.2 与 UMT5 | 除最终 H3 路线外，版本兼容工作流使用早先实测的 Wan2.2-TI2V-5B、VAE 和 UMT5-XXL。分文件下载和版本见模型清单。原始 Wan 和 UMT5 模型采用 Apache-2.0。[Wan](https://huggingface.co/Wan-AI/Wan2.2-TI2V-5B) · [UMT5](https://huggingface.co/google/umt5-xxl) |

**转换权重 W006、W007**　Stick9190 编码器和 Kijai 视频 VAE 的锁定来源未单列转换许可。原模型的授权不能单独证明转换者新增贡献的许可范围。取得和使用前确认适用权利，无法确认时停止相应安装。再分发前须取得覆盖相应转换文件的明确依据。

<a id="report"></a>

## 本地使用责任及举报

使用者在工作台接受两份协议，承诺遵守各自第 V 节及附件 A 全文。对输入的合法来源、所需同意、输出复核及分享方式负责。不得冒用身份、侵害未成年人、骚扰、造假或用本模型及其输出改进协议不允许的其他模型。不得规避保护。本机只检查文字中明确的高风险请求，命中后提示原因并停止提交。它不能从照片推断授权，也不会替用户核实所在地或审定每一帧。

公开内容须醒目标识为 AI 生成。工作台提示及复制简介有助于披露，用户另行上传、转发或编辑后仍要保留标识并检查展示地区。软件不加改原片，不代替平台声明。

**举报办法。** 使用工作台中的举报模板，填写版本、问题类别、发生在哪一步、可公开的简短描述及希望的处理。不要附带私人原件、本机路径或他人个人信息。离线时先复制保存。联网后可手动在[项目 Issues](https://github.com/axajn01-glitch/videoenging-community/issues/new)提交。举报由项目维护者 [@axajn01-glitch](https://github.com/axajn01-glitch) 受理。公开的 Issue 请只写脱敏信息。如有原交付方的私下联系方式，可通过原渠道提供确有必要的补充材料。工作台不会自动发送，也不把打开链接当作受理。

**维护者处置。** 维护者收到善意举报即核查，以最少必要信息记录影响范围。先停止传播受影响的附件或内容，必要时暂停相关功能或限制反复违规者取得软件的权限。修复后用去标识样例加回归，反馈处理结果。在每次对外交付、协议更新或收到有效报告时复核措施。对外提供期间定期确认渠道可达。离线副本无法远程撤回。若无法有效处理，暂停对应分发。

## 使用 H3 的产品和服务

向第三方提供可生成输出的产品时，即使用户自行取得权重，也应核对 [MiniMax H3](https://huggingface.co/MiniMaxAI/MiniMax-H3/blob/main/LICENSE) 和 [MiniMax-H3-Image](https://github.com/MiniMax-AI/MiniMax-H3-Image/blob/main/LICENSE) 两份协议及各自的附件 A。以下按条款列出需要落实的条件。

- **地域和输出**　两份协议第 I、II、V.3–4 节的适用地域均排除欧盟、英国、韩国和美国。除非另有授权，不得在排除地域使用、复制、修改、分发或展示相关作品及输出。跨境分享成片也须核对。不得用相关作品、输出或结果改进其他 AI 模型，协议对相应模型自身及其衍生模型的例外除外。
- **接收者和用户**　按第 III 节履行适用的协议副本、改动说明和 NOTICE 义务。按第 V.1–2 节，在提供访问前告知每位接收者或用户，并以可执行的条款约束其遵守至少涵盖第 V 节与附件 A 的限制。
- **防护和举报**　按第 V.5 节，在向第三方提供生成产品前实施、测试与风险相称的技术和组织防护，持续维护并定期复核，覆盖违规访问、用途、输出和第三方权益。维持可访问的举报渠道，对善意举报或已知违规及时调查并采取合理处置，必要时限制反复违规者。下载确认和文件校验不能代替这些持续责任。
- **商业与托管条件**　按第 IV 节，使用相应模型的商业产品或服务须在界面显著展示「MiniMax H3」或「MiniMax-H3-Image」。视频协议要求商业产品及服务年营收超过 2,000 万美元或等值金额时事先取得独立书面授权。图像协议要求使用者及／或其关联方年化营收超过 100 万美元，或向第三方提供托管服务时，[事先申请并取得独立书面授权](https://platform.minimax.io/console/license)。

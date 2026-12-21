# videoenging · Windows 应用介质的第三方声明

本页适用于 **不附运行包的 1.6.6-rc.23 系列应用**。准确程序版本、源码提交与应用摘要见同版 manifest.json。保留旧安装只供原授权用户本机复用。不要把旧版 runtime.zip、旧安装分卷、机器缓存或工作区随本应用公开上传。

## 本包提供的材料

[逐项清单](COMPONENTS.csv) 列出组件名称、版本或识别依据、许可、源码义务、在本包中的处理方式和证据索引。[SHA256.txt](SHA256.txt) 锁定本页、清单和同版独立附件 `videoenging-1.6.6-rc.23-notices.zip`。安装端无需解压该附件才能使用软件。离线查阅时，可将它与本页放在一起。附件本身只含文本、声明与清单。

- A 行标出本包实际附带的程序和资源。自有程序、SetupLauncher.cs 和构建脚本按根 LICENSE 提供。app.zip 内 third_party 的各目录附来源与原件许可。工作流适配记录见 installer/THIRD_PARTY.md，配套 MIT 原文在 installer/licenses。MediaPipe 小型测量权重来自 [Comfy-Org](https://huggingface.co/Comfy-Org/mediapipe/tree/f787efc1ad99492ec7d5b6564c0dd6c48d84ee49)，保留转换方和 Apache-2.0，未再修改。
- 其余行说明应用需要或既有运行环境使用的外部内容。新应用介质不转发这些程序、库、字体、词表、工具或 13 项生产权重。仅使用合法取得、与锁定版本一致的本地副本或由用户按相应条件直接从获授权的来源取得。表中取得方式描述可采用的途径，不承诺所有上游供应链都已核准，也不表示新电脑已完成安装实测。无法确认来源、许可或完整性时应停止相应安装，保留原槽。
- 附件中 NOTICES.csv 从原件路径或上游 URL 映射到 texts 目录，附字节数和实际 SHA-256。相同内容只保存一份。HTML 声明按原字节以纯文本保存，避免执行网页脚本。NATIVE.csv 将 430 个原生、字体及特殊成员逐一对应母包和专项表项。baseline 下的 CSV 与 JSON 是既有锁定运行环境的证据，早期“待补声明”以当前原文索引为准。发行附件 SHA256.txt 逐文件覆盖其余成员。
- 运行包基线 SHA-256 为 `4a464053e0af5c03bce4ba8c8a23ad402fff74027c7155c7ec70f0b7a7d21b86`。参考版本、路径和导入表用于确认对象。同一库可有多个目录、版本和交叉表项，各行不可相加当作独立产品数。PE 字段是版本资源，缺失或为通用号时不能推断发行修订。清单中的“待核”项不作权利推定。

## 如何找到一项组件

| 表项 | 查阅位置与实际处置 |
| --- | --- |
| P、E、B | 75 个 Python 分发实例、43 项 ensurepip 及内嵌来源，另列原生与字体成分。附件 baseline/python 有发行包 METADATA、RECORD 证据、上游提交和声明路径。trampoline 0.1.2 与 pip 内部来源的声明已补入。torchfrtrace.exe 和 torchrun.exe 是构建机生成的 uv 入口，含构建时绝对路径，不转发。TorchVision 自带的 python311.dll 为 3.11.14，与主解释器不同。 |
| V | baseline/vendor/vendor-inventory.json 按原路径及文件名区分每个 DLL，包含 33 份 CUDA、16 份 cuDNN、23 份微软、4 份 Intel 和 1 份 LLVM。wheel-sources.json 为 PyTorch 版本锁，不能作为再分发授权。 |
| M、T、F | baseline/media 有 PyAV 的 23 个 DLL、实际导入表、源包及补丁清单和构建输入。F 指独立 Gyan FFmpeg，下载及提取锁在 installer/ffmpeg-upstream.json。 |
| C、L | CPython、标准库及依赖，llama.cpp b12669 的 CPU 程序、关联库、内嵌界面和字体。按 NOTICES.csv 查 python-runtime、python-stdlib、llama-* 及 Scripts/LICENSE.txt。baseline/other/evidence.json 列 llama 原件。部分前端依赖按固定源码的构建输入追踪，尚无完整打包依赖清单。 |
| U、K | 三棵 ComfyUI 源树、两个节点和九组内嵌分词资源。evidence.json 的 tokenizer 记录按路径实际为 23 个数据文件和 3 个代码文件，每棵树均有这 23 个数据文件。源码树许可未能逐项证明分词数据来源和再分发权。 |
| W | installer/models.json 有逐项来源、版本、字节数及校验。量化、投影和视频模型的条件分别处理。两份 MiniMax 协议明确限制地域、商业或托管用途，详见 installer/licenses/MiniMax-H3.txt、MiniMax-H3-Image.txt 及 NOTICE。用户须确认相应用途、地域和其他资格。 |

## 转发时的许可与源码规则

本节用于解释表中简写。原件条款优先，组合中的其他组件须分别满足。未核实的静态链接、编解码专利和发行主体资格不能由此表推定。

- **保留声明、声明及变更**。按 [MIT](https://opensource.org/license/mit)、BSD、ISC 等原文保留署名、版权、许可、免责声明和适用的不背书要求。Zlib 禁止冒认来源，改动须注明。按 [Apache-2.0 第 4 节](https://www.apache.org/licenses/LICENSE-2.0) 附许可、标记改动、保留适用声明和 NOTICE。PSF 保留历史许可并说明衍生变化。这些许可通常不另要求提供源码。OFL 字体保留署名许可，不得单独出售字体，修改要处理保留字体名。公共领域、CC0 或同类声明按实际范围保留原文。libjpeg-turbo 的署名为 “This software is based in part on the work of the Independent JPEG Group.”
- **源码及构建**。转发 GPL 程序时保留许可、版权、源码和修改记录。转发二进制还须按适用版本提供完整对应源码、补丁、构建与安装材料。使用 [GPLv3 第 6(d) 节](https://opensource.org/license/gpl-3-0) 时须在二进制旁明确说明如何免费、等效取得，维护可用性。GPLv2 另按第 3 节。LGPL 按相应版本提供库源码、变更及适用的替换、重链接和调试权利。MPL 按[第 3 节](https://www.mozilla.org/en-US/MPL/2.0/)提供受辖文件源码并告知取得途径。GCC、LLVM 例外须核构建条件和库本体义务。仅附许可与 URL 不能替代对应源码交付。
- **构建材料索引**。[ComfyUI H3/Wan](https://github.com/Comfy-Org/ComfyUI/tree/a277b5bf213e8a44fa34817b7770b54f86ef4cea)、[Ming](https://github.com/Comfy-Org/ComfyUI/tree/026ed501e0acf92f3066cfe5075ca3b85629e31e)、[前端](https://github.com/Comfy-Org/ComfyUI_frontend/tree/c62d747f378e0fa277cbb5137bffaf282598c64c)、[Spectrum](https://github.com/xmarre/ComfyUI-Spectrum-MiniMax-H3/tree/7df883bb2361b7884ad789e97effd1dc37c8963a)、[PyAV](https://github.com/PyAV-Org/PyAV/tree/v18.1.1) 和 [FFmpeg 构建](https://github.com/PyAV-Org/pyav-ffmpeg/tree/11aa2e28d0f07657da5f7256ba59e1e9214f9009)。PyAV 18.1.1 实物中 FFmpeg 8.1.3 同时链接 x264 和 x265，库自报与[原项目组合要求](https://ffmpeg.org/legal.html)存在差异。未核准其组合的再分发权，不能通过改标签、重新压缩或换下载域名消除疑点。comfy-aimdo 的 Detours 修订、GLE 的授权选项、媒体素材及字体依赖也应按实物查验。
- **SDK 条件与厂商资格**。按 [CUDA 12.8.1](https://docs.nvidia.com/cuda/archive/12.8.1/eula/index.html)、[13.0.0](https://docs.nvidia.com/cuda/archive/13.0.0/eula/index.html) 和 [cuDNN 9.10.2](https://docs.nvidia.com/deeplearning/cudnn/backend/v9.10.2/reference/eula.html)、[9.12.0](https://docs.nvidia.com/deeplearning/cudnn/backend/v9.12.0/reference/eula.html) 检查可转发文件、增值应用、用途、署名、下游保护、合规及开源兼容性。两套 cusolverMg、nvrtc.alt 和 nvJitLink 文件名仍待核。微软须核 [Visual Studio 资格与清单](https://learn.microsoft.com/en-us/cpp/windows/redistributing-visual-cpp-files?view=msvc-170) 和下游条款。[Intel](https://cdrdv2-public.intel.com/777665/intel-software-development-tools-license%20-overview-august-2024.pdf) 需有精确版本清单、适用授权及下游限制依据。专有组件不以项目 MIT 许可转授，不主张有权提供其源码。用户直接取得仍须遵守供应方条款。


# Windows 非 wheel 组件直取与许可

本目录提供安装时从原始上游取件的实现。发行者交付程序、完整路径清单、版本和 SHA-256，不把旧版 runtime.zip、上游压缩包、用户安装缓存或模型混入此模块。用户获得的上游文件仍适用各自许可。将下载目录或安装完成的目录打包转给他人，会重新涉及第三方再分发条件。

## 版本与处理

| 组件 | 上游版本及完整源码 | 许可、源码要求与本版本行为 |
| --- | --- | --- |
| CPython 和 Astral 独立解释器 | [3.11.15](https://github.com/python/cpython/tree/v3.11.15)，[20260602 Windows x64](https://github.com/astral-sh/python-build-standalone/releases/tag/20260602)，[uv 同版来源清单](https://github.com/astral-sh/uv/blob/48548c496e835a84c9a69d7d7e7d3b4b809fad8c/crates/uv-python/download-metadata.json) | [PSF 与历史许可](https://docs.python.org/3.11/license.html)要求保留许可、署名及派生版本变更摘要，本身不要求提供全部源码。直接取得原始归档，选取 2,316 个文件，保留 LICENSE.txt、标准库代码、开发头和 Tcl/Tk，剔除独立管理的 site-packages，按 uv 记录 BUILD 为 20260602。未修改 Python 可执行程序。 |
| CPython 附属库 | OpenSSL 3.5.6、SQLite 3.53.1、Expat 2.7.4、libmpdec 2.5.1、zlib 1.3.1、libffi 3.4.2、XZ 5.8.1、bzip2 1.0.8、Tcl/Tk 8.6.12、Tix 8.4.3、ensurepip 中的 pip 24.0 与 setuptools 79.0.1 | 原始解释器归档组成部分。分别涉及 Apache-2.0、公共领域、MIT、BSD、zlib、0BSD、Tcl/Tk 及相应第三方条款。保留解释器内各自声明，配合 python-runtime-notices.txt、python-stdlib-notices.rst 及 wheel 许可索引。未据此授予单独转发权。 |
| ComfyUI H3、Wan | [0.46.0 · a277b5bf](https://github.com/Comfy-Org/ComfyUI/archive/a277b5bf213e8a44fa34817b7770b54f86ef4cea.zip) | GPLv3。两处复用同一源码包，各保留 1,270 项，包括 LICENSE、节点、构建及依赖声明。按旧安装锁还原非二进制文件 CRLF。 |
| ComfyUI Ming | [0.46.0 · 026ed501](https://github.com/Comfy-Org/ComfyUI/archive/026ed501e0acf92f3066cfe5075ca3b85629e31e.zip) | GPLv3。取原始源码，1,282 项原字节保留。三树内各九组 tokenizer 只由上游提供，项目未取得独立再分发授权。 |
| ClipProj | [0.1.13 · c01ba8fb](https://github.com/nicolab28/ComfyUI-ClipProj/archive/c01ba8fb8f41b4f2094dbd0b185cdc238fb6134c.zip) | [MIT](https://opensource.org/license/mit)。原始源码 22 项，含许可和版权声明。无额外强制源码提供条件，权重依各自条款。 |
| Spectrum | [0.2.30 · 7df883bb](https://github.com/xmarre/ComfyUI-Spectrum-MiniMax-H3/archive/7df883bb2361b7884ad789e97effd1dc37c8963a.zip) | GPL-3.0-or-later。原始源码 150 项，保留 LICENSE、COPYRIGHT、依赖和构建材料。 |
| llama.cpp CPU x64 | [b12669 官方包](https://github.com/ggml-org/llama.cpp/releases/tag/b12669)，[源代码及构建脚本](https://github.com/ggml-org/llama.cpp/archive/30ec35ae2e27f1eca486af02b9d3d53fa7a26950.zip) | MIT。用户直接获取官方程序，选取 26 项。含按构建脚本锁定的 LLVM OpenMP 22.1.8 许可，保留 Apache-2.0 WITH LLVM-exception。BoringSSL 构建版本 0.20261105.0、miniaudio 0.11.26、cpp-httplib、nlohmann、stb、内嵌 UI 与字体的已确认声明见 llama-native-*.txt、llama-ui-*.txt。主项目不转发上述二进制文件。 |
| Microsoft VC++ x64 | [系统 v14 运行库](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist?view=msvc-170)，[微软官方下载](https://aka.ms/vc14/vc_redist.x64.exe) | [微软条款和再分发说明](https://learn.microsoft.com/en-us/cpp/windows/redistributing-visual-cpp-files?view=msvc-170)。不发布本机构建工具中的 18 处 CRT 副本。对系统目录中 10 个 DLL 检查 Microsoft 签名、版本不低于 14.44.35211.0 并记录 SHA-256。系统组件有独立版本回执。不得以系统安装成功替代原始 18 处文件的哈希，亦不降级更新的系统组件。原始 Python 归档另有两个 vcruntime 文件，按原锁核验。 |

[GPLv3 第 4 至 6 节](https://opensource.org/license/gpl-3.0)规定了源码复制、修改声明和二进制交付时提供对应源码的要求。上述源码直取入口保留完整固定提交的源码归档，供定位依赖、构建方法和许可证。若另行散发 GPL 二进制，需同时满足对应源码、构建材料、必要的安装信息以及在相关期间保持可取得等要求。单独添加一个外链不能补正旧发行介质的全部义务。依赖的 [Apache 2.0](https://www.apache.org/licenses/LICENSE-2.0) 及 [OFL 1.1](https://openfontlicense.org/open-font-license-official-text/) 等条款依原文执行。

## 安装器调用边界

1. 安装器先核验介质和应用源码，持有安装锁，提供未激活的专属候选缓存目录与独立下载目录。各目录禁止重定向。已有可用版本应优先走原位复用路径，无需再次安装任何组件。
2. bootstrap.ps1 接收 -Root、-Downloads 和显式开关 -Online。下载或复用现有的上游 Python 归档，检查 25,675,651 字节及完整 SHA-256，持有只读锁后用系统 tar.exe 临时解压。通过隔离解释器核验并安装原 2,316 个文件，返回唯一的 Python 路径。临时引导目录随即移除。
3. 用返回的 Python 加 -I -S -B -X utf8 启动 origins.py，传入 --root、--downloads 和显式 --online。未传联网开关时缺少组件会停止。可复用安装器接口 prepare(root, downloads, online=False)。仅已持有相应授权的构建环境可显式指定 --crt，直接核验原 18 项。常规系统前置条件路径不复制这些 DLL，不自动提权、修改系统或替用户接受许可。
4. origins.json 列出全部原始来源、版本、二进制包摘要、路径和分组摘要。GitHub 源码 ZIP 外壳可能变化，提取前只选已登记的精确成员，再依原 build_runtime.lock.json 按排序路径、零字节和原始成员 SHA-256 校验完整文件组。任何差异在写入该组前停止。已有不同内容不覆盖。写入候选后重新核验，报告经标准输出返回。
5. 此模块不激活版本，不调用模型，不分发旧运行包。Python wheel、FFmpeg、模型、整机自检和最终安全切换由相应安装流程处理。旧运行包的整体再分发结论不会因本模块而改变。

# Windows CPython 3.11 组件直取

`wheels.lock.json` 固定 75 个组件实例。各条列出名称、版本、目标组、官方出处、文件地址、归档 SHA-256、已验收安装的 METADATA 和 RECORD 摘要。安装器只处理已锁定的文件。它不会求解新依赖、执行 wheel 内脚本或回退到源码编译。

- 69 个 PyPI 文件通过目标版本、Windows x64 或通用标签与对应文件页匹配。文件地址据官方发布的 BLAKE2b-256 和文件名按 [PyPI JSON 示例](https://docs.pypi.org/api/json/) 的分段方式构造，校验使用发布页的 SHA-256。
- 6 个 CUDA 轮子来自 [PyTorch cu128](https://download.pytorch.org/whl/cu128/) 和 [cu130](https://download.pytorch.org/whl/cu130/) 官方索引。三件分别为 torch 2.10.0、torchaudio 2.10.0、torchvision 0.25.0。原包所排除的可选 nvperf_host.dll 继续排除。
- 仅将运行组件落到新暂存区。下载失败保留可接续的临时文件。原始 wheel 只在用户本地缓存复用。已有安装的复用路径无需调用此模块。离线模式若缺文件会明确中止。
- 安装器在写入前核对 [wheel 的 RECORD](https://packaging.python.org/en/latest/specifications/binary-distribution-format/)，还原既有安装记录并检查摘要。references 仅为旧版安装工具附加条目的名称、摘要和长度，不解压、不生成这些路径。原始许可证和权利声明保留在对应组件中。

| 组件组 | 件数 | 安装文件数 | 字节数 |
| --- | ---: | ---: | ---: |
| py311-cu128 | 71 | 44,788 | 5,953,727,174 |
| cu130 | 3 | 12,044 | 2,772,949,730 |
| ming-kitchen | 1 | 64 | 220,163,787 |

cu130 旧包的 bin/torchrun.exe 与 bin/torchfrtrace.exe 为安装工具生成的本机命令入口，含构建机绝对路径。直取版排除这两个不具备可移植性的程序，减少 92,160 字节。原始 Python 模块与正式推理入口保留。新组摘要和原组摘要均见锁文件，二者应分别核对。历史安装与回执不修改。

## 验证范围

`installer/tests/test_wheel_source.py` 只用小型合成文件覆盖缓存复用、校验、续传、路径和污染拒绝；`installer/tests/check_wheel_records.py <历史 runtime.zip>` 可在不展开运行包的前提下，用原始 75 份安装记录和压缩包元数据重算三个组的预期值。两者都不连接网络。原始下载文件当前可达性、首次直取安装和真实 wheel 解包一致性仍需在首次正常准备依赖时确认。与锁定内容不一致时应停止，不得用近似版本覆盖。

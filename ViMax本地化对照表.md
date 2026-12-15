# ViMax 固定版本与本地化对照表

[首版工作步骤](工作步骤.md) · 第 1 步源码核对日期为 2026-11-23，硬件基线更新于 2026-11-24。

**复用 ViMax 的编剧、分场、拆镜、机位关系和按序拼片。** VIDEOENGINE 需要接入本机的文本推理、视觉判断、制图和视频生成。现有拼片逻辑可以作为起点；竖屏、独立音轨和只改一镜的版本管理还要由项目实现。

## 已核对的版本

| 项目 | 固定值 |
| --- | --- |
| 官方仓库 | [HKUDS/ViMax](https://github.com/HKUDS/ViMax) |
| 提交 | [fd4b72e7731be6e5f88486206d25ea59849b0285](https://github.com/HKUDS/ViMax/commit/fd4b72e7731be6e5f88486206d25ea59849b0285) |
| Git 源码树 | `9f8eb024cfc7b7a7ad027808b1b343f86b957364` |
| 上游版本 | 项目元数据为 1.2.0。后续以完整提交号取得本次核对的代码。[项目元数据](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/pyproject.toml#L1-L6) |

在空目录中执行以下命令即可取回固定源码。最后一条命令输出的完整提交号应与表中一致。

```powershell
git init ViMax
git -C ViMax fetch --depth=1 https://github.com/HKUDS/ViMax.git fd4b72e7731be6e5f88486206d25ea59849b0285
git -C ViMax checkout --detach FETCH_HEAD
git -C ViMax rev-parse HEAD
```

## 从用户创意走到成片

**网页和命令行有两个配置入口。** 网页的 `POST /api/messages` 启动 Python 对话进程。对话 Agent 调用 `vimax_narrative_planning` 先写文本规划，此阶段不生成图像和视频；渲染工具 `vimax_render_video` 才创建真实的模型适配器，并在创意模式下进入 `Idea2VideoPipeline`。命令行 `main_idea2video.py` 则通过 YAML 直接进入完整管线，示例配置选用 OpenRouter 的聊天模型、Google 的图像及视频服务。只修改示例 YAML 无法覆盖网页入口。[网页消息](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/web/server.mjs#L96) · [Python 进程](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/web/server.mjs#L152) · [网页规划](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/agent_runtime/vimax_adapters.py#L143-L183) · [网页渲染](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/agent_runtime/vimax_adapters.py#L354-L370) · [命令行](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/main_idea2video.py#L21) · [示例配置](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/configs/idea2video.yaml#L1-L33)

下表追踪创意模式的一次新项目制作。已有文件可能命中缓存，具体分支取决于镜头和素材。首版以本机 Windows、RTX 4060 Laptop 8 GB 独显和 15.63 GiB 系统内存为验收基线。Wan2.2 已在这台机器上生成并复跑了可用的单镜头，文本、视觉评选和制图模型仍待本机实测。[第 2 步实测记录](benchmark/step2/8GB实测.md)

| 环节及代码入口 | 可以复用 | 外部调用及本地实现候选 |
| --- | --- | --- |
| 对话与需求澄清。[Agent 循环](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/agent_runtime/loop.py#L71) · [聊天客户端](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/agent_runtime/llm.py#L44-L52) · [模型工厂](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/agent_runtime/vimax_adapters.py#L562-L599) | 对话事件、会话记录、规划与渲染分离。 | 网页对话用 OpenAI 客户端，制作规划另建 LangChain 客户端，两处都检查密钥。均改接本机服务，由软件自动配置。文本候选 Qwen3-4B-Instruct-2507；聊天附图和看图工具需要本地视觉能力。长对话摘要也会调用对话模型。[图片送入对话](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/agent_runtime/image_tools.py#L54-L60) · [摘要调用](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/agent_runtime/context_compactor.py#L144) |
| 写故事、提角色、写分场剧本。[创意管线](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/pipelines/idea2video_pipeline.py#L236-L260) · [编剧](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/agents/screenwriter.py#L127-L164) · [提取角色](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/agents/character_extractor.py#L76-L87) | 故事与角色结构、提示模板及分场顺序。脚本输出为场景文本列表，每个元素是一场；渲染时逐场交给拆镜管线。 | 写故事、提角色和写剧本分别调用聊天模型。改走同一本地文本服务，验证中文输出和结构化解析。完整渲染在写分场脚本前会准备角色图。 |
| 拆场为镜头、拆解动作和建立机位关系。[规划顺序](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/pipelines/script2video_pipeline.py#L149-L170) · [分镜](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/agents/storyboard_artist.py#L203) · [逐镜解析](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/agents/storyboard_artist.py#L234) · [机位规划](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/agents/camera_image_generator.py#L147) | 分镜、首尾帧描述、可见人物、运动与声音描述，以及相邻机位的关系。 | 这些步骤还有文本模型调用。复用已有输入输出结构，改接本地文本模型；中文值与结构字段分别处理。 |
| 生成角色参考图。[三视图调用](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/agents/character_portraits_generator.py#L41-L86) · [创意模式落盘](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/pipelines/idea2video_pipeline.py#L164-L208) | 正面先生成，侧面和背面分别引用正面图；保存路径及描述供后续镜头使用。 | 上游调用图像服务。本地候选为 ComfyUI 加 Qwen-Image 文生图、Qwen-Image-Edit-2509 参考图编辑。适配器应同时接受无参考图与有参考图的调用。红杯等道具的版本和状态需要另接项目记录。 |
| 挑参考、编写首尾帧提示、生成并评选候选图。[参考选择](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/agents/reference_image_selector.py#L157-L219) · [候选生成与筛选](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/pipelines/script2video_pipeline.py#L586-L649) · [视觉评选](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/agents/best_image_selector.py#L135-L177) | 保留参考图对应关系、提示词、候选和最终选中结果。 | 参考图达 8 张先按描述做文本预筛；随后将筛出的图片与描述交给视觉模型。关键帧默认生成 2 个候选，多个有效候选由视觉模型看图评选，只有一个有效候选直接采用。将候选数设为 1 只跳过候选评选，参考图选择仍需本地化。候选为 Qwen3-VL-4B-Instruct 配合本地制图。[默认候选数](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/utils/image_selection.py#L5) · [单候选分支](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/pipelines/script2video_pipeline.py#L546-L550) |
| 跨机位取参考帧。[父镜依赖与转场](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/pipelines/script2video_pipeline.py#L363-L447) · [生成和抽帧](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/agents/camera_image_generator.py#L184-L233) | 复用父镜首帧和本地切镜、抽帧逻辑。 | 有父机位且未命中缓存时，还会调用视频服务生成辅助转场，随后本机用 PySceneDetect 和 FFmpeg 取帧。这次推理也要接本地视频后端并计入耗时。辅助视频单独保存，正式拼片只取镜头片段。 |
| 生成正式镜头。[输入与落盘](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/pipelines/script2video_pipeline.py#L509-L531) · [后端接口](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/tools/protocols.py#L15-L35) | 等待首帧；变化为中或大时再等尾帧。逐镜保存到 `shots/<镜号>/video.mp4`。 | 上游视频适配器可远程上传、轮询、下载结果。ComfyUI 与 Wan2.2-TI2V-5B 的单首帧工作流已在本机完成白猫转头镜头。接入 ViMax 时应记录实际传入的帧和控制方式。首尾引导的橙球未能连续滚动，双帧动作控制的可靠性仍待验证。[远程作业示例](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/tools/video_generator_openrouter_api.py#L77-L135) · [Google 适配器双帧时只送首帧](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/tools/video_generator_veo_google_api.py#L50-L69) |
| 合成场景、再合整片。[场内按镜拼片](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/pipelines/script2video_pipeline.py#L312-L329) · [按场合片](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/pipelines/idea2video_pipeline.py#L250-L278) · [本地编码](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/utils/video.py#L26-L44) | MoviePy/FFmpeg 在本地按镜号对应的分镜顺序生成各场 MP4，再按场顺序合成最终 `final_video.mp4`。此阶段无需推理服务。 | 复用本地读写及编码，增加可用区间、独立音轨和按版本重合成。上游将声音描述拼入视频提示词，不能据此判断成片已有门铃声。 |

### 接入时容易漏掉的地方

- **竖屏要贯穿首帧、评选和视频。** 上游首帧生成点指定 1600×900，多候选流程会淘汰竖图；正式镜头的调用也没有显式传入画幅、时长或帧率。把项目规格传到本地后端，并按镜头要求校验方向。[首帧尺寸](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/pipelines/script2video_pipeline.py#L433-L440) · [候选方向检查](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/pipelines/script2video_pipeline.py#L599-L607) · [视频默认画幅和时长](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/tools/video_generator_openrouter_api.py#L56-L67)
- **本地落盘和本地生成要分别核对。** 上游可把远端结果下载成 PNG、MP4，也可把网络响应包装为图片对象或字节。本地适配器应接本机推理服务并返回本地结果；后续 A2 仍须在断网环境实测。[图片保存](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/interfaces/image_output.py#L26-L61) · [视频保存](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/interfaces/video_output.py#L23-L42)
- **已有文件只证明上次生成过。** 镜头和成片文件存在就可能跳过生成或合片。定向重拍时需要以镜头版本选源，并让新剪辑引用新镜头，否则可能继续播放旧片。上游并发提出候选和镜头任务。第 2 步已验证本机逐次生成单镜，多个候选排队及文本、制图、视频模型之间的显存切换仍需集成实测。[片段缓存](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/pipelines/script2video_pipeline.py#L509-L517) · [镜头并发与成片缓存](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/pipelines/script2video_pipeline.py#L287-L324)

小说模式另有嵌入和重排序服务，创意和已有剧本两条首版入口无需为此增加下载或配置。[可选配置](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/configs/agent.example.yaml#L25-L36) · [小说模式工厂](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/agent_runtime/vimax_adapters.py#L608-L639)

## 复用与分发许可

| 实际组件或候选 | 后续使用条件 |
| --- | --- |
| ViMax 代码、提示模板和编排 | 固定提交采用 MIT。复制实质性源码时随附该版许可证全文，原署名为 `Copyright (c) 2025`。[固定版 LICENSE](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/LICENSE) |
| 本地推理程序 | llama.cpp 为 MIT，随分发保留许可与署名。ComfyUI 为 GPLv3，若随安装包分发其可执行版本或修改版，应按对应条款提供许可与对应源码。本项目通过本机接口调用它，届时按安装包实际包含的组件列清单。[llama.cpp 许可](https://github.com/ggml-org/llama.cpp/blob/master/LICENSE) · [ComfyUI 许可](https://github.com/Comfy-Org/ComfyUI/blob/master/LICENSE) |
| 文本、视觉、制图和视频权重 | 表列候选的官方模型卡标注 Apache-2.0。分发具体权重时锁定版本，附许可证、保留适用署名和 NOTICE，并标明所作修改。量化或打包版还要核对实际文件来源。Wan 视频权重已有本机单镜实测，其余表列权重仍待验证。[文本](https://huggingface.co/Qwen/Qwen3-4B-Instruct-2507) · [视觉](https://huggingface.co/Qwen/Qwen3-VL-4B-Instruct) · [文生图](https://huggingface.co/Qwen/Qwen-Image) · [参考图编辑](https://huggingface.co/Qwen/Qwen-Image-Edit-2509) · [视频](https://huggingface.co/Wan-AI/Wan2.2-TI2V-5B) |
| 本地合片及切镜 | 上游锁定 MoviePy 2.2.1（MIT）与 imageio-ffmpeg 0.6.0，采用 `libx264` 编码。Windows wheel 可能携带 FFmpeg；打包时检查实际二进制的 `-buildconf`。启用 libx264 的 FFmpeg 构建按 GPL 处理，附相应许可并提供对应源码；启用 nonfree 的构建不得再分发。若采用上游切镜路径，一并登记 PySceneDetect 的 BSD-3-Clause 许可。[MoviePy 版本](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/uv.lock#L758-L759) · [imageio-ffmpeg 版本](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/uv.lock#L550-L551) · [MoviePy 许可](https://github.com/Zulko/moviepy/blob/v2.2.1/LICENCE.txt) · [wheel 打包说明](https://github.com/imageio/imageio-ffmpeg#installation) · [FFmpeg 许可](https://ffmpeg.org/legal.html) · [PySceneDetect 许可](https://www.scenedetect.com/copyright/) |

**核验范围。** 已按本文命令在另一空目录重新取回源码，得到相同的完整提交号和源码树；另已核对调用分支及锁文件。第 1 步完成的是源码盘点。第 2 步已有本机 8 GB 的单镜证据。白猫向右转头的首轮与同种子复跑均通过，橙球连续滚动的 5 次尝试均未通过。全流程断网制作、四镜成片质量与定向重拍仍待验收。[白猫镜头与运行记录](benchmark/step2/runs/20261123-230501-384c35fc/report.json)

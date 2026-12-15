# ViMax 编剧和分镜提示模板

`prompts.json` 保存 HKUDS/ViMax 提交 `fd4b72e7731be6e5f88486206d25ea59849b0285` 中四个原始 Python 字符串常量的值，使用 UTF-8 JSON 储存。MIT 许可证附于 [LICENSE](LICENSE)。

| 上游模块 | 采用的常量 |
| --- | --- |
| [agents/screenwriter.py](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/agents/screenwriter.py#L73-L118) | `system_prompt_template_write_script_based_on_story`、`human_prompt_template_write_script_based_on_story` |
| [agents/storyboard_artist.py](https://github.com/HKUDS/ViMax/blob/fd4b72e7731be6e5f88486206d25ea59849b0285/agents/storyboard_artist.py#L15-L71) | `system_prompt_template_design_storyboard`、`human_prompt_template_design_storyboard` |

VIDEOENGINE 在用户确认后用编剧模板生成分场剧本，并将已确认的镜头关联到场次。随后逐镜规划。本地模型根据该镜的开头和静态条件写首帧，再用 ViMax 分镜模板、该镜的确认描述和动作条件写标题与运动提示。镜头画幅和排除项另行传给视频工作流。本地适配使用 llama.cpp 的 JSON Schema 约束，对话、镜头作用范围和推理服务代码由 VIDEOENGINE 提供。

# Penhin Code

Penhin Code 是一个终端编程助手。你可以用自然语言让它解释项目、修改代码、运行测试，或同时处理多项任务。

## 快速开始

需要 Python 3.11+ 和 Git。进入项目目录，用 [uv](https://docs.astral.sh/uv/getting-started/installation/) 直接启动。

```sh
uvx --from penhin-code penhin
```

也可以在虚拟环境中运行 `python -m pip install penhin-code`，以后用 `penhin` 启动。

首次使用时，输入 `/login` 登录或填写 API 密钥，按提示选择模型。你可以从这个问题开始。

> 帮我找出这个项目的测试入口，告诉我改动登录功能后应该跑哪些测试。

## 常用操作

| 想做什么 | 输入 |
| --- | --- |
| 切换到中文界面 | `/settings language zh` |
| 更换模型 | `/model` |
| 启用规划模式 | `/plan` |
| 同时安排多项任务，重开项目后接着做 | `/mode coordinator` |
| 调整界面配色和工具权限 | `/settings` |
| 查看全部命令 | `/help` |

默认情况下，修改文件和执行命令前会请你确认。按 Esc 可以中断任务，已经写入的改动会保留。

恢复会话、设置权限和选择 Shell 的方法见[使用指南](docs/usage.md)。

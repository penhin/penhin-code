# Penhin Code

Penhin Code 是一个终端编程助手，可以解释项目、修改代码、运行测试，也可以协调多项任务。

## 快速开始

需要 Python 3.11+ 和 Git。在项目目录用 [uv](https://docs.astral.sh/uv/getting-started/installation/) 直接启动。

```sh
uvx --from penhin-code penhin
```

也可以在虚拟环境中运行 `python -m pip install penhin-code`，以后用 `penhin` 启动。

首次使用时，输入 `/login` 登录或填写 API 密钥，按提示选择模型。可以从这个问题开始。

> 帮我找到登录功能的入口，并说明改动后应该跑哪些测试。

## 常用操作

| 想做什么 | 输入 |
| --- | --- |
| 先讨论计划再动手 | `/plan` |
| 同时安排多项任务 | `/mode coordinator` |
| 更换模型 | `/model` |
| 查看当前状态和可用命令 | `/status`、`/help` |

任务运行中，按 Enter 补充当前要求，按 Alt+Enter 排入下一个任务。默认情况下，修改文件和执行命令前会请你确认。按 Esc 可以中断任务，已经写入的改动会保留。

切换中文、设置权限和恢复会话见[使用指南](docs/usage.md)。

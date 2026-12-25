# Penhin Code

Penhin Code 是一个轻量的终端编程助手。在项目目录里直接说出需求，让它读代码、修改文件、用项目自己的方式验证结果。

## 快速开始

需要 Python 3.11+ 和 Git。进入要处理的项目，用 [uv](https://docs.astral.sh/uv/getting-started/installation/) 启动。

```sh
uvx --from penhin-code penhin
```

也可以在虚拟环境里运行 `python -m pip install penhin-code`，以后用 `penhin` 启动。

首次使用时，输入 `/login` 登录或填写 API 密钥，按提示选择模型。在默认的 Solo 模式下，可以先了解项目，再接着提出修改。

> 找到订单导出的入口，解释文件名是怎么决定的。先别改文件。

> 导出 CSV 时，姓名里的逗号会把一列拆成两列。请修好这个问题，保留列顺序，用 `Doe, Jane` 验证。

## 常用操作

| 想做什么 | 操作 |
| --- | --- |
| 先讨论方案再动手 | `/plan` |
| 更换模型 | `/model` |
| 查看当前状态和可用命令 | `/status`、`/help` |
| 中断任务 | Esc，已写入的改动会保留 |

命令直接在本机执行。请在确认前检查命令、路径和文件差异。

切换中文、调整审批、恢复会话和安排多项任务见[使用指南](docs/usage.md)。

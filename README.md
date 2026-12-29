# Penhin Code

Penhin Code 是一个轻量的编程助手。打开项目，直接说出需求，让它读代码、修改文件、用项目自己的方式验证结果。

## 快速开始

### 桌面版

桌面版首次发布后，可按系统下载 x64 版本。安装版支持在应用内更新，便携版需要手动升级。

| 系统 | 安装版 | 便携版 |
| --- | --- | --- |
| Windows，需 WebView2 | [安装程序](https://github.com/penhin/penhin-code/releases/download/desktop-latest/Penhin-Code-Setup-x64.exe) | [ZIP](https://github.com/penhin/penhin-code/releases/download/desktop-latest/Penhin-Code-Portable-x64.zip) |
| Linux，面向 Ubuntu 24.04、Debian 13 及更新版本 | [DEB](https://github.com/penhin/penhin-code/releases/download/desktop-latest/Penhin-Code-Linux-x64.deb) | [tar.gz](https://github.com/penhin/penhin-code/releases/download/desktop-latest/Penhin-Code-Linux-x64.tar.gz) |

[安装并打开桌面版](docs/usage.md#桌面客户端开发预览)，在「设置 → 模型」登录并选择模型。任务运行时，直接输入新要求并点「补充」，还没送达的消息可以取回。新版就绪后，点击侧栏底部的更新图标即可安装并重启。

### 终端版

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
| 查看快捷键、保留草稿临时执行命令 | 空框按 `?`、Alt+/ |
| 修改或取消待发消息 | 空框按 ↑ 取回最近一条，`/queue` 选择取消 |
| 中断任务 | Esc，已写入的改动会保留 |

命令直接在本机执行。请在确认前检查命令、路径和文件差异。

切换中文、调整审批、恢复会话和安排多项任务见[使用指南](docs/usage.md)。

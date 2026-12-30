# Penhin Code

Penhin Code 是一个在本地项目中工作的编程助手。你可以让它解释代码、修改文件，并用项目已有的脚本或样例验证结果。

## 快速开始

### 终端版

需要 Python 3.11 以上版本和 Git。在项目目录中用 [uv](https://docs.astral.sh/uv/getting-started/installation/) 启动。

```sh
uvx --from penhin-code penhin
```

也可以在虚拟环境里运行 `python -m pip install penhin-code`，之后用 `penhin` 启动。

首次使用时，输入 `/login` 登录或填写 API 密钥，再用 `/model` 选择模型。

### 桌面版

在 [GitHub Releases](https://github.com/penhin/penhin-code/releases) 查找 Windows 或 Linux 桌面包。若没有适用的安装包，可以使用终端版。按[桌面安装说明](docs/usage.md#桌面客户端)打开程序，在「设置 → 模型」登录并选择模型，然后打开项目文件夹。

## 常用操作

可以先了解项目，再在同一会话中提出修改。

> 找到订单导出的入口，解释文件名是怎么决定的。先别改文件。

> 导出 CSV 时，姓名里的逗号会把一列拆成两列。请修好这个问题，保留列顺序，用 `Doe, Jane` 验证。

| 目的 | 操作 |
| --- | --- |
| 先讨论方案 | `/plan` |
| 更换模型 | `/model` |
| 查看会话状态或可用命令 | `/status`、`/help` |
| 暂停当前任务 | Esc，已写入的改动会保留 |

命令直接在本机执行。确认前请检查命令、路径和文件差异。调整权限、恢复会话和管理协作任务见[使用指南](docs/usage.md)。

# Penhin Code 开发指南

Penhin Code 是 [Penhin](https://github.com/penhin/penhin) 的终端编程应用。内核负责模型调用、会话持久化、执行恢复和插件生命周期。本仓库负责工作区工具、权限、协作调度与终端交互。日常操作见[使用指南](usage.md)，术语见 [CONTEXT.md](../CONTEXT.md)。

## 从源码运行

需要 Python 3.11+ 和 Git。在仓库根目录运行以下命令。

```sh
uv sync --extra dev
uv run penhin
uv run python -m pytest -q
```

也可以激活虚拟环境后用 pip 安装。后文的 `python` 指该环境的解释器。

```sh
python -m pip install --config-settings editable_mode=strict -e ".[dev]"
penhin --help
python -m pytest -q
```

发行包名为 `penhin-code`，导入名为 `penhin_code`。`src/` 的映射和依赖范围见 [pyproject.toml](../pyproject.toml)。IDE 请选择项目的 `.venv`。新增、移动或删除 Python 文件后，执行 `uv sync --extra dev --reinstall-package penhin-code` 或重跑上面的 pip 安装命令，刷新 `build/__editable__.*` 下的源码链接。

需要同时修改内核时，可在同一虚拟环境执行 `python -m pip install -e "../penhin[providers,keyring]" -e ".[dev]"`。联调期间直接使用虚拟环境的解释器，或用 `uv run --no-sync` 保留本地依赖。

## 修改位置与测试

从仓库根目录运行 `python -m pytest -q`，在末尾加表中的路径即可单独验证一组行为。

| 行为 | 代码入口 | 测试路径 |
| --- | --- | --- |
| 单会话执行、上下文、执行报告 | [agent/](../src/agent/) 下的 `session.py`、`context.py`、`report.py` | `tests/agent` |
| 多会话调度、项目记忆、依赖和工作树 | [coordinator/](../src/coordinator/) 下的 `scheduler.py`、`project.py`、`tasks.py`、`worktree.py` | `tests/coordinator` |
| 终端启动、命令和展示 | [cli/](../src/cli/) 下的 `main.py`、`commands.py`、`ui.py` | `tests/cli` |
| 文件、Shell、进程、输出和工作区占用 | [tools/](../src/tools/) | `tests/tools` |
| 模型、配置、认证、权限、增强模块和 JSON 入口 | [src/](../src/) 根层模块 | `tests/` 根层的对应测试文件 |
| 评测执行与评分 | [评测指南](../evals/README.md) | `tests/evals` |

日常测试支持浅克隆。修改历史评测时，另在含有固定提交 `2526844` 的仓库中运行 `python -m pytest -q -m history tests/evals`。CI 将这些用例放在单独的 Linux 任务中。

共用的离线模型和工具结果辅助函数在 [tests/helpers.py](../tests/helpers.py)，终端模拟在 [tests/terminal.py](../tests/terminal.py)。涉及发布包或目录调整时，先运行 `python -m pytest -q tests/test_package_boundaries.py` 检查包配置和依赖方向。

## 容易出错的地方

- **工具列表**由 [Session](../src/agent/session.py) 根据会话状态生成。[上下文模块](../src/agent/context.py) 按可用工具补充角色和交接规则。参数和返回值写在工具说明里，审批、任务范围和快照由宿主校验。设计依据和请求大小见 [Pi 对照记录](2026-12-24-pi-bash.md#penhin-code-调整后的请求)。
- **会话恢复**由 `Session` 统一处理。终端和 [JSON 入口](../src/core_host.py) 使用会话操作和快照。外部写入可能已生效但结果未知时，先核对实际状态，避免重复执行。
- **运行中补充要求**由终端为一次前台任务创建 `Steering`，跨审批和澄清沿用。`_SteerableAgent` 在工具结果整批提交后、下一次模型请求前保存用户消息。纯文本回复期间收到补充时，继续使用原任务的审批记录和轮次上限。Penhin 0.1.2 尚未公开这一写入时机，`_model_turn` 和 `_acommit` 的依赖集中在这个子类。内核提供运行中追加用户消息的公开接口后，用该接口替换子类。升级内核时运行 [终端队列](../tests/cli/test_prompt_queue.py) 和 [会话测试](../tests/agent/test_runner.py)。
- **上下文精简**在普通模型请求和历史摘要中共用同一套工具结果处理。目录列表只显示一次，编辑完成后只返回新快照。命令的 `stdout`、`stderr` 和 `returncode` 在 `value` 里。测试应分别检查模型请求和原始会话记录。
- **文件续读**将 `next_offset` 原样传给下一次 `read` 的 `offset`，同时传回 `snapshot_id`。普通行用整数行号，超长行内部用 `"行:列"`，行、列从 1 开始，列按 Unicode 码点计算。续段不重复行号。目录仍按条目翻页，`output:` 日志仍按 UTF-8 字节翻页。显式传入的 `limit` 必须大于零。
- **任务交接**由调度器核对负责人、声明的文件和最后一次编辑后的校验结果。测试同时检查失败时下游保持等待、无关工作能继续、重启后原负责人修正并只放行一次。
- **工具审批**由 [permissions.py](../src/permissions.py) 决策，具体工具负责校验和预览。命令验收应检查真实退出码，避免用 `pytest | tail` 掩盖失败。
- **扩展**通过 `penhin.plugins` 入口点发现。安装目录、启停和宿主资源由 [modules.py](../src/modules.py) 管理。终端插件命令使用 `/插件名:命令名`。需要草稿或设备的命令只在具备相应资源的入口启用。插件外部写入结果未知时可抛出 `penhin.ToolOutcomeUnknown`。

## 验证与发布

```sh
uv run python -m pytest -q
uv run python -m compileall -q src evals
uv build
```

[测试工作流](../.github/workflows/test.yml)在 Linux、Windows 和 macOS 上运行测试并从仓库外检查已安装的 wheel。联调内核候选包时，可用下列命令验证两份制品，路径替换为实际构建产物。

```sh
python tests/wheel_smoke.py --core-wheel /path/to/penhin-0.1.2-py3-none-any.whl --host-wheel dist/penhin_code-0.1.2-py3-none-any.whl
```

发布前同步 [项目版本](../pyproject.toml) 和 [CHANGELOG](../CHANGELOG.md)。手动运行[发布工作流](../.github/workflows/publish.yml)可在分支上验证构建。推送与版本匹配的 `v<版本>` 标签会触发 PyPI 发布和 GitHub Release。

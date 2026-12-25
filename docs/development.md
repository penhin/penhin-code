# Penhin Code 开发指南

日常任务以 Solo 和默认权限为起点。用户说清目标和约束，助手自行查项目、动手、验证、说明结果。遇到能自行修正的错误就继续，缺少会改变结果的决定时再提问。工具授权单独处理。

[从源码运行](#从源码运行) · [选择测试](#按改动选择验证) · [发布](#验证与发布) · [使用指南](usage.md) · [术语](../CONTEXT.md)

## 先判断改动放在哪里

以「CSV 姓名里的逗号会把一列拆成两列」为例。有的项目有现成测试，有的只有导出脚本和几份样例。两者都能通过读回文件来核对结果。

| 责任 | 在这个例子里 |
| --- | --- |
| 项目提供约定 | 说明、脚本或 CI 给出导出入口、格式和必要检查。反复需要交代的约定可写入项目的 `AGENTS.md` |
| 模型选择做法 | 复现问题，定位实现，保护已有改动。修改后用相关检查或样例核对列数和字段值，说明结果和遗漏 |
| 宿主执行并记录 | 提供文件读取、差异预览、快照校验和命令执行。落实权限，保留退出码、输出、失败和中断记录 |
| 开发者独立验收 | 从真实入口读回导出文件，再换一个包含引号的姓名。核对文件差异和用户实际收到的答复 |

**宿主不按语言、框架或题目推荐命令、豁免审批或判定成功。** 即使命令以 0 退出，也可能只打印了帮助。项目要求的检查可以显式登记为协作交接条件。针对具体题目的判分逻辑留在 `evals/`。

## 改进默认体验

按[评测指南](../evals/README.md#用真实任务改进助手)复现用户需要接手的那一步。宿主丢了错误输出，就修工具结果。项目命令缺少说明，就补项目文档。模型拿到证据仍判断失误，先换个任务验证，再考虑改工具说明或任务指引。

新增常驻提示、工具、依赖、模型请求或审批前，先试试能否删掉重复信息、复用现有工具或按需启用。例如，列目录可以直接用 `read`。已知且可一起批准或拒绝的独立修改，可以一次 `edit` 展示全部差异。需要先看执行结果才能决定的操作分开做。

用原任务和变体复验。先核对交付和权限边界，再比较用户纠偏、确认次数、耗时和模型用量。简单任务应能在不开启规划、协作、智能审批或插件的情况下完成。

## 从源码运行

在仓库根目录使用 Python 3.11+ 和 Git。以下命令用于开发 Penhin Code 本身。

```sh
uv sync --extra dev
uv run penhin
```

也可以在已激活的虚拟环境里安装。下文的 `python` 指项目环境的解释器，使用 uv 时可在命令前加 `uv run`。

```sh
python -m pip install --config-settings editable_mode=strict -e ".[dev]"
penhin --help
```

[pyproject.toml](../pyproject.toml) 把 `src/` 映射为 `penhin_code`。新增、移动或删除 Python 文件后，用 `uv sync --extra dev --reinstall-package penhin-code` 或重跑 pip 安装来刷新源码链接。

[Penhin 内核](https://github.com/penhin/penhin)管理模型调用、会话持久化、执行恢复和插件生命周期。联调本地内核时，在虚拟环境运行 `python -m pip install -e "../penhin[providers,keyring]" -e ".[dev]"`，随后直接使用该解释器或 `uv run --no-sync`。

## 按改动选择验证

先运行相关测试，例如 `python -m pytest -q tests/tools`。跨模块改动再扩大范围。离线模型和终端模拟分别见 [helpers.py](../tests/helpers.py) 和 [terminal.py](../tests/terminal.py)。

| 改动 | 代码入口 | 测试路径 |
| --- | --- | --- |
| 会话、上下文、执行报告 | [agent/](../src/agent/) | `tests/agent` |
| 文件、命令、输出和审批 | [tools/](../src/tools/)、[permissions.py](../src/permissions.py) | `tests/tools`、`tests/test_permissions.py` |
| 交互、指令、展示 | [cli/](../src/cli/) | `tests/cli` |
| 协作、记忆、工作树 | [coordinator/](../src/coordinator/) | `tests/coordinator` |
| 模型、配置、认证、插件和 JSON 入口 | [src/](../src/) 根层模块 | [tests/](../tests/) 根层的对应文件 |
| 评测执行和评分 | [evals/](../evals/README.md) | `tests/evals` |

日常测试支持浅克隆。涉及固定历史快照时，在包含 `2526844` 的仓库另跑 `python -m pytest -q -m history tests/evals`。调整包或依赖方向时检查 [test_package_boundaries.py](../tests/test_package_boundaries.py)。

### 容易遗漏的边界

- **精简上下文**时，分别检查模型请求和原始会话记录。[Session](../src/agent/session.py) 按角色和状态提供工具，[context.py](../src/agent/context.py) 构造请求。恢复会话前先核实结果未知的外部写入。
- **续读文件**时，沿用 `snapshot_id`，把 `next_offset` 原样传给 `offset`。普通文本按行，超长行用从 1 开始的「行:列」，列按 Unicode 码点计算。目录按条目，`output:` 日志按 UTF-8 字节。
- **命令授权**绑定工作区、工具指纹和执行参数。简单命令链只保存待确认项，仍将整条原文交给 Shell。人工通过后重做预检，同一调用免去二次模型审核。允许从执行失败中恢复，尊重用户在本轮的拒绝。
- **智能审批**参照 [Claude Code 的客户端判断顺序](https://code.claude.com/docs/en/permission-modes#how-auto-mode-evaluates-actions)。用 [会话测试](../tests/tools/test_auto_review.py) 分别核对本地放行、整批审核、用户决定和实际落盘。只读测试要把同一种操作放进不同管道和条件分支，再加入写入、执行或不确定的步骤。模拟模型能验证请求次数和内容，不能衡量线上误判率。
- **任务交接**前的校验要覆盖最后一次修改。验证失败时下游等待，独立任务继续。检查原负责人重启后能否修正并只放行一次。
- **扩展**通过 `penhin.plugins` 入口点发现，由 [modules.py](../src/modules.py) 管理启停和宿主资源。只在具备所需资源的入口提供命令。插件外部写入结果未知时可抛出 `penhin.ToolOutcomeUnknown`。

### 升级 Penhin 内核

当前对 Penhin 0.1.2 的两处适配依赖内部接口。内核提供对应公开能力后可移除。

| 适配 | 依赖和替换条件 | 复验 |
| --- | --- | --- |
| [`_SteerableAgent`](../src/agent/session.py) | 借助 `_model_turn` 和 `_acommit` 在整批工具结果提交后、下次请求前追加用户消息。公开接口需保留本轮审批和轮次上限 | [队列](../tests/cli/test_prompt_queue.py)、[会话](../tests/agent/test_runner.py) |
| [`ReviewProvider`](../src/models.py) | 借助 `_borrow_provider` 复用认证和连接。待单次生成支持单独设置推理强度并回传用量后替换。审核用量与主对话分开 | [智能审批](../tests/tools/test_auto_review.py) |

## 验证与发布

```sh
uv run python -m pytest -q
uv run python -m compileall -q src evals
uv build
```

[CI](../.github/workflows/test.yml) 在 Linux、Windows 和 macOS 上运行测试并从仓库外检查已安装的 wheel。联调两份制品时，用实际路径运行 `python tests/wheel_smoke.py --core-wheel CORE_WHEEL --host-wheel HOST_WHEEL`。

同步[版本](../pyproject.toml)和 [CHANGELOG](../CHANGELOG.md)。手动运行[发布工作流](../.github/workflows/publish.yml)可验证构建。推送匹配的 `v<版本>` 标签会触发 PyPI 发布和 GitHub Release。

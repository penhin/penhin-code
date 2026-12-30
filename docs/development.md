# Penhin Code 开发指南

日常任务以 Solo 和默认权限为起点。用户说清目标和约束，助手自行查项目、动手、验证、说明结果。遇到能自行修正的错误就继续，缺少会改变结果的决定时再提问。工具授权单独处理。

[从源码运行](#从源码运行) · [选择测试](#按改动选择验证) · [发布](#验证与发布) · [使用指南](usage.md) · [术语](../CONTEXT.md)

## 先判断改动放在哪里

桌面端、CLI 和 JSON 入口各自处理交互，使用宿主的公开接口读取会话、答复请求和执行任务。共用逻辑放在负责该行为的宿主模块。职责划分和状态约定见[架构决策 0001](adr/0001-client-boundaries.md)。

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

### 运行桌面客户端

[桌面端](../clients/desktop/)使用 Rust 和 Tauri 2，界面资源随 Cargo 构建嵌入。先完成上面的 Python 环境安装，再准备稳定版 Rust 和系统 WebView。要在开发环境验证英文拼写，使用 `uv sync --extra dev --extra spell` 或另装 `pyspellchecker`。Windows 使用 MSVC 工具链和 WebView2 Runtime。Ubuntu 24.04 需要 `build-essential`、`pkg-config`、`libgtk-3-dev`、`libwebkit2gtk-4.1-dev` 和 `librsvg2-dev`。

Linux 或 WSL 下可先用 `pkg-config --modversion atk gtk+-3.0 webkit2gtk-4.1` 检查开发库。缺少开发库时，已有 Playwright 与 Chromium 的环境仍可运行[离线界面预览](../clients/desktop/DESIGN.md#验收)，无需启动 Tauri 或连接模型。

在仓库根目录运行以下命令。省略末尾的 `-- .` 可以在窗口中选择项目。

```sh
uv run --no-sync cargo run --locked --manifest-path clients/desktop/Cargo.toml -- .
```

Rust 按工作区的规范路径管理 Python 子进程，每个工作区有独立的请求编号和控制管道。子进程从标准输入读取指定长度的[宿主适配器](../clients/desktop/host.py)，再通过 JSON 行交换请求和事件。启动器依次查找 `PENHIN_PYTHON` 指定的绝对路径、包内的 `runtime/python.exe`（Windows）或 `runtime/bin/python3`（Linux）、已激活的虚拟环境和系统的 `python3`（Windows 用 `python.exe`）。单独使用 Cargo 生成的二进制文件需要另行安装当前源码的 Python 环境。带解释器的安装版和便携版见 [桌面打包指南](../clients/desktop/packaging/README.md)。

使用 `PENHIN_PYTHON` 时，解释器里的 Penhin Code 需要与桌面脚本同步更新。Code 正式版 `v0.1.2` 还没有桌面历史接口，启动时会提示升级。缺少共享连接选择或 Solo 打开接口时，工作区请求也会提示升级。旧宿主缺少历史查询接口时，关联任务的补丁显示不可用。更新无需迁移会话或统计库。

新增操作先核对[跨端能力矩阵](adr/0003-client-parity.md)和[桌面组件规范](../clients/desktop/DESIGN.md)。把可从两个入口触发的行为放在 Code 的公开接口，分别接入命令和桌面请求。先按用户任务确定共享范围。终端专用参数和自动化协议保留各自的验收。桌面既有快捷输入、当前可见操作和后端授权分别测试。Python、Rust 和 WebView 共用[对话事件样例](../clients/desktop/tests/chat-protocol.json)和[操作样例](../clients/desktop/tests/session-actions.json)。Rust 按操作解析字段，Python 复验取值和组合，宿主在执行前核实工作区、会话身份和检查点。单次请求需要唯一终帧和子进程正常退出。常驻请求的终帧绑定工作区、作业编号和原会话。已有会话断流时，界面先重读检查点。重读失败就保留草稿，等待用户刷新，禁止自动重放审批或命令。

交互终端和桌面分别经 `cli/main.py` 和 `InteractiveWorkspace` 进入 [open_interactive](../src/application.py)。Rust 声明 `runtime`，Python 声明 `workspace_runtime` 时，桌面才启用 [live 契约](../clients/desktop/tests/live.json)。一个工作区的常驻进程串行处理 `{job, command}`，控制流为 `{job, control}`，返回 `{job, event}`。会话消息复用旧操作校验。每份控制管道随操作结束失效，EOF 释放调度器、模型和插件。常驻进程保留协调会话与最近一个 Solo，会话授权仍由 ApprovalFlow 按真实调用决定。进程内建议和许可不写入 WebView 存储。

成员由同一 `Coordinator` 分派、暂停和恢复。审批与提问使用成员自己的请求 ID。恢复中断另核对调用和修订号。`process_reports` 统一判断、消费与合并汇报，界面只在当前协调会话空闲时请求下一批。状态、旁问、拼写和补全是独立查询。命令预览票据只允许在原进程消费一次，`run_confirmed_command` 在 Session 写锁内重复检查限制和检查点。插件命令另绑定发布时的注册 ID，录音只对本次显式授权开放。

工作区列表的 `capabilities` 按实际加载的 Code 包声明可用操作。外置旧包缺少能力时不显示相应入口，本地命令也不会改发给模型。每个工作区至多一个常规请求和一个独立查询。旁问使用自己的连接和对话快照，不能通过其管道控制前台任务。会话分支、恢复、压缩和中断核实提交 `expected_revision`。恢复历史使用 `rewind`，保留旧的 `restore` 取消归档。项目专属输入用 `release_input` 解除，版本查询只走偏好接口的 `release`。

桌面端和 CLI 共用 `Session.steering`。收到 `can_steer` 为真的会话事件后，Rust 按任务编号和会话 ID 把 `steer`、`recall` 转到当前子进程。旧宿主仍支持停止。管道写入成功只表示已发出，`steering` 事件确认内核已保存这批输入，`recalled` 只确认成功取回的消息。补充不能答复提问或授予权限。遇到等待时，宿主返回尚未提交的消息编号，界面只在用户明确答复同一请求时带回对应文字。

显式排入下一轮的文本由各入口暂存。两端通过 `Steering.disposition` 判断任务结束后的去向。桌面请求声明 `queue: true` 才会收到 `queue.action` 与 `queue.revision`。只有 `follow_up` 允许发起下一轮，请求必须带原会话和已确认的版本。`reply` 只允许普通补充随原请求的显式答复送达。取消、版本冲突、断线或缺少确认时保留原会话草稿。

Solo 任务报告记录补充的顺序、编号和内容摘要，正文只随会话保存。重开时按任务关联和原始用户消息顺序核对摘要，再把补充投影到该轮的步骤之间。旧报告或证据不完整时保留独立消息。

预估请求仍在模型预算内时，自动压缩会把正在处理的 Solo 请求和补充一起保留。超出预算时沿用内核的保留范围，允许摘要覆盖较早的要求。自动审核按压缩后有效的任务起点读取可见要求，避免旧的消息计数截断补充。

文件工具在预检时生成 `preview_stats`，随待审批请求保存文件数和增删行数。桌面只转发与目标数量相符的有效统计。旧请求仍可从原预览标题读取统计，无法识别的内容按原文显示。批准后照常执行快照校验。

Solo 新任务在已有的会话检查点保存起始消息位置和报告编号。审批、答复和继续执行沿用同一个编号。压缩时只保留能对应到原请求的关联。读取历史通过 `Conversation` 和 `CodingReport` 核对会话、报告和工具调用编号。桌面端按轮显示执行状态、净变化和命令退出码，文件工具的累计编辑量单独展示。旧记录无法可靠对应时保留未知状态，不按消息标题、文件时间或当前工作树补算。原始命令参数、文件摘要和命令输出不进入步骤历史。

历史列表与重开共用[宿主历史查询](../src/agent/history.py)。终端和 JSON 保留唯一前缀和自定义会话目录。桌面按默认目录和完整 ID 打开 Solo 或当前项目的协调会话，由宿主检查工作区，内核核对本地目录与检查点。归档可读，历史补丁只查未归档的会话。读取不会取得执行权。改名、归档和计划等元数据修改与同会话执行共用写锁，过期答复或待办期间误发的新任务不会改写上一轮的报告。

桌面端在首轮请求落盘后用独立的 `generate_title` 请求调用 `Session.generate_title`。每个工作区最多同时运行一个标题请求。它不占用主会话或旁问通道，关闭窗口会回收进程。标题保存在会话目录的 `.title`，与可见首条请求绑定，由 `Conversation` 统一读取，手动名称优先。发布前重查身份和来源，写入不推进对话修订号。归档删除与标题发布共用独立文件锁。Solo 报告的可选 `elapsed_ms` 按实际执行区间累计，旧报告缺失时只展示步骤数。

桌面审阅用独立的只读请求调用 [review.py](../clients/desktop/review.py)，不占用对话任务或加载项目 `.env`。关联任务在结束扫描时只为变化文件补记最终摘要。`Conversation.task_versions` 按会话、可见请求、报告编号和路径核对，摘要留在宿主内。当前 Git 按工作区目录限制路径，最多列出 1000 个文件，按选中的文件读取差异。每侧限 256 KiB、4096 行、每行 8192 字符。二进制、链接或无法核实的历史版本不返回补丁。

设置中的模型和权限通过独立的宿主请求读写用户配置，不加载工作区的 `.env`。桌面偏好保存在 WebView 的本地存储中。页面插画由 [art.js](../clients/desktop/ui/art.js) 绘制。服务商图标取自 [Lobe Icons](https://github.com/lobehub/lobe-icons) 的 `@lobehub/icons-static-svg` 1.107.0，更新时保留[许可文件](../clients/desktop/ui/providers/LICENSE.txt)。

以下验证不需要图形环境或模型凭据。修改界面时，另在临时工作区验证发送、审批、暂停和重开会话。验证设置写入时使用独立的用户目录，避免覆盖日常使用的权限和凭据。

```sh
uv run --no-sync cargo test --locked --manifest-path clients/desktop/Cargo.toml --no-default-features --lib
uv run --no-sync python -m pytest -q clients/desktop/tests
node --test clients/desktop/tests/*.test.cjs
```

界面测试可在能加载 Playwright 和 Chromium 的 Node.js 环境中运行 `node clients/desktop/tests/workspace.browser.cjs` 和 `node clients/desktop/tests/models.browser.cjs`。前者验证并行对话、审批、重试、归档、附件和应用内更新。后者验证不同工作区的模型、推理强度、订阅和余额。两者均使用模拟宿主。Markdown 渲染使用随包分发的 Marked 和 highlight.js，更新时同步维护[版本和许可](../clients/desktop/ui/vendor/LICENSE.txt)。桌面负责文件选择与预览。Code [attachments](../src/agent/attachments.py) 校验图片格式、大小和归属，分支前复制引用的附件，再整体发布新会话。两个入口通过 `ModelClient.project_user_images` 解析附件引用，内核把 `InputImage` 编成对应服务商的请求。检查点只记录文本和附件引用。文本预算不含图片成本。

同一 Playwright 环境下可运行完整桌面回归。请激活项目虚拟环境，让子进程也能找到 `python`。

```sh
python -m pytest -q tests/test_package_boundaries.py tests/test_session_actions.py clients/desktop/tests
export PENHIN_PYTHON="$(command -v python)"
cargo test --locked --manifest-path clients/desktop/Cargo.toml --no-default-features --lib -- --include-ignored
for suite in workspace models review actions frame design reading titles runtime hints features enhancements; do
  node "clients/desktop/tests/$suite.browser.cjs" || exit 1
done
```

Rust 的 `embedded` 测试使用实际嵌入脚本和隔离的离线模型。`runtime` 从编辑器驱动常驻 Python、真实存储和调度器，验证分派、成员问答、审批落盘、汇报、会话授权、撤回与重开。`hints` 和 `features` 验证输入补全、拼写、功能开关和按 Tab 采纳输入预测。`enhancements` 验证草稿、插件与录音生命周期。可选字典和设备未就绪时不能声称实机通过。

`review` 和 `actions` 用临时 Git 工作区、离线模型和真实 Python 宿主，模拟 Tauri 桥接和系统操作。`actions` 覆盖规划、旁问、历史、草稿、项目设置和恢复后重读。`frame` 和 `design` 检查窗口、布局、主题、动效和键盘路径。可将 `REVIEW_SHOTS`、`ACTION_SHOTS`、`FRAME_SHOTS`、`DESIGN_SHOTS` 指向本地截图目录。测试不使用真实账号。

Windows 和 Linux 桌面包使用同一份 PyPI 内核 wheel。打包检查验证模型、额度与本机统计。

### 账户额度与本机统计

桌面通过独立请求查询用量。[编程宿主](../src/account_usage.py)复用[连接选择](../src/models.py)的有效端点和认证范围。没有工作区时只加载用户配置。查询使用 Penhin 的 `AuthResolver.resolve`，`AuthService.resolve` 会在令牌临近到期时触发续签。桌面决定何时刷新、缓存多久、如何呈现不可用状态。CLI、JSON 和 Worker 的模型连接不触发额度查询。

DeepSeek 使用[余额接口](https://api-docs.deepseek.com/zh-cn/api/get-user-balance/)，Codex 采用[官方客户端的只读查询](https://github.com/openai/codex/blob/main/codex-rs/backend-client/src/client/rate_limit_resets.rs)和[响应头](https://github.com/openai/codex/blob/main/codex-rs/codex-api/src/rate_limits.rs)。查询不续签登录，不向自定义网关发送认证信息。[订阅观察](../src/account_usage.py)从已有响应读取额度，不额外请求模型。升级 SDK 时复测 Codex、Anthropic 的 200 和 429，以及观察失败时的聊天流。

Penhin 的 `providers.query_account_usage` 接收已解析的认证和明确端点，负责官方地址、协议和金额或窗口归一化。`ModelClient.watch_account_usage` 观察已有响应，跟随 OAuth 连接轮换，观察失败不影响聊天。Code 决定选用哪个账号，保留桌面 `kind/status/balances/windows/credits` 字段。账户额度和单次调用的 `LLMUsage` 分开处理，额度不写入检查点。

桌面端通过 `model_usage` 和 `review_usage` 事件记录新增调用。[本地统计](../src/usage_history.py)按本机日期、工作区路径哈希、服务商和模型聚合到 `~/.penhin/desktop-usage.sqlite3`。读写时清理最近 30 天以外的数据，写入失败不影响对话。`usage_history` 只查询本地统计，不加载项目环境或查询服务商。打包检查会用临时账号目录验证嵌入式 Python 的 SQLite 读写。

桌面宿主通过 Penhin 的 `provider_display_name` 补充服务商名称。页面用服务商 ID 和模型 ID 汇总，只在出现同名模型时补充显示服务商。旧记录缺少服务商时仍按模型汇总。

### 桌面交付

Windows 和 Linux 桌面版共用 `desktop-vX.Y.Z` 标签。推送前同步桌面端 Cargo 版本和锁文件，按[桌面发布指南](../clients/desktop/packaging/README.md#发布桌面版)核对签名和升级流程。手动运行 Desktop 工作流只生成双平台预览包。

## 按改动选择验证

先运行相关测试，例如 `python -m pytest -q tests/tools`。跨模块改动再扩大范围。离线模型和终端模拟分别见 [helpers.py](../tests/helpers.py) 和 [terminal.py](../tests/terminal.py)。

| 改动 | 代码入口 | 测试路径 |
| --- | --- | --- |
| 会话、上下文、执行报告 | [agent/](../src/agent/) | `tests/agent` |
| 跨入口的会话读取、状态和审批 | [history.py](../src/agent/history.py)、[interaction.py](../src/interaction.py)、[session.py](../src/agent/session.py) | `tests/test_package_boundaries.py`、`tests/test_core_host.py`、`tests/agent`、`clients/desktop/tests/test_host.py` |
| 文件、命令、输出和审批 | [tools/](../src/tools/)、[permissions.py](../src/permissions.py) | `tests/tools`、`tests/test_permissions.py` |
| 交互、指令、展示 | [cli/](../src/cli/) | `tests/cli` |
| 协作、记忆、工作树 | [coordinator/](../src/coordinator/) | `tests/coordinator` |
| 模型、配置、认证、插件和 JSON 入口 | [src/](../src/) 根层模块 | [tests/](../tests/) 根层的对应文件 |
| 评测执行和评分 | [evals/](../evals/README.md) | `tests/evals` |

日常测试支持浅克隆。涉及固定历史快照时，在包含 `2526844` 的仓库另跑 `python -m pytest -q -m history tests/evals`。调整包或依赖方向时检查 [test_package_boundaries.py](../tests/test_package_boundaries.py)。

### 容易遗漏的边界

- **精简上下文**时，分别检查模型请求和原始会话记录。[Session](../src/agent/session.py) 将本轮权限说明、计划、记忆和角色信息传给 [`RequestInputs`](../src/agent/context.py)。`prepare_context` 无需读取完整会话。恢复会话前先核实结果未知的外部写入。
- **调整工具范围**时，由[调度器](../src/coordinator/scheduler.py)选择协作工具，[扩展管理器](../src/modules.py)控制插件工具可见性。即使工具可见，[权限策略](../src/permissions.py)仍检查本轮拒绝、私有输入、分工和失败的必要检查。工具执行前还要校验实际路径和参数。
- **续读文件**时，沿用 `snapshot_id`，把 `next_offset` 原样传给 `offset`。普通文本按行，超长行用从 1 开始的「行:列」，列按 Unicode 码点计算。目录按条目，`output:` 日志按 UTF-8 字节。
- **命令授权**绑定工作区、工具指纹和执行参数。简单命令链只保存待确认项，仍将整条原文交给 Shell。人工通过后重做预检，同一调用免去二次模型审核。允许从执行失败中恢复，尊重用户在本轮的拒绝。
- **智能审批**参照 [Claude Code 的客户端判断顺序](https://code.claude.com/docs/en/permission-modes#how-auto-mode-evaluates-actions)。用 [会话测试](../tests/tools/test_auto_review.py) 分别核对本地放行、整批审核、用户决定和实际落盘。只读测试要把同一种操作放进不同管道和条件分支，再加入写入、执行或不确定的步骤。模拟模型能验证请求次数和内容，不能衡量线上误判率。
- **任务交接**前的校验要覆盖最后一次修改。验证失败时下游等待，独立任务继续。检查原负责人重启后能否修正并只放行一次。
- **扩展**通过 `penhin.plugins` 入口点发现，由 [modules.py](../src/modules.py) 管理启停和宿主资源。只在具备所需资源的入口提供命令。插件外部写入结果未知时可抛出 `penhin.ToolOutcomeUnknown`。

### 升级 Penhin 内核

模型列表直接读取 `penhin.models.model_profiles()`，已保存的型号按服务商和 ID 查询 `model_profile()`。更新型号、推理档位和容量时只改内核资料。除非设置了 `PENHIN_CONTEXT_WINDOW`，上下文容量由内核决定。主对话保留用户选择，审核使用 `ModelProfile.minimum_thinking_level`。型号未知或没有可用的最低档时沿用主对话设置。

[智能审批](../src/permissions.py) 调用 `ModelClient.generate_text_result()`，通过 `retry_delays=()` 关闭审核的内核重试，通过 `circuit_breaker=None` 与主对话的熔断器隔离。独立统计每次审核的耗时、推理档位和用量。即使截断前已输出 `ALLOW`，也要交给用户确认，保留内核返回的用量。

Code 依赖 `penhin[providers,keyring]>=0.1.3,<0.2`。`penhin --version` 显示 Penhin Code 的版本。要核对实际加载的内核，请在启动宿主的 Python 环境中运行 `python -c "from importlib.metadata import version; print(version('penhin'))"`。桌面包使用两份锁中指定的内核版本。

| Penhin 机制 | Code 保留的行为 | 复验 |
| --- | --- | --- |
| `Agent.take_input`、`InputBatch`、`Permission("deny", detail)`、`ToolContext.approved` | 排队、紧急插话、拒绝附言、写入前重新核对项目指令 | [队列](../tests/cli/test_prompt_queue.py) · [审批](../tests/agent/test_runner.py) |
| `Agent.catalog()`、`PluginHooks` | 按角色、规划阶段和宿主资源控制插件工具的可见性 | [扩展](../tests/test_enhancements.py) |
| `Session.snapshot()`、`lookup_call()`、`FileSessionStore.load_local/iter_local/delete` | 工作区归属、只读展示、归档条件、图片文件名和报告清理 | [历史测试](../tests/agent/test_session_store.py) |
| `ResourceBudget.estimate_request/fit_prompt`、`model_summarizer(chunked=True)`、`generate_text_result()` | 可见消息、旁问与摘要提示词、计划和报告关联、审核档位与费用记录 | [压缩](../tests/agent/test_compact.py) · [旁问](../tests/agent/test_aside.py) · [审核](../tests/tools/test_auto_review.py) |
| `InputImage`、`query_account_usage`、`watch_account_usage` | 附件、连接来源、显示字段与 SQLite 统计 | [桌面测试](../clients/desktop/tests) |

升级时分别用已发布的最低版本和候选 wheel 运行宿主、桌面和跨入口测试。开发机的 editable 元数据可能与源码不同。PyPI 发布后，用实际 wheel 的地址、SHA-256、大小和上传时间同时更新 Linux 与 Windows 的 `pylock`。当前宿主直接调用上表中的公开接口。

[桌面测试](../clients/desktop/tests/test_host.py)默认读取[旧会话样本](../clients/desktop/tests/fixtures/)。样本来自 Penhin 0.1.2，保存了基础修订、待审批的增量检查点和报告。Code `19ea2bf` 的 `write` 可继续批准或拒绝。Code `v0.1.2` 的 `edit` 工具契约已变，批准旧请求会返回 `tool_changed`，需要重新发起修改。测试只替换工作区路径，保留原工具指纹。

外置解释器若已有桌面宿主接口、仍配套 Penhin 0.1.2，桌面脚本会补齐缺少的 Astra 档位和图片传输。设置 `PENHIN_TEST_PYTHON_012` 为该解释器的绝对路径（例如 Code `19ea2bf` 配合 Penhin 0.1.2），再从当前环境运行 `python -m pytest -q clients/desktop/tests`，可加测双向交接审批、图片和型号。测试使用现成环境，不下载依赖。

## 验证与发布

```sh
uv run python -m pytest -q
uv run python -m compileall -q src evals
uv build
```

[CI](../.github/workflows/test.yml) 在 Linux、Windows 和 macOS 上运行测试并从仓库外检查已安装的 wheel。联调两份制品时，用实际路径运行 `python tests/wheel_smoke.py --core-wheel CORE_WHEEL --host-wheel HOST_WHEEL`。

其中 `desktop` 作业核对两份平台锁中的内核 wheel 和摘要，将它与本次构建的宿主一起安装，复验跨端恢复、桌面适配器和六组浏览器场景。原生窗口、系统安装和升级仍需按[桌面打包指南](../clients/desktop/packaging/README.md)单独验证。

同步[版本](../pyproject.toml)和 [CHANGELOG](../CHANGELOG.md)。手动运行[发布工作流](../.github/workflows/publish.yml)可验证构建。推送匹配的 `v<版本>` 标签会触发 PyPI 发布和 GitHub Release。

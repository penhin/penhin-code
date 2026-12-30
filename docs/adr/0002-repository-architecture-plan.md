# 0002 全仓架构盘点与分阶段重构方案

**实施中，2026-12-28 更新。** 客户端边界沿用[已采纳的 0001](0001-client-boundaries.md)。术语见 [CONTEXT.md](../../CONTEXT.md)。「内核」指外部依赖 Penhin，「编程宿主」指本仓 Python 共有逻辑，「桌面适配器」指 `clients/desktop/host.py` 等入口。

## 实施进度

后续跨端能力矩阵和验收顺序见 [0003](0003-client-parity.md)。

| 阶段 | 已落实的边界 | 复验入口与限制 |
| --- | --- | --- |
| 0–1　会话写入 | 同一会话的执行与元数据修改共用写锁。重读版本后才可写入，B5 的旧答复无法再覆盖完成报告。 | `tests/agent/test_session_writers.py`、`tests/test_core_host.py`。混用不遵守写锁的旧进程仍有风险。 |
| 2–3　证据与恢复 | `command_facts` 统一命令顺序和退出码，`Session.next_action` 为终端、JSON 和桌面提供下一步操作。 | `tests/agent/test_coding_workflows.py`、`tests/cli/test_recovery.py`、桌面 `test_host.py`。旧记录缺少证据时保留未知状态。 |
| 4　历史与桌面协议 | `load_for_review` 只按完整 ID 读取可审阅的历史。Python、Rust 和界面共用对话样例。文件审批保存统计并兼容旧预览。断流后优先重读，无法确认状态时保留草稿并等待刷新。 | `tests/test_package_boundaries.py`、桌面 `tests/chat-protocol.json` 和 `workspace.browser.cjs`。 |
| 5　连接与生命周期 | 各对话入口共用 `provider_connection` 和 `connect_model` 的来源规则。设置、用量查询和模型连接各自管理凭据用途。 | `tests/test_model_environment.py`、`tests/test_model_lifecycle.py` 和桌面设置测试。使用离线服务商。 |
| 6　执行与协作 | `prepare_context` 只接收所需数据。`permissions.py` 判断本轮拒绝和工作区限制，调度器与成员管理工具和交接，扩展管理器控制插件工具可见性。 | `tests/agent`、`tests/test_permissions.py`、`tests/coordinator`、`tests/test_enhancements.py`。宿主直接使用 Penhin 0.1.3 的公开接口，[外置宿主兼容测试](../development.md#升级-penhin-内核)独立覆盖旧会话。 |
| 7　交付验证中 | 常规 CI 已配置桌面锁文件、wheel 和跨端恢复检查。此前版本本地已验证 Linux 原生窗口、两平台打包与测试签名、Windows 内置宿主。 | Linux 用修复草稿问题前的源码模拟旧版，离线升级后原审批只执行一次。仍需验证 Windows 原生窗口与安装升级、真实下载和系统授权流程，以及托管 CI。 |

[A 基线](#a-盘点基线)和 [B 调用链](#b-现有调用链)保留 2026-12-27 盘点时的工作树、行号和失败现象。查当前实现请按符号定位。[C 目标](#c-目标架构)、[D 迁移](#d-迁移计划)和 [E 验收](#e-验证与完成定义)记录原方案、顺序和完成条件。

## A 盘点基线

### A1 工作树与既有成果

对照 `HEAD 927ebb440af2be8510b42a3d439c3b8612aaf6c3`，`git diff --cached --stat` 为空。新增本文前 `git diff --stat` 为 44 个已跟踪文件、+3462/−779，`git ls-files --others --exclude-standard` 还有 97 个文件。只读 HEAD 或只看 diff 都会漏掉实现。下表按工作树分组，不推断改动作者和先后。

| 范围 | 现有改动及可核验证据 |
| --- | --- |
| 入口与体验 | `src/cli/main.py` 的队列、撤回和插件绑定，`commands.py` 的命令调度，`ui.py` 的编辑、滚动和卡片，`outputs.py` 的报告，`providers.py` 的模型选择都已改动。新增 `completions.py`、`local_shell.py`、`spelling.py`、`suggestions.py`。`pyproject.toml` 加入直接依赖 `httpx` 和可选 `spell`。 |
| 编程宿主 | `agent/session.py` 已提取历史访问、跨进程答复和归档操作，新增 `src/agent/history.py`。`agent/context.py`、`agent/report.py` 已有回合关联和版本证据。`interaction.py` 共用 `ToolCall/ToolOutcome` 和反馈类型。`core_host.py` 改用 `open_session`、`plain_text`。`models.py`、`permissions.py` 集中部分配置和审核解释，`coordinator/scheduler.py` 已使用共用历史。文件工具与工作区也有变更。 |
| 桌面与附属功能 | `clients/desktop/` 73 个文件全部未跟踪，含 Python、Rust、UI、锁、打包和测试。另有未跟踪 `.github/workflows/desktop.yml`、`src/{balance,subscription,usage_history}.py`。`ui/turn-evidence.js:2` 的 `turnEvidence` 已被 `conversation.js:217,278,331` 与 `review.js:227` 消费，只统一一轮的展示条件，没有改变执行、报告写入、CLI、IPC 或会话恢复。 |
| 约定与回归 | `README.md`、`CONTEXT.md`、`CHANGELOG.md`、两个指南和既有测试有差异。未跟踪还包括 ADR 0001 与根测试树中 14 个文件，覆盖编辑器、旁问、计划、审批、项目指令、模型环境、任务版本等。`tests/test_package_boundaries.py` 和 `tests/test_core_host.py` 已引用未跟踪桌面文件，单独交付跟踪文件不足以重现这份基线。 |

未跟踪 97 项由 73 个桌面文件、8 个 `src` 文件、14 个 `tests` 文件、1 个工作流、1 份 ADR 构成。`.env`、`.penhin/`、`build/`、`dist/`、`clients/desktop/{target,gen}/` 等本地状态和旧产物不作为源码或验收凭据。

### A2 0001 的决策落实到哪里

[开发指南](../development.md)给出依赖方向、验证和临时内核适配，[使用指南](../usage.md)区分已发布版本与当前源码，[变更记录](../../CHANGELOG.md)把许多操作列为 Unreleased。0001 在文档中标明已采纳，即使该文件尚未跟踪。下面的偏差按代码判断。

| 0001 已采纳 | 工作树事实 | 0002 拟议细化及原因 |
| --- | --- | --- |
| 入口独立，编程宿主调用内核，入口负责装配 | `tests/test_package_boundaries.py:107–166` 限制导入、访问执行内部和无界面启动。CLI、JSON、桌面聊天均用 `Session`。该测试的桌面范围只列 `host.py`。`clients/desktop/review.py:250–279` 直接导入 `penhin.Session`、遍历检查点并 `CoreSession.load`。 | 保留依赖方向。为审阅补精确只读查询，并把审阅入口纳入依赖测试。直接套用允许前缀和新建的交互打开方式会丢失审阅约束。 |
| 宿主解释模型、权限、待办与报告 | `configured_permission_mode`、`conversation_status`、`CodingReport.task_result` 已共用。`cli/outputs.py`、桌面 `finished_step/task_details` 和 JS 各自解释部分报告。`Session.snapshot` 还会选本次运行状态。 | 分清会话、尝试、工具和传输四种状态，归并相同证据判定，保留各入口允许展示的内容和原字段语义。 |
| 普通历史过滤、原始诊断限本地、审批和问题分验 | `Conversation.messages` 过滤私有块但仍返回工具入参和结果。`--inspect-session` 调 `diagnostics`。`Session.reply_permission/reply_question` 已分验。桌面审批和普通步骤披露的内容不同。 | 增加按用途的字段契约和泄漏回归。禁止把 `snapshot()`、原始事件或整个 `ToolOutcome` 透传给 WebView。 |
| 宿主负责归档删除，保留 Python 包和会话格式 | `Session._idle_solo/set_archived/delete_archived` 已有约束，删除代码还识别内核文件名与桌面 `.images`。 | 保留默认存储、锁内版本核查和白名单，集中记录临时文件格式依赖。待内核具备等价操作才替换。 |

本提议没有推翻 0001。若未来改变公开退出码、旧命令支持、凭据来源策略、检查点格式或协议兼容范围，需要分别说明用户可见变化和迁移办法，不能混在等价重构里。

### A3 基线与限制

在检查 `df -h` 后使用独立临时副本，根文件系统与 `/tmp` 起始可用约 890 GiB。按 Git 已跟踪和未跟踪清单复制并校验内容，隔离 HOME、临时文件、Python 解释器路径、Cargo 缓存和 target。复用已有依赖，未安装、下载、打包或发布。Python 3.12.3、pytest 9.2.0、Node 22.22.2、Cargo 1.97.0。内核来自本机 editable Penhin 0.1.2 的副本，关联源码 HEAD `1dae626` 且有本地差异。桌面两份 pylock 固定 0.1.2，版本号相同不能证明与发布 wheel 行为相同。

| 隔离检查 | 结果和覆盖范围 |
| --- | --- |
| `python -B -m pytest -p no:cacheprovider -q -rs tests` | 1284 通过，5 跳过（Windows 文件替换与 Shell、缺 PowerShell），8 个 history 未选中。 |
| 同上指定 `-m history tests/evals` | 8 通过，54 未选中。副本可读取固定提交 `2526844`。 |
| 根测试命令将 `tests` 换为 `clients/desktop/tests` | 135 通过，1 跳过，缺 `pefile`，未验证该安装器用例。 |
| `node --test clients/desktop/tests/conversation.test.cjs` | 7 通过，覆盖步骤、回合证据和呈现语义。 |
| `cargo test --frozen --manifest-path clients/desktop/Cargo.toml --no-default-features --lib` | 11 通过。禁用默认桌面特性，覆盖协议、子进程和工作区逻辑，未编译原生窗口和更新器。 |
| `node clients/desktop/tests/{workspace,models,review}.browser.cjs` 分别运行 | 三个脚本均通过。首次启动 Chromium 缺 `libnspr4.so`，仅在测试进程引用已有本地 NSS/NSPR 库后通过。Playwright 1.55.0 来自已有缓存。前两项模拟宿主，审阅接真实临时 Git、离线模型与 Python，三者均模拟 Tauri 桥。 |
| 隔离子进程探针 | 11 个 `python -I -B -m penhin_code.{cli.main,core_host}` 参数组合，输出及退出码见 B1。另有一项双实例探针暴露 B5 缺陷，未写入常规测试集。 |

**未验证**　当前环境 `pkg-config` 找不到 `gtk+-3.0`、`webkit2gtk-4.1`。未跑默认特性原生 Tauri、真实窗口关闭/系统权限、跨平台安装包与升级签名、仓库外 wheel、真实供应商、系统钥匙串或联网评测。浏览器和无界面 Rust 结果不能替代原生端到端验收。没有据此断言发布版本也存在或不存在下述缺陷。


## B 现有调用链

下文 `src/` 指 `penhin_code`，桌面相对路径以 `clients/desktop/` 为根。行号是定位辅助，读者可用符号交叉核实。

### B1 CLI、单次输入与 JSON

[pyproject.toml](../../pyproject.toml) 的两个 console script 指向 [cli/main.py](../../src/cli/main.py) 的 `run_cli` 和 [core_host.py](../../src/core_host.py) 的 `main`。它们共享编程宿主，命令语法、连接策略和输出不同。

| 路径 | 实际分派和依赖 | 可观察契约 |
| --- | --- | --- |
| `penhin` | `main:433` 先识别 `module/modules`，`parse_args:354` 把单独的 `help` 转 `--help`。`--list-capabilities` 在切目录前返回。此后解析工作区并 `chdir`，设置本次 provider/model，再分 `--sessions/-s`、`--inspect-session/-i`。 | 列表按工作区列出 ID 和标题，无桌面 Solo 过滤。检查为本地诊断 JSON，`--events/-e` 默认 8，0 省去消息内容。两者无需模型。`cli/modules.py:158–221` 有独立列表、安装和交互，列表可 `--json`，错误 1、中断 130。 |
| 交互 | `_session_for_args:752` 创建 `Coordinator`，即使使用 Solo。`scheduler.py:922 Coordinator.open` 优先显式恢复和模式检查，普通 Solo 默认新建，协调模式可重接。`ModelManager.initialize(required=False)` 允许先无连接再登录。 | prompt_toolkit 主循环、后台 `penhin-agent` 线程、Rich/终端卡片。`process_prompts` 将常见执行异常显示给当前用户，仍可继续对话。 |
| `--once/-o` | 多个词拼成一条输入，直接 `open_session`，不建 Coordinator。斜杠本地命令走 `router.dispatch`，其余走 `drive_session`。不走交互 worker 的 `skill_prompt` 展开，不提供编辑器/音频能力。 | 仍可等待问题、审批和续跑确认。普通文本输出。`main:484–499` 不用 `RunResult.status` 设置进程码。若已有待办且无 project，输入可被当作答复，见 `tests/cli/test_recovery.py:236`。不能将此隐式转换推广到其他入口。 |
| `penhin-core` | `main:19–133` 使用 `--workspace/--session`，执行默认 provider 为 `openai`、显式 `--model`，直接借用 `ModelClient.connect`，`Session` 用构造默认权限。`--status` 只读，`--resolve CALL_ID --result JSON` 只补录，均无需连接。`--session` 不带 query 可继续。 | 成功时 stdout 一份 JSON，执行路径把会话号、文本增量、`plain_text` 处理的工具输出写 stderr。`waiting` 也正常返回 0。状态快照含 `session/revision/status/text/waiting/executing/report/recovery/context/request`，不是桌面帧。没有独立 `--cancel` 协议。 |

**进程探针**　在空工作区、无账号、不提供 stdin 的条件下，CLI `help`、`--sessions`、`--once /help`、两入口的 `--list-capabilities` 均为 0。`--once /unregistered` 将未知命令写 stdout 并返回 0。CLI `--inspect-session missing` 为 1，`--once q --mode coordinator` 为 2。JSON 单独 `--status` 或缺模型的 `hello` 为 2，`--session missing --status` 以未捕获的 `ValueError` 在 stderr 结束，码 1。`run_cli:709` 将常规 EOF/KeyboardInterrupt 归 0。当前没有统一的 JSON 错误对象。重构先锁住这些渠道和退出码，包括不直观的情况。

**一条交互输入的往返**

1. `TerminalInterface → submit_input:607 → CommandRouter.execution`。`cli/commands.py:445–588` 的 `/status`、`/queue`、`/btw` 属即时命令（排队的 `/status` 有例外），`/access`、`/module` 要求空闲。其余命令和后续任务入 `_PromptQueue`。插件命令在提交时绑定注册项和草稿目标。活跃任务的普通补充走 `Steering`，紧急补充可拦下未启动调用。`/skill:` 由 worker 展开。`!`、`$` 与本地交互 Shell 由 `ui.py:2273`、`local_shell.py:22,76,121` 单独确认和执行，临时输出不进助手报告。
2. `process_prompts:544 → run_foreground → drive_session:118 → Session.run`。有未完任务时保留新草稿。`Session._observe → TerminalAgentAdapter.emit:45` 把 `assistant_started/text_delta/assistant_finished` 接到文本流，按 `tool_use_id` 关联工具卡，`tool_output` 按 `call_id` 追加，`run_summary` 到 `Transcript.record_summary`、`outputs.report_text`。不能假设每个失败步骤都有开始事件。
3. `input_request → TerminalAgentAdapter.answer → Session.resume(request.id, reply)`。同进程的 `InputRequest.create` 根据会话、revision、kind、消息和键/标签生成 ID。`Choice.action` 转回稳定键。审批键 `1/2/4`、兼容输入 `y/ys/n`、`once_only` 限制和 `ApprovalFeedback` 拒绝理由见 `interaction.py:47–87`、`permissions.py:268–315`。问题、计划反馈和权限分别处理。跨进程 JSON 则以 `--reply waiting.id --approve/--deny` 或 `--reply request.id --answer` 分别调用 `reply_permission/reply_question`。
4. `cancel_run:641` 取回未发送补充并 `Session.cancel()`。取消或达到限制会询问是否继续。双 Esc 只有在可撤回窗口内且 `retract_unanswered:951` 核实全新 Solo、只前进两版、无答复/待办/变化或保存异常等条件时才恢复前一检查点。退出时关闭队列、标记 closing、等待 worker，收集清理错误。`--resume/-r` 经 `run_pending_prompts:588` 重开。`interrupted` 必须先由 `cli/outputs.py:154 reconcile_tool` 核对文件或日志，经 `resolve(call_id, ToolResult)` 补录，再单独决定是否继续。`/chat restore` 恢复检查点，不撤销已写文件。

### B2 共用执行、工具、模型与持久化

| 模块与定位 | 实际所有权和顺序 |
| --- | --- |
| [Session](../../src/agent/session.py) `287–350,1287–1422,1527–1566` | 持有 Runner、取消令牌、ApprovalFlow、插件、工作区回调、报告和可选自有模型。`control` 用可重入锁和 `using_workspace` 串行化本实例。`run/resume → _drive → _run/_resume → _prepare → _advance/_answer` 通过 `asyncio.Runner` 驱动 `penhin.Agent`。重新准备预算和令牌，closing 禁止新调用。取消不等执行锁。`close` 依次收项目、插件、Runner、自有 manager，借入的模型由调用方关闭。 |
| [context.py](../../src/agent/context.py) `99–137,170–265,592–675` | `prepare_context` 生成模型输入，按读过的路径加载项目指令，投影工具结果。`instructions_changed` 在写前核指令版本。`CodingCompactor`、隐藏消息和计划提交保留规则作用在上下文与检查点元数据上。`skills.py:SkillLoader` 提供技能元数据和内容。`agent/session.py:241–285 _SteerableAgent` 借内核私有钩子在工具批后插话并附拒绝理由。 |
| 本机 Penhin `src/agent.py:135–234,330–429`、`src/session.py:237–257,292–318,336–374` | 按本机依赖核查。内核校验调用与权限，先提交 `waiting` 或 `pending.executing`，后者才进入 `tool_start` 与副作用。工具结果先提交再发 `tool_end`，参数不合法也可能直接结束。中断可能留下 executing。`inspect` 只看本实例，文件存储在 `.lock` 下校验 expected revision，冲突须重读。 |
| [permissions.py](../../src/permissions.py) 与 `Session._host_tools/_permission/_tool_permission:446,1041–1126` | 工具集合受计划、角色和私有输入限制。会话层处理紧急修正、本轮拒绝、任务范围、路径占用和项目指令，再交 `ApprovalFlow.permission` 处理预检、授权、预览和智能审批。`full-access` 仍有 Shell 预检。会话授权键含工具指纹、参数，Shell 另含工作区且排除展示参数 `tail_lines`。批准后重新预检，免重复审核仅限对应调用，改变偏好不回答旧请求。 |
| `tools/files.py:84–124,261,431,540–656`、`tools/workspace.py:86–191` | `read` 提供快照与续读位置。`edit` 保留无快照的旧单文件精确替换，批量与 `write` 走 `run_edit_batch`。`Workspace.editing/writing` 使用进程内锁、文件锁和路径声明，批内重验快照，创建排他。`publish_changes` 逐文件原子写并在异常时尝试恢复，不能承诺崩溃时全批原子。`result.py:Result.to_tool_result` 统一受限工具结果。 |
| `tools/shell.py:218,247,416`、`processes.py:116,203–245`、`outputs.py:60–210` | `approval_parts` 分析待批部分，原文交 Shell。`run_bash` 预检并在写锁下执行。`run_command` 分路读流、清理进程，已启动的命令在 finally 经 `Workspace.on_command` 记状态、返回码、超时/取消、耗时及两个输出引用。`on_output` 单独发进度。`OutputStore.read` 按 UTF-8 字节续读。没有执行的拒绝不能补造退出码。 |
| `Session._observe/_notify:1177–1260,1371–1382` | 记用量、压缩、持久等待次数、工具失败和编辑结果，再选取显示事件。规划或协调内部有过滤。`run_summary` 仅在有摘要、结果为 complete/cancelled/limit 且非协调主会话或报告保存异常时发。显示回调异常被隔离。模型请求、终端记录、自动化快照和桌面历史有不同的披露范围。 |

**连接与偏好**　`config.py:13–155` 从 `~/.penhin/config.json` 合入默认值，含 `active_provider`（缺省 anthropic）、`provider_models`、`provider_thinking_levels`、`permission_mode`、`language`、`credential_backend` 和编辑器项。坏 JSON 回退默认，未知权限经 `configured_permission_mode` 回退 default。`auth.py` 使用 keyring 或用户目录的 `auth.json`。`models.py:184–263,324–406` 的 CLI 启动选择对通常非空值按命令行、进程、用户 `.env`、项目 `.env`、保存偏好取值。dotenv 不覆盖已存在的键，空值也可能挡住后续 env 文件。凭据另由 AuthService 解析。`load_environment` 改进程环境并跟踪来源，CLI 只提示实际使用的项目键名。切换先建新连接，持久化失败关新连接，替换后清理旧连接失败仍已切换。`independent_text_request` 为旁问等捕获独立连接选项。

桌面 `host.py:215–350,658–725` 的用户设置只加载用户环境，项目请求另加载工作区，滤掉部分 OAuth、keyring 和网关覆盖。`project_auth` 要求项目自定义网关使用同一项目的字面密钥。CLI 和 JSON 的连接路径有来源提示，未调用这个守卫。`ModelManager.switch_provider` 也没有代替桌面校验。三端统一连接代码前必须保留这项差异并单列策略评审。`config._config_io` 是进程内分段读写锁，原子替换单文件不保证两个进程的读改写合并。

**存储与协调**　`session_store/load_session/open_session:1570–1599` 默认使用 `.penhin/core-sessions`，精确或唯一前缀匹配并核工作区。CLI 在 chdir 后解释相对 `--state-dir`，JSON 在调用目录 resolve。该参数只改会话存储位置，报告、输出由 `Workspace.storage_root` 决定。默认分别在 `.penhin/reports/<session>/<report>.json`、`.penhin/outputs/<id>.txt`。工作树任务可共享 claims 的根。`Conversation` 由检查点取工作区、Solo 身份、归档、当前报告和待办。删除只允许默认存储的已归档空闲 Solo，在锁内核对版本、链接和已知文件，范围含报告与图片，不顺带删除共享输出。

`coordinator/project.py:ProjectState` 将记忆和私有输入等存入 `.project-*.json`，`tasks.py:TaskPlan` 用 `.tasks-*.json` 保存计划。`scheduler.py:_schedule/_execute/_finish_assignment/_release_dependents` 让 Worker 拥有单独连接与 Session。`CodingReport.record_edit/_record_check/required_check_passed` 结合编辑结果、精确检查命令和目标摘要，`TaskPlan.handoff:214` 核交接条件，`TaskWorktree.publish:93` 发布声明文件，依赖任务才可放行。主会话消费 `worker_reports`。`modules.py:EnhancementManager` 管理启停及绑定，插件实际生命周期由内核 `PluginRuntime` 管理，`Session._agent_plugins` 在计划、协调和受管工作上下文限制插件。不能把普通 Solo 的零退出统计用作 Handoff。


### B3 桌面一次请求与重开

1. **提交**　`tauri.conf.json` 直接嵌入 `ui/`，`index.html:126–141` 按序加载全局脚本，`app.js` 最后执行。`app.js:277 send` 拦本地斜杠、待办和空消息，文件引用拼到文本，图片单独传。`tasks.js:100,154 exchange/run` 捕获工作区和线程，附会话、provider/model/thinking，用 `++sequence` 分配临时作业号，按路径管理 `jobs`。
2. **进程**　`src/main.rs:246 exchange` 经 `spawn_blocking` 和 `Channel<Value>` 调 [src/lib.rs](../../clients/desktop/src/lib.rs) 的 `Host.execute → workspace::root → exchange`。`reserve:226` 排斥同 ID 或同规范路径。按 `PENHIN_PYTHON` 绝对路径、随包运行时、虚拟环境、系统 Python 依次选择。每次操作一个子进程，`-I -B -X utf8 -u`，stdin 先传 `include_str!` 嵌入脚本的指定字节数，再传一行请求 JSON，管道保留给停止或登录。没有常驻会话进程。
3. **调用**　[host.py:658 dispatch](../../clients/desktop/host.py) 对 `list/read/rename/archive/restore/delete` 不连模型。`run/reply/continue` 先选择连接，再 `open_session → session_directory` 核对完整 ID、目录和 Solo 身份。已归档只允许读、还原、删除。`execute:618` 对图片原子创建会话内 `<id>.images`，向 query 加引用，未被接受时清除。`ImageClient:390` 在 SDK 请求层注入图片。`closing` 分别管理 Progress、Session 和外层 ModelManager。
4. **回流**　执行先发 `session`。`Progress:83` 用 `OutputStream` 跨块处理文本后发 `delta`，工具产生 `step`，模型和审核用量写本地统计。`lib.rs:374 read_response` 仅转发 `session/delta/step/subscription/auth_url`，`result` 作为命令返回，`error`、未知类型、坏 JSON、缺终包或异常退出走失败。读取到首个终包即返回，再关闭输入并 wait，不验证第二个终包。`tasks.js:115,188–240` 忽略已过期作业，按工具 ID 合并步骤，`app.js:180 updateThread` 用结果快照替换临时输出。
5. **审批与继续**　`view:592` 取 `Conversation.status` 与 `Session.input_request`。审批把请求 ID 替换成持久 `permission.id`，只给 approve/deny 和保存的预览，普通问题保留 `request.id`。`requests.js:131 showRequest` 发新 `reply`，重载后分别进 `reply_permission` 或 `reply_question`。`continue` 要求 unfinished 且无输入请求，`recovery_info` 存在时阻止执行并引导 CLI 核实。`restore` 只解归档，与 CLI 恢复检查点不同。
6. **停止与故障**　`tasks.js:292 cancel` 按作业 ID 请求停止，管道未就绪时隔 250 ms 重试。`Host.cancel:245 → watch_cancel:611` 收到 cancel 或 EOF 后 `Session.cancel(closing=True)`，仍等待最终结果。已收到会话号后异常，UI 再发 `read` 对账，读失败显示 interrupted，不自动重放。仅无待办且没有新增一轮的发送失败可给手动重试。`main.rs:238,310` 忙时拦截关窗，可最小化或停止后再关，销毁时请求全部取消。`child.wait()` 未见超时上限，不能由此推断每次都能及时退出。

**并行的本机功能**　`main.rs` 的偏好与认证用 `Preferences/Change` 和无工作区的独立槽，`auth_code` 只给对应登录管道。`Host::review/usage/usage_history` 用临时 Host，避开聊天占位和取消管道，未计入共享 Host 的 busy。`workspace.rs` 管规范路径、文件建议、附件、编辑器、Git 状态与仅切换干净的已知本地分支。分支操作使用共享占位。`ui/{settings,providers,workspace,updates,usage,usage-page}.js` 保留设置、工作区、下载与用量体验。`src/balance.py`、`subscription.py` 在仓库 Python 包内处理余额和订阅，`watch_subscription` 依赖 SDK HTTP 钩子。`usage_history.py` 按日期、工作区哈希、服务商和模型写 `~/.penhin/desktop-usage.sqlite3`，保留 30 天，查询也做过期清理。它不控制任务完成或计费真值。

### B4 从执行到命令、文件及审阅证据

以「编辑 → 命令 → 再改文件 → 重开」为例。相同文件名可能对应不同任务，步骤、净变化、版本比对和交付结论各有来源。

| 事实 | 生产者、关联和消费者 |
| --- | --- |
| 本轮身份 | `Session._drive:1300–1341` 在可开始新任务且有 query 时生成 UUID，`CodingReport.start` 记基线与已有脏路径。Solo 保存 `identity=[session_id,report_id]`，检查点 `coding_report` 和 `task_reports[原消息位置]` 指向报告。审批、答复、续跑沿用。完成后无新输入且 revision 未变时保留原报告。`context.task_reports/_retain_task_reports` 去掉歧义关联，压缩后只映射能核实的保留请求后缀。 |
| 一次命令 | `Session._observe` 遇成功的 Solo 内置 edit/write 调 `record_solo_edit`，累计目标、重置比较窗口并记 `commands_before_last_edit`。`on_command → CodingReport.record` 按发生顺序写命令及当时目标摘要。`finish:299` 用结束扫描比出 same/changed/unknown。`task_result:369` 根据偏移另识别 before_edit，唯一非空 call_id 才能关联，重复置空。零退出只是一条命令的结果，不能证明检查内容或覆盖范围。 |
| 文件净变化与编辑活动 | `workspace_snapshot` 比较起止文件摘要，范围含可记录的同期外部修改。`changes` 带 created/modified/deleted 和 `preexisting_change`。终态才保存已关联变化文件的 `final_digests`。`ToolOutcome.from_result` 从工具结果取路径与行数。CLI `ui.py:290,445` 仅目标不重复、集合与净变化一致且行数齐全时合计。桌面 `host.py:489 record_result` 累计成功编辑，批量总行数不摊到各文件。改回原文可有编辑活动、净变化为空。 |
| 各端读取 | CLI `outputs.py:9–64` 直接切片原始命令列表，排除超时/取消后计零退出，按序号标版本变化，`browse_outputs` 另读日志。JSON `snapshot.report` 用 `summary`。桌面 `transcript:546 → Conversation.messages(include_tasks=True) → task_result → task_details/finished_step` 按报告和调用 ID 关联，工具退出码存在时还须与报告一致。实时未比对、重复 ID 或码冲突则不给确定比较。路径列表有一项不合法即整表未知。`turnEvidence` 区分 `null` 与 `[]`。 |
| 历史补丁 | `ui/review.js:175–227 → main.rs:review → Host::review → review.py:_task_file`。精确重开可见、未归档 Solo，`Conversation.task_versions → CodingReport.file_versions` 核任务、文件、操作与起止摘要。`task_preview:224` 仅当磁盘、index、HEAD 的候选字节（含换行变体）匹配时给补丁。现有 Git 的 list/staged/unstaged 另走 `review_list/review_file`。最多 1000 个文件，每侧 256 KiB、4096 行、每行 8192 字符。历史不可用时不能借用当前 diff。 |

### B5 已复现的缺陷、耦合和未证实风险

**可重现的报告倒退**　在临时空目录用 `tests/helpers.py:Provider` 和两份独立 `Session`。A 的离线模型提出 `printf X >> example.txt`，停在权限请求。B 从同一存储加载该会话。先 A 再 B 对同一 `waiting.id` 调 `reply_permission(approved=True)`，每次用新实例读取检查点和磁盘报告。

| 观察点 | 检查点 | 报告状态 / 命令数 | `Conversation.task_result` 可见字段 | 文件 |
| --- | --- | --- | --- | --- |
| A 完成 | revision 8，complete | complete / 1 | id、status、changes、commands | X |
| B 收到 `SessionConflict` 后 | revision 8，complete | waiting / 0 | 仅 id | X |

B 在 `_sync_report` 持有旧报告。`_drive:1360–1365` 异常分支依据本实例的 `inspect()` 调 `finish`。`CodingReport._save:136` 有实例锁和原子写，没有与检查点相同的跨实例版本条件。`Conversation._task_evidence` 拒绝将不匹配的报告显示为完成，无法恢复已被覆盖的证据。`tests/agent/test_coding_workflows.py:284` 已覆盖旧实例发起**另一新任务**不能换掉活动报告 ID，未覆盖上面的同一等待、同一报告。此次仅证实同进程两实例顺序交错，未实测两个 OS 进程同时答复，也没有证据表明工具重复执行。

**其他结构性风险**

- `Session` 同时驱动运行、选择工具、处理交互、写证据、管理关闭。`scheduler.py` 构造 Session，Session 在运行期调用注入的 project 并依赖 `TaskPlan`。`Coordinator` 类型导入在 TYPE_CHECKING 下，问题是双向行为依赖。`context.prepare_context` 也接收整个 Session。直接拆目录不能隔离这些规则。
- `history.py`、`report.py`、桌面 `task_details` 和 `turnEvidence` 重列终态，`tasks.js` 还组合会话和尝试结果。CLI `_exited_zero` 用 `== 0`，历史投影严格要求 int，畸形布尔值会有不同含义。`evals/quality/trials.py:132` 还按事件顺序和 completed 判分，属于独立验收。不能以一个「成功」布尔值替代三者。
- `requests.js:2 filePreview` 用正则解析 `tools/files.py:527` 英文预览头。`InputRequest.create` 还把原消息文本纳入身份。修改文案或重算旧预览可能令旧答复失效。`lib.rs:95 Request` 禁多余字段但多个参数可选，操作组合主要由 Python 校验，响应主体仍是 `Value`。未见版本协商。
- 桌面路径占位和 CLI 线程锁都不能互相排斥。共享设置并发丢更新、挂起子进程的关闭时延、跨平台链接行为、长历史加载成本仍待测。不要据此预设必须增加全局锁、数据库、服务进程或缓存。

### B6 构建和验证边界

`pyproject.toml` 用 setuptools 显式列出根包及 agent、cli、coordinator、tools，`src/` 映射为 `penhin_code`。`MANIFEST.in` 排除 tests。`.github/workflows/test.yml` 在 Linux、Windows、macOS 跑根 pytest、构建和仓库外 wheel 冒烟，另跑 history。`testpaths=["tests"]` 默认不收桌面目录，`-m 'not history'` 排除历史。`tests/wheel_smoke.py` 可联测两份 wheel。`evals/__main__.py`、solo、coordinator、quality、benchmarks 是开发评测，宿主包不反向依赖。

`Cargo.toml` 的 desktop 默认特性启用 Tauri 等依赖，`build.rs` 按特性调用 `tauri_build`。前端脚本随 UI 目录嵌入，Python 适配脚本随 Rust 编译，编程宿主包仍须在所选解释器可用。`packaging/build_host.py` 从 src 副本制 wheel，配合两个 pylock 装配运行时。`build_windows/build_linux` 与相应 check 脚本处理安装和便携产物。`updates.rs/update_cache.rs` 负责更新来源、校验、缓存和安装，`update_manifest.py/publish_release.py` 属发布流程。桌面工作流在手动或 `desktop-v*` 时运行，Linux 有默认特性全部目标测试。Python `publish.yml` 用独立 `v*` 标签。现有工作流未把桌面 Python、Node、三个浏览器脚本全部纳入日常 PR 验证。两个发布渠道和密钥流程应保持独立。


## C 目标架构

### C1 模块与依赖方向

箭头表示调用方依赖被调用方的接口。虚线为反向交付的观察事件。先在已有包内形成这些接口，图中节点不要求各建一个目录。

```mermaid
flowchart TD
    CLI["penhin · 交互 / once / 命令"] --> S
    JSON["penhin-core · 参数 / 标准流"] --> S
    UI["WebView · 项目 / 草稿 / 视图"] --> R["Tauri · OS / 路径 / 作业 / IPC"]
    R --> D["Python 桌面适配器 · 聊天 / 设置 / 附件"]
    R --> V["review.py · Git 候选与补丁"]
    D --> S["Session · 编程流程与执行控制"]
    CLI --> I["Code application · open_interactive"]
    D --> T["InteractiveWorkspace · 常驻会话"]
    T --> I
    I --> S
    I --> Q["Coordinator · 调度 / 交接 / 工作树"]
    Q --> S
    Q --> H
    CLI --> H
    V --> H["Conversation · 只读历史与访问约束"]
    D --> H
    S --> H
    H --> E["CodingReport · 记录与证据投影"]
    S --> E
    S --> A["上下文 / 输入请求 / 工具策略"]
    A --> W["Workspace · 工具 / 预检 / 日志"]
    E --> W
    S --> K["Penhin · Agent / SessionStore / 模型 / 插件"]
    H --> K
    S --> M["models / auth / config · 连接和来源"]
    D --> M
    JSON --> M
    CLI --> M
    Q --> M
    M --> K
    W --> K
    S -.-> O["各入口注入的观察回调"]
```

维持单一 Python 包和两个 console script。CLI、JSON 不走桌面 IPC，桌面不启动 CLI。协调器构造 Worker Session，向主 Session 注入角色所需的工具、上下文和报告回调，Session 无需管理调度队列。审阅仅依赖只读查询。余额、订阅、SQLite 统计走独立查询或观察回调，不参与执行控制。无需重写 Penhin、provider SDK、FileSessionStore、插件系统、Shell/文件执行器、prompt_toolkit/Rich、Tauri、静态 JS/CSS、打包和签名机制。保留 `turnEvidence` 与原生 Git 操作，不引入常驻服务、事件数据库或通用命令总线。

### C2 接口与状态所有者

下表的「拟」表示新增或收窄的 Python 内部接口。先用现有数据类型或小型不可变记录落实，不要求把内部类型直接序列化。写操作在持有执行权时重验，读取快照不授予执行权。

| 模块 / 接口 | 输入 → 输出 | 唯一负责的事实与约束 |
| --- | --- | --- |
| `Session.run/resume/reply_permission/reply_question/resolve/cancel/close` | 新输入、显式继续、带身份的答复或已核实结果 → `RunResult` 或明确异常 | 内核拥有 revision、等待、执行中调用和提交。Session 拥有本次调用、角色、审批策略、预算和资源寿命。恢复时先重载，不从显示事件、报告或文件变化重建执行进度。 |
| `Session` 拟提供 `next_action()`，复用 `conversation_status/input_request/recovery_info` | 一份本地检查点视图及宿主元数据 → 会话状态、revision、可用动作、可选请求或待核实调用 ID | 宿主统一判断。优先阻止运行中重入、未知结果重跑，其次处理待答，再处理已答待继续，空闲才可新发。归档、角色限制和入口能力再收窄动作。终端决定如何提问，桌面决定按钮，JSON 保持原快照。 |
| `CodingReport` 拟提供 `command_facts(summary)` 与按调用查询 | 原顺序记录和编辑偏移 → 有序的序号、调用 ID、执行状态、可空整数码、超时/取消标志、比较结果。唯一 ID 索引引用同一行 | 记录者拥有命令顺序、基线、目标版本、净变化与保存失败。无 ID、重复 ID 仍计入列表，不能用于唯一匹配。缺失或冲突只降级对应事实。比较值为 `before_edit/same/changed/unknown`。CLI 选行统计，桌面取匹配行，JSON 原摘要不变。 |
| `Conversation.messages/task_result/task_versions`，拟加 `load_for_review(root, full_id)` | 默认存储的精确 ID → 经过归属、Solo、归档和文件安全检查的只读会话。报告 ID 与原路径 → 已验证版本对或不可用 | `history.py` 负责检查点可见性和当前状态覆盖，`report.py` 负责报告身份、终态及文件摘要一致性。区分无证据、已知空列表和部分可用。版本对仅供 Python 宿主核对，review 只返回状态及受限补丁。 |
| `interaction.InputRequest/ToolCall/ToolOutcome` 与 `on_event(kind, **payload)` | 已有类型和字段 → 按入口投影 | 事件只表达进度。保留 tool_started 可缺、输出可分块、tool_finished 用调用 ID、summary 可缺的顺序约束。拟为当前回调定义类型和示例，保留调用形式。诊断、自动化、审批卡和普通历史分别列允许字段。 |
| `Session._host_tools/_tool_permission`、`ApprovalFlow`、`Workspace` | 角色、可见路径、计划、调用与当前授权 → 允许、拒绝或持久等待 → `ToolResult` 和输出引用 | Session 组装本次策略输入。ApprovalFlow 处理审核与授权，工具在执行时负责快照、锁和实际写入。调度器独占任务依赖与交接结论。模型描述、零退出和 UI 选择均不能绕过校验。 |
| `models.py` 拟提供一次连接的选择与来源解析，复用 `ModelManager` | 已加载来源、入口显式覆盖、保存偏好、连接用途 → provider/model/level、来源键名、受约束的连接选项 | `config` 持有用户偏好，`auth` 解析凭据，`models` 负责替换和清理。密钥只交认证与连接代码。长会话和 Worker 自有 manager，桌面与 JSON 由外层关闭借用连接。保留各入口显式策略，避免用同一个默认值覆盖差异。 |
| `Host.reserve/exchange/cancel` 与 `tasks.js` | 规范工作区、临时作业 ID、请求 → 进度和一次终结 | Rust 持有子进程、管道和占位，UI 持有草稿、乐观显示、选中线程与重试意图。作业 ID 只在本进程路由。可见会话状态以最后一次成功读取为准，对账失败单独标记通信不确定，不能伪造已执行或已核实。 |

### C3 必须保持的契约

- **区分身份与状态。** `session_id + revision` 定位检查点，`report_id` 关联一次任务的多次尝试，`call_id` 定位工具，`waiting.id` 定位跨进程审批，`request.id` 定位普通问题或同进程输入。沿用旧键、选项顺序、消息及 ID 算法。`pending + cancelled/failed/limit` 可以并存，`interrupted` 必须先核实。`snapshot(result)` 在有输入请求时显示 waiting，否则可返回本次 result.status。`--status` 与桌面会话按检查点判断。不得把这些状态强行做成相同字符串。
- **保留客户端差异。** CLI 保留交互、单次、模块、缩写、帮助、现有斜杠命令、插件注册和标准流。`tests/cli/test_commands_simplified.py:RETAINED/RETIRED` 定义当前集合。已发布旧命令 `/language`、`/permission` 的迁移指向 `/settings language`、`/settings permission`，不重启已退役别名。保留 JSON 旧参数、缺参行为和退出码。原 Solo 范围已由 [0003](0003-client-parity.md) 扩展到协作、会话授权和常驻宿主。保留旧桌面桥接的单操作回退。
- **存储兼容。** 不批量重写旧配置、检查点、报告、输出、图片、项目或任务文件。保存时保留无关配置键。保留 `latest` 和缺少 identity 的旧摘要读取，禁止拿它们补造历史关联。无摘要、歧义或压缩丢失关联均安全降级。版本缺失和有证据的删除分开。检查点恢复不回滚磁盘。入口读取不得激活插件、执行工具或重写会话。
- **IPC 兼容。** 现有无版本 JSON 行作为基线。聊天请求保留 `op` 和现有可选字段。`run` 需文本或图片，`reply` 绑定请求和决定或回答，`continue` 不能携新任务，`read` 无副作用。设置与 review 使用现有枚举。取消是同一 stdin 的控制行。保留原进度类型、`result` 与 `error.message`。添加可选响应字段前先验证旧消费者忽略、新消费者可缺省。Rust 请求禁未知字段，新增请求字段、事件种类或必填字段必须先部署兼容读取端，必要时才协商能力。嵌入脚本和 Rust 一起验证，外置解释器还要测旧 Python 包。
- **隐私与预览。** 普通步骤只含经筛选的名称、状态、目标摘要、命令序号/退出码/比较。审批可以按原契约显示已脱敏命令和保存的预览，不能从当前工作树重造。拟补充可选结构化统计，仅在已有可信数据时生成，旧标题解析只作显示回退。工具正文、日志、凭据、指纹、检查点和私有推理不进入普通步骤。原始诊断和显式审阅仍是不同用途。
- **临时适配退出条件。** 新内核已承担整批工具后的输入提交、带附言拒绝、会话快照和删除、摘要预算、独立文本计量、请求图片与账户协议。最低依赖和两份桌面锁已升级到 0.1.3，跨端验证后移除了宿主内的四个旧版适配模块。[外置解释器](../development.md#升级-penhin-内核)的兼容逻辑留在桌面脚本，随对应宿主停止支持时移除。

### C4 失败、并发与生命周期

| 故障或竞争 | 目标规则 |
| --- | --- |
| 旧 revision、重复答复 | 抛冲突、停止该实例后续报告发布，重新加载供用户判断。禁止自动再次提交。同一会话同一时刻只有一个有效写者，UI 路径占位只作本地调度。 |
| 副作用已发生，检查点提交失败 | 以重载后 executing 为准，保留可查日志，必须按调用 ID 人工核实，补录和继续分开。报告丢失不能触发重跑。 |
| 报告、统计或观察回调失败 | 报告失败在支持的摘要中保留 save_error，历史缺证据不标零变化。统计与显示失败不能令已提交操作重试。工具失败不等于整轮失败。 |
| 用户停止、管道断开、进程退出 | 协作取消不等于撤销。运行锁外发取消，等待进程清理并核实终态，释放占位和自有资源。缺终包、异常退出、通道失败一律不报成功。超时策略须先有挂起复现和进程树清理测试，不能用盲目重启替代恢复。 |
| 多工作区或并行旁问 | 保留独立工作区并行、同路径写入串行、独立只读审阅。环境加载限入口启动，后台请求捕获连接参数，不能在共享进程并行切 cwd/env。关闭期间不接受新任务，清理异常不掩盖首个失败。 |


## D 迁移计划

原计划按已复现影响、跨入口收益和改动风险排序。每行可独立验收，首批为 0–3。先固定对外行为，再替换内部读取或写入路径。除明确列出的 B5 修复外，差异需单独审查。回退指切回上一版实现或制品，保留工作树、用户数据和失败证据。

### D1 第一批跨入口切片

| 顺序、前提 | 修改范围与先后 | 验收与回退 |
| --- | --- | --- |
| **0　固定契约**，只需 A 的源码副本 | 在 `tests/test_core_host.py`、`tests/cli/test_recovery.py`、`clients/desktop/tests/test_host.py` 共用离线步骤。补 B1 输出探针、审批跨端双向重开和缺证据样例。用 `tests/agent/test_coding_workflows.py` 固化 B5，同一等待、两个预先加载的实例。 | E1–E3 的受保护行为通过。B5 在旧实现上稳定失败，断言文件、revision、报告内容与重读结果，不固定版本号 8。用例与修复配对交付，不留下常驻跳过。若夹具失真，仅撤出该夹具，保留原入口测试。 |
| **1　防止旧答复覆盖证据**，依赖 0，高价值、中风险 | `agent/session.py:_drive/_resume/_answer` 和 `agent/report.py:_save/finish`。先隔离 `SessionConflict`，冲突实例不按本地状态收尾。检查拒绝记录等早于内核提交的写点。用两个进程的屏障测试批准、拒绝和同时继续，验证单改异常分支是否足够。 | E2、E3。胜者报告和可见命令保持不变，败者不改文件、不重试。真实模型错误和取消仍保留应有证据。若早写或同时写仍可覆盖，阶段未完成，按下文加写入保护。若正常收尾退化，回到上一版并保留已知并发限制，不自动修复旧报告。 |
| **2　统一命令与文件事实**，依赖 0、1，高价值、低风险 | 在 `agent/report.py` 先实现有序只读投影，`task_result` 复用索引。依次切 `cli/outputs.py:report_text`、`cli/ui.py:record_summary`、桌面 `host.py:finished_step/task_details`。`interaction.py:ToolOutcome` 继续取工具事实。`conversation.js/review.js` 只消费，`core_host.py` 锁住现有 JSON。 | E1、E4。新旧实现对同一合法报告逐项比对，命令数量、顺序、行数策略、脱敏、序号和未知值一致。畸形布尔码处理单列差异，不静默改变脚本。回退单个消费者，原 summary 和存储始终可用。 |
| **3　统一待办与恢复判断**，依赖 1、2，高价值、中风险 | `agent/history.py:conversation_status` 与 拟议的 `Session.next_action` 共用检查点规则。先对比现有 `input_request/can_start_task/unfinished`，再切 `cli/main.py:drive_session`、`core_host.py`、`host.py:view/execute`。`tasks.js/requests.js` 仅按契约提供动作。 | E1–E3。旧 ID、不同回复入口、计划和问题、即时取消、显式继续、归档、未知结果的效果不变。旧端缺字段可用。先回退客户端读取，再回退新增投影，不改已保存等待。 |

**阶段 1 的决策点**　先证明冲突分支的最小修复，再验证 `_answer` 提前记拒绝、两个检查点提交之间以及最后提交与 `finish` 之间的窗口。若仍有竞争，优先试用已有 filelock，按规范存储根与会话 ID 限制一次可写执行。进入后重读 revision 和报告，过期即退出，覆盖首个报告写入至收尾，等待人工答复前释放。取消、观察、只读查询不取该锁。不得跨用户思考时间持锁，不复用内核 `.lock`，不得给可删除的会话目录添加未识别文件。测试锁顺序、超时、进程死亡、同工作区不同会话和 Worker 调度。保留内核版本校验，混用不遵守新锁的旧进程仍属限制。

### D2 随后实施

| 顺序、前提 | 具体范围与目标 | 验收、风险与回退 |
| --- | --- | --- |
| **4　收口历史与桌面协议**，依赖 2、3 | `agent/history.py` 承接 `review.py:_task_file` 的精确只读加载，保留路径检查。扩展 `tests/test_package_boundaries.py` 覆盖两个桌面脚本。`src/lib.rs`、`host.py`、`ui/tasks.js` 采用同组合法和非法帧样例。再独立处理 `requests.js:filePreview` 的结构化统计。 | E2、E4、E5。CLI 前缀仍用，审阅拒绝前缀、链接和隐藏轮，旧预览仍可答。协议异常无重放。风险是弱化路径检查或旧端拒帧。回退适配器和嵌入脚本组合，保留旧响应形状。 |
| **5　集中连接来源与生命周期**，依赖 0、3 | `config.py/auth.py/models.py` 先隔离来源解析和连接选项，再逐个接入 `cli/main.py`、`cli/providers.py`、`core_host.py`、桌面 `host.py`、`coordinator/scheduler.py`。设置、余额、订阅和聊天保持不同凭据用途。 | E1、E5、E6。覆盖用户/项目 env、旧偏好、无凭据、切换失败、借用关闭、独立请求。风险是项目网关取得个人凭据或 JSON 默认策略漂移。按入口回退原连接构造，保留桌面原守卫。 |
| **6　缩小执行与协作耦合**，依赖 1–5，风险最高 | 先让 `agent/context.py:prepare_context` 接收所需角色与上下文数据，再把 `Session._tool_permission` 内可独立判断的策略收进 `permissions.py`。`tools/{files,shell,workspace,processes}.py` 保留最终校验。`coordinator/{scheduler,tasks,worktree}.py` 负责调度、交接和发布。最后收窄插件、插话与内核私有钩子的调用点。 | E2–E6。逐步比较工具集、模型请求次数、授权次数、实际文件与依赖任务启动次数。风险是计划提前执行、授权扩大、交接提前。每次只切一个调用点，失败切回原决策路径，不同时执行两份工具或审核。 |
| **7　交付闭环**，依赖各切片通过 | 从 0 起在现有 CI 增补离线跨入口检查。最终核对 `pyproject.toml`、`tests/wheel_smoke.py`、`Cargo.toml/Cargo.lock`、`packaging/check_host.py`、两份平台锁和三个工作流。确认源码、wheel 和嵌入脚本调用同一组接口。 | E7。风险是只在 editable 下可用、平台锁滞后。任一失败保留上一套已验证配对制品，暂停相应交付。保持 Python 与桌面独立版本，不在验证中触发发布。 |

## E 验证与完成定义

以下场景用于迁移验收和后续复验。A3 仅代表最初基线。优先复用 `tests/helpers.py:Provider`、`tests/terminal.py`、`tests/test_core_host.py:invoke` 与桌面测试的子进程夹具。每个端到端场景使用独立用户目录和临时工作区，同一场景内按需跨进程重开。比较落盘事实、命令次数和用户所见。

| 编号 | 验收场景和测试入口 |
| --- | --- |
| E1 入口 | B1 子进程矩阵加 `--once` 待答、交互启动、帮助/补全、插件命令和 Ctrl+O。核对标准流、状态、码、草稿及无模型只读。跑 `tests/cli`、`tests/test_core_host.py`、`tests/test_package_boundaries.py`。 |
| E2 审批 | 扩展 `tests/test_core_host.py:86` 已有的 JSON 发起、桌面读、CLI 检查、JSON 批准、桌面重读。补 CLI 发起后桌面批准、桌面发起后 CLI 拒绝，重开确认文件只按决定变化。换错误 ID、问题回答、变更快照和 B5 两实例/进程。配合 `test_approval_feedback.py`、`test_minimal_planning.py`、桌面 `test_host.py`。 |
| E3 恢复 | 流中取消、管道就绪前取消、已答尚未继续、命令写后保存失败、未知结果核实。桌面重开停在核实提示，CLI 或 JSON 补录后另行继续，验证无重复副作用。跑 `tests/cli/test_{prompt_queue,recovery,retract}.py`、`tests/agent/test_{runner,session_store}.py`、`tests/tools/test_process_cleanup.py`、`tests/test_core_host.py:169` 对应用例。 |
| E4 证据 | 同一 Solo 先跑命令，成功编辑后再跑两条，模拟一次非零、外部再改、改回原文、批量编辑、旧报告缺字段、重复 ID、压缩和恢复。比 CLI 报告/日志、JSON、桌面实时与重开、历史补丁。跑 `test_coding_workflows.py`、`test_task_versions.py`、`test_compact.py`、`test_outputs.py`、`test_turn_activity.py`、桌面 `test_{host,review,review_protocol}.py` 及 Node 和 review 浏览器脚本。 |
| E5 桌面 | A3 的 Rust、桌面 Python、Node 和三份浏览器脚本。另在具备系统依赖的原生窗口用离线夹具走真实 WebView → Tauri → Python → 检查点 → 重开。两工作区并行，切换时批准和停止各自任务，断流后只读对账，附件、归档、退出后无残留作业。CLI 复读同一会话核版本。 |
| E6 共有逻辑 | 跑 `tests/test_{config,host_auth,model_environment,model_lifecycle,provider_models,permissions,modules}.py`、`tests/{agent,tools,coordinator}` 及桌面设置、用量和订阅测试。核只读计划、拒绝后重试、私有输入、失败检查阻断和修正后只放行一次。离线夹具不得访问真实账号。 |
| E7 制品 | 根套件与 history 分跑，桌面套件显式运行。按[开发指南](../development.md)在 CI 验证仓库外两条命令、无界面导入及 wheel。按[桌面打包指南](../../clients/desktop/packaging/README.md)核 Linux 默认特性全部目标和双平台嵌入式解释器、SQLite、模型资料、离线启动与升级校验。记录未覆盖平台。 |

**完成判定**　每阶段交付可独立回退的变更、通过的关联测试和明确的未验证项。只有旧会话与配置可直接重开、三端契约与故障场景通过、无未解释的副作用或权限差异、原生与制品验证齐全，并移除已被替代的重复路径后，才可称全仓迁移完成。按需在原指南更新用户可见结论，长期决策另行确认。当前覆盖范围见[实施进度](#实施进度)。

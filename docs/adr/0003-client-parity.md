# 0003 终端与桌面能力对齐

实施中，2026-12-29。基线为 Penhin Code `5051d74`、Penhin `43313f5`。当前工作树延续了前一批未提交改动。沿用 [0001](0001-client-boundaries.md) 的依赖方向和 [0002](0002-repository-architecture-plan.md) 的存储、隐私及故障约束。0002 C3 的 Solo 范围是当时的交付基线，协作现在纳入后续验收。

## 对等的边界

以用户要完成的任务决定共享范围。按入口形式分工时，终端和桌面仍需对同一工作区、会话、权限、操作结果作出一致判断。能力可调用、兼容已有输入、界面主动展示分别验收。

| 归属 | 例子 | 验收标准 |
| --- | --- | --- |
| 两端共用的开发行为 | 模型选择、对话、提问、审批、计划、历史、协作、记忆、工具执行 | 同一服务作决定。在一端改变状态，到另一端续接时比对身份、修订、文件和拒绝条件 |
| 按场景提供的桌面入口 | 标题管理会话，项目菜单管理记忆、专属输入和成员模型，账号设置完成登录与退出 | 操作随上下文和宿主能力出现。保留已有快捷输入。未展示的本地命令也不能误发给模型 |
| 终端或自动化专用 | TTY、管道与退出码、`--once`、`--state-dir`、原始事件和诊断、开发插件引用、模块安装 | 保持终端和 JSON 契约。无需为每个参数增加桌面控件。安装后的能力仍通过共用运行时加载 |
| 桌面专用 | 无边框窗口、侧栏、浮卡、拖放和图形审阅 | 由桌面适配系统交互。文件变化和审阅范围依然来自项目记录 |

## 调用方向

- Penhin 的 `agent.py`、`session.py` 与 `models/` 提供模型、工具批次、等待、快照、持久化和恢复。内核独立构建，不导入 Code、CLI 或桌面。
- Code 的 `agent/session.py`、`agent/history.py`、`agent/report.py`、`coordinator/`、`skills.py`、`models.py` 等拥有开发决策。入口调用公开的 Python 操作，执行前由宿主核对真实状态。一次能力只实现一套规则。
- 终端 `cli/main.py → cli/commands.py` 负责快捷键、命令语法和输出。JSON `core_host.py` 处理自动化。桌面 `ui → src/main.rs → src/lib.rs → host.py` 负责呈现、窗口、进程和有限字段的协议翻译。交互路径经 [LiveCommand](../../clients/desktop/src/live.rs) 和 [工作区进程](../../clients/desktop/src/runtime.rs) 到 `host.py --workspace-runtime`。三者分别调用 Code。禁止 WebView 构造 shell 命令模拟 CLI、透传原始检查点或把项目配置当作授权。
- 先约定操作、输入、输出和拒绝条件，再并行开发宿主测试、Rust 请求类型、界面与离线夹具。新字段缺失时保留旧操作。按整套桌面脚本和 Rust 回退，不重写用户数据。

## 基线矩阵与验收顺序

基于 CLI 注册表 `CommandRouter`、`main.parse_args`、桌面 `Operation`、`dispatch`、`commands()` 与实际处理函数。每行“桌面基线”只描述上述提交。完成范围另记，不能按命令名或菜单数量判定。

| 批次与能力 | 共享入口或差距位置 | 桌面基线 | 验收条件 |
| --- | --- | --- | --- |
| 0 对话、历史、改名、模型、登录退出、权限 | Session、Conversation、ModelManager、配置 | 已有 Solo、设置与归档，缺部分终端快捷入口 | 互开同一会话，保留档位、项目凭据隔离与旧字段 |
| 0 提问、计划确认、审批、停止、继续、优先补充与取回 | next_action、reply_*、Steering | 已有，审批仅一次，非完整 /queue | 等待身份分验、断流重读、无重复执行、草稿隔离 |
| 1 /plan、/status、/help | start_planning、status、注册表 | 缺主动规划和状态详情 | 无模型可进规划、重开仍只读、待办不能覆盖，状态不泄漏工具正文 |
| 1 /skill:、/btw | CLI 独有展开、Session.side_question | 缺 | 同一技能得到相同模型输入，未知技能不发送。旁问不写主线、无工具 |
| 2 /chat history、fork、restore、compact | history、previous_turns、fork_session、restore_session、compact | 仅 rename，桌面 restore 指取消归档 | 只展示可见摘要。确认目标版本，恢复不回滚磁盘，分支独立，压缩沿用模型预算 |
| 2 中断核实、拒绝附言 | recovery_info、resolve、reply_permission | 中断要求回终端，拒绝无附言 | 绑定调用或等待 ID，核实与继续分开，不能自动重放 |
| 3 /memory、/access、/mode、/model worker | ProjectState、Coordinator、Worker | 无协调会话，后台任务列表只指工作区作业 | 同一项目记录、授权和交接，保护专属输入。任务结束前维持调度和审批身份 |
| 4 /module、插件命令、语音、/queue、!、编辑辅助 | 模块目录、插件租约、终端输入队列、本地 shell | 仅运行中补充，编辑器功能不全 | 列表无激活，显式授权，草稿与设备生命周期隔离，取消不误删已提交内容 |
| 4 --once、--sessions、--inspect-session、--list-capabilities、JSON | 独立标准流、本地诊断、模块目录 | 可浏览 Solo，无原始诊断 | 保留脚本退出码。按用途投影必要字段，禁止把原始事件发送到 WebView |
| 并行界面 | 桌面资源、窗口适配器 | 系统边框，已有部分应用内弹窗，缺启动状态、一致规范和菜单键盘路径 | 720×560、常规与宽窗，明暗、中英文、减少动画，检查拖拽、八向缩放、窗口按钮、忙时关闭、焦点、空态到重开全流程 |

每批先用临时工作区与离线模型比对 CLI 和桌面读写事实，再跑依赖边界、错误协议样例、浏览器交互和冻结依赖的 Rust 测试。发布前另验原生窗口、系统授权、安装升级和真实模型。模拟桥与无界面测试只证明所覆盖的那一层。

## 当前可核验的两端路径

[终端入口](../../src/cli/main.py)和[工作区服务](../../src/application.py)调用同一 `open_interactive`，由 `Coordinator.open` 选择会话，`Session` 管理当前轮。桌面宿主持有工作区对象，切到 Solo 后成员仍能汇报。一次性宿主兼容旧请求。只有宿主和桥都支持时才启用常驻操作。对等按实际行为判断，命令出现在帮助中仅证明可以发现。

下表测试文件按仓库的 [Python 测试](../../tests/) 和 [桌面测试](../../clients/desktop/tests/) 目录定位。桌面浏览器用例以脚本文件名表示。离线模型替代外部供应商。标为“部分”的行仍有缺口。

| 功能与 CLI 入口 | 共用实现与桌面调用 | 验收证据和范围 |
| --- | --- | --- |
| 工作区、`--resume`、`--sessions` | `Conversation`、`open_solo_session`、`InteractiveWorkspace.select`，桌面由项目列表打开指定记录 | `test_host.py`、`workspace.browser.cjs`、`runtime.browser.cjs` 覆盖重开、工作区隔离和过期事件 |
| 发送、暂停、停止、继续、提问 | `Session.run/resume/next_action`，桌面走 `chat` 和控制通道 | `test_live.py`、`test_host.py` 及 `workspace.browser.cjs` 验证跨进程恢复、拒绝重放和结果未知时先核实 |
| 审批、拒绝附言、同会话授权 | `ApprovalFlow`、`InputRequest`、`Session.reply_permission` 校验请求、权限和参数 | `test_collaboration_runtime.py`、`test_live.py`、`design.browser.cjs` 验证相同调用、仅限一次、过期请求和取消附言 |
| `/queue`、优先补充、取回、双 Esc | `Steering`、`Session.retract_unanswered`，两端管理各自草稿 | `test_session_actions.py`、`workspace.browser.cjs`、`runtime.browser.cjs` 验证送达顺序、取回及已有文件变化时拒绝撤回 |
| `/plan`、`/status` | `Session.start_planning/status`，模式菜单或会话浮卡 | `test_session_actions.py`、`actions.browser.cjs` 覆盖无模型规划、用量、压缩和检查点 |
| `/btw`、`/skill:` | `Session.side_question`、`load_skill`。只读旁问按会话和修订号读取 | `test_session_actions.py`、`actions.browser.cjs`、`runtime.browser.cjs` 验证旁问不改修订，技能在选定工作区展开 |
| `/chat rename/history/fork/restore/compact`、归档 | `Session.switch_checkpoint` 和 `agent/attachments.py` 管理可选轮次、分支、图片及恢复。压缩和改名走同一会话服务 | **部分**。`test_checkpoint_selection.py`、`test_image_fork.py`、`test_attachments.py`、`test_actions.py` 验证旧图、分支独立和过期修订。桌面恢复限定可见的已结束轮次，尚未开放 CLI 全部原始修订操作 |
| `/mode`、Ctrl+T、`--mode` | `Coordinator.open`、`ProjectState.remember_mode` 共同写入模式和返回的 Solo ID。保留本地未发草稿 | `test_live.py` 两个方向比对同一 ID。`runtime.browser.cjs` 从协作重新加载再切回原 Solo。启动选项留在终端 |
| 协作与成员交付 | `Coordinator.member_action/reply_member/pause_member/resume_member/process_reports` 负责依赖、占用、请求、恢复与报告 | **部分**。`test_collaboration_runtime.py`、`test_live.py`、`runtime.browser.cjs` 验证分派、成员提问与审批、写入、暂停、汇报及记忆。桌面展示摘要和待办，未提供终端所有成员记录查看方式 |
| `/memory`、`/access` | `ProjectState` 管理项目约定、主题、专属输入和建议。协作中的决定通过同一活动调度器 | `tests/coordinator/test_memory.py`、`test_actions.py`、`runtime.browser.cjs` 验证建议确认、过期和项目隔离 |
| `/login`、`/logout`、`/model`、`/model worker`、`--provider` | `ModelManager`、凭据和项目配置，桌面通过账号页、模型菜单和子任务模型选择 | **外部服务待验**。`models.browser.cjs`、`test_settings.py`、`test_actions.py` 验证选择、凭据投影、用量和推理级别。未实登外部账号或发起付费调用 |
| `/settings`、路径补全、拼写、建议 | 权限与配置共用 Code。编辑使用 `editor.py` 与 `suggestions.py`。语言、主题、发送键按界面分别保存 | `test_editor.py`、`test_suggestions.py`、`hints.browser.cjs`、`features.browser.cjs`。两端共用议题查询。桌面在「功能」里分别开启本地拼写和输入预测，按 Tab 采纳预测。自动开场和遗漏提醒仅在终端可用 |
| `/module`、`--enable`、`--list-capabilities`、插件命令、语音 | 模块目录、`SessionPlugins`、`invoke_plugin` 和 `capture_pcm16`，客户端确认草稿和录音 | **实机待验**。`test_plugin_bridge.py`、`enhancements.browser.cjs` 验证租约、撤销和模拟设备释放。安装和任意 `--plugin` 引用归终端。真实音频设备尚未验证 |
| `!`、`$` 和交互 Shell | `local_shell.py` 负责预检、确认后的执行、输出和证据。桌面令牌有时限且单次消费 | `test_local_shell.py`、`test_live.py`、`runtime.browser.cjs` 验证命令隔离和过期令牌。TTY 归终端 |
| `/help`、`--help`、`--version` | `CommandRouter` 与桌面按能力筛选的入口相互核对 | `actions.browser.cjs` 对照真实 CLI 注册表分类，并分别验证新建和已有会话的操作列表。`models.browser.cjs` 验证隐藏的账号别名仍走本地设置 |
| `--once`、`--inspect-session`、`--events`、`--state-dir`、JSON | 终端和 `core_host.py` 保留脚本与诊断接口。桌面仅消费允许的历史、工具结果和事件投影 | **终端与自动化专用**。`test_core_host.py` 和 `test_chat_protocol.py` 覆盖原协议。桌面仅公开适合用户核对的记录 |
| 主对话、窗口和键盘 | [组件规范](../../clients/desktop/DESIGN.md)规定浮卡、草稿、审批、窗口和侧栏。Rust 处理忙时关闭与更新 | `design`、`actions`、`frame`、`review` 浏览器脚本及 Windows 实窗。Linux 图形环境、原生拖拽、读屏和安装升级仍需实机验收 |

## 并行开发约定

1. 先确定由哪个 Code 接口拥有规则。在 [依赖测试](../../tests/test_package_boundaries.py) 中检查实际内核包、Code 共有代码和无终端导入，在操作测试中记录跨端可复验的输入、状态和拒绝条件。
2. 同步补充[操作样例](../../clients/desktop/tests/session-actions.json)或[事件样例](../../clients/desktop/tests/chat-protocol.json)。宿主负责人实现公开接口，适配器负责人维护 Python 字段投影和 Rust 枚举，界面负责人用同一组输入开发交互。不能把重试、任务调度或权限规则放进菜单。
3. 集成时用真实离线宿主读写临时项目，至少检查旧请求、失败后重读、工作区切换和错误身份。修改模型连接时另验凭据隔离，修改窗口时另验原生窗口。执行入口见[开发指南](../development.md#运行桌面客户端)。

## 剩余批次与退出条件

1. 先补成员历史与可恢复修订范围，统一可见记录投影。用陈旧、隐藏、未完成和带附件的真实会话验证读取及拒绝条件。
2. 按实际使用场景评估引用和编辑辅助。桌面输入预测由用户主动开启或按次触发。终端参数、脚本和交互 Shell 的测试留在对应入口。
3. 完成外部供应商、音频、系统窗口和安装升级的独立验收后再更新状态。

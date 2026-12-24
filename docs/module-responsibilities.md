# 模块职责与变更边界

当前代码按行为的完整所有权组织。一次运行、回复、模型切换或历史恢复，由同一个 `Session` 完成所有关联状态更新；终端和 JSON 入口负责接收输入、调用操作和展示结果。

2026-12-06 重构删除了 `AgentRunner` 与业务 `Session` 的双对象结构及反向引用。`agent/session.py` 现在直接接收 Penhin 的持久化 Session 和模型资源，没有代理类或旧路径转发层。文件长度不作为拆分依据；能否只在一个所有者中理解和修改同一行为，才是边界的验收标准。

随后把只服务一个所有者的辅助逻辑并回该所有者：终端事件适配归入口，界面语言、配色和状态栏归 UI，小命令的声明、注册和处理归命令模块，可选模块的安装与启停归模块管理。源码从 **39 个 Python 文件减为 32 个**（均含 `__init__.py`），没有增加旧路径转发文件。设备采集、复杂登录对话和工具执行仍保留各自边界，避免混入不相干的依赖和状态。

目录收尾进一步删除了 `runtime/`、`infrastructure/` 两层分类外壳，将模型、配置和原子写入直接放到根层。`RuntimeManager`、`RuntimeStatus`、`RuntimeCleanupError` 分别改为 `ModelManager`、`ModelStatus`、`ModelCleanupError`，对应实际管理的模型连接。

## 目录布局

完整的源码与测试目录对应表见[开发指南](development.md#代码边界与验证)。从旧版开发环境切换过来时，请刷新严格可编辑安装。内部导入路径由 `penhin_code.agent.coordinator` 改为 `penhin_code.coordinator.scheduler`，项目状态、分工和工作树分别从 `penhin_code.coordinator` 下的 `project`、`tasks`、`worktree` 导入。

```text
src/
├── agent/          # 单个会话、上下文与执行报告
├── coordinator/    # 项目状态、调度、任务依赖和独立工作树
├── cli/            # 终端入口、命令、UI 和设备交互
├── tools/          # 文件、shell、进程、工作区和工具输出
├── __init__.py
├── models.py       # 模型目录、选择和连接生命周期
├── config.py       # 用户偏好与配置持久化
├── atomic_io.py    # 共享原子文件写入
├── auth.py         # 凭据位置与存储策略
├── modules.py      # 可选模块安装、发现与启停
├── permissions.py # 授权规则和审批动作
├── interaction.py # 入口共用的交互请求契约
├── result.py       # 工具结果与内核结果映射
├── skills.py       # 技能发现与读取
└── core_host.py    # JSON 入口
```

目录对应一组紧密协作的模块，独立共享职责用根层模块表达。`atomic_io.py` 同时服务配置、任务报告和文件工具，保持独立可避免它们依赖彼此的业务实现。

单次会话的执行、上下文和报告归 `agent/`。跨会话的调度、项目决策、任务交接和隔离副本归 `coordinator/`。调度器负责创建和关闭工作会话，单次会话只需读取项目决策或当前分工。具体任务的题目、审批模拟和验收逻辑放在仓库根目录下的 `evals/`，不随产品安装。

## 当前所有者

以下路径相对于 `src/`。

| 行为 | 所有者 | 内部负责的完整变化 |
| --- | --- | --- |
| 编码会话 | `agent/session.py` | 执行与续跑、规划及澄清状态、回复身份校验、恢复去重、串行锁、取消、插件运行和资源关闭 |
| 项目协调 | `coordinator/scheduler.py` | 查找、复用、归档和恢复会话，管理待执行任务、补充要求、运行名额和分组汇报。Coordinator 只能代答当轮报告中的普通澄清 |
| 项目状态 | `coordinator/project.py` | 按工作区存储模式、模型偏好、近期子对话标识、固定约定和主题决策。提供记忆索引和按主题读取的工具 |
| 任务协作 | `coordinator/tasks.py` | 校验任务依赖和必需检查的声明，按必需编辑与检查结果决定能否交接，保存组内结果和阻塞原因，向成员提供共享背景、直接前置结果、同组状态和定向消息 |
| 工作树交付 | `coordinator/worktree.py` | 准备独立副本，核对版本和输入，发布约定的文本文件，保留冲突现场 |
| 项目会话展示 | `cli/threads.py` | 在主对话更新任务卡、按需展示子会话详情，向用户呈现未解决的问题和明确审批，复用 `cli/outputs.py` 核对中断的工具 |
| 模型与历史切换 | `agent/session.py` | 切换连接后同步执行模型；恢复或派生后更新报告、缓存、上下文估算、continuation 和交互身份 |
| 模型连接 | `models.py` | 模型目录、配置解析、连接创建、选择持久化与旧连接清理；每个运行中的会话持有自己的 `ModelManager` |
| 用户配置 | `config.py` | 配置位置、默认值、偏好读取与原子保存 |
| 原子写入 | `atomic_io.py` | 完整内容发布、排他创建、替换与临时文件清理，供配置、报告和文件工具共用 |
| 模型上下文 | `agent/context.py` | 装配系统及项目指令，按会话角色投影历史、近期子对话状态或组内上下文，估算 token 并执行压缩策略 |
| 文件功能 | `tools/files.py` | read/edit 的声明、使用说明、读取搜索、快照、编辑校验、审批 diff 的生成与限长、执行和缓存失效 |
| shell 功能 | `tools/shell.py` | 命令工具声明与使用说明、静态限制、shell 解析、前缀判断、自动复核和进程调用 |
| 命令进程 | `tools/processes.py` | 按用户配置 `shell_path` 或系统环境选择解释器、前台执行、流式输出、取消、超时和进程清理 |
| 权限策略 | `permissions.py` | 模式、规划门禁、会话授权、审批动作及中英文标签、回复处理；具体工具检查委托给工具所有者 |
| 交互请求 | `interaction.py` | `InputRequest`、`Choice`、稳定请求 ID、选项显示与动作解析、JSON 形状；不读取会话、配置或 UI |
| 任务证据 | `agent/report.py` | 保存文件基线、变更、命令结果、用量与输出引用。核对本轮必需检查的执行结果和受检文件内容，为 Coordinator 提供当轮计数和用户拒绝操作的记录。执行恢复仍以会话状态为准 |
| 工作区资源 | `tools/workspace.py`、`tools/outputs.py` | 工作区遍历、资源归属、同进程同工作区编辑与命令的互斥执行、输出限长、脱敏存储与分页 |
| 终端入口 | `cli/main.py` | 组装每次启动的会话、输入队列、worker、执行事件展示、请求应答、交互续跑和退出流程 |
| 终端命令 | `cli/commands.py` | 命令声明、注册、补全、插件命令的注册与撤销，以及偏好设置和会话操作的小处理器 |
| 登录与模型选择 | `cli/providers.py` | 登录导航、认证对话和模型选择；通过会话操作完成切换 |
| 终端状态 | `cli/ui.py` | 展示、界面语言、配色、状态栏、草稿版本、交互身份检查、线程调度、录音浮层及取消 |
| 回复排版与文件跳转 | `cli/reply.py` | 将 Markdown 和代码转换为终端样式片段，按显示宽度换行，点击文件时复用工作区路径检查 |
| 工具卡预览 | `cli/tool_preview.py` | 生成限长脱敏的输入预览，从工具结果提取编辑行数、退出码、错误提示和日志引用 |
| 可选模块管理 | `modules.py` | 模块目录、安装包检查、安装、元数据发现、启停和激活实例关联；安装不会自动启用 |
| 模块管理对话 | `cli/modules.py` | 模块选择、安装参数和终端反馈；调用模块管理与会话操作 |
| 麦克风采集 | `cli/audio.py` | 可选设备依赖、PCM16 采集、设备限制及关闭，不操作终端草稿 |
| JSON 入口 | `core_host.py` | 参数校验、连接注入、调用会话操作、序列化统一快照 |

```mermaid
flowchart TD
    CLI[终端与命令] --> Session[编码 Session：完整操作与状态所有权]
    JSON[JSON 入口] --> Session
    Session --> Core[Penhin：执行、持久化、恢复与插件契约]
    Session --> Model[会话持有的 ModelManager]
    Session --> Tools[文件与 shell：声明、规则和使用说明]
    Session --> Policy[权限策略与交互请求]
    Session --> Context[上下文投影与压缩]
    Session --> Coordinator[项目会话选择与调度]
    Coordinator --> Project[项目状态与记忆]
    Context --> Project
    Coordinator --> Tasks[任务组依赖与交付记录]
    Context --> Tasks
```

### 子对话与任务组

子对话是保存在 Penhin 中的会话。每次调度时，Coordinator 为它创建一个执行本轮工作的 `Session`，该实例在本轮结束时关闭。后续要求可以沿用原会话。一个会话在同一时间只能承担一个未交付的分组任务。

近期列表只持久化有序的会话标识。启动时根据工作区和会话检查点恢复名称、状态和依赖。主对话按需取得最近 8 个子对话的状态，以及最多 4 个未完成依赖组的摘要。两份索引独立，插入新工作不会挤掉尚待交付的计划记录。归档标记随子对话保存，默认列表和近期上下文跳过已归档的对话。查找历史时只匹配名称和可见请求，详细记录由 `inspect_session` 单独读取。

项目记忆沿用工作区的 `.project-*.json`。写入时加锁、读取最新内容并原子替换。模型上下文默认包含固定约定和主题名。按最近一条可见的用户请求或子任务指令匹配主题名，忽略大小写和多余空白，跳过自动汇报。没有命中时保留完整目录。`recall_project()` 可列出所有主题名。分派时的 `memory_topics` 最多指定四个主题，宿主在每次构建模型请求时读取最新正文。只在当前可见历史中缩短相同主题和重复的大段文件页，保留原始会话。Coordinator 的 `remember_project` 只产生本终端的待确认建议，用户通过 `/memory` 接受或拒绝。

主会话在开始处理任务汇报时记录本轮来源，暂停恢复后仍禁止该轮修改记忆、归档、暂停或恢复会话。自动处理汇报时，调度器会检查待复用会话的上一轮是否有用户拒绝记录。编辑预检失败时，模型下一次请求看到 `invalid_edit`，会话历史和执行报告保留原始权限结果。只有无附加原因的 `permission_denied` 才表示用户拒绝。

模型决定是否拆分、复用哪个会话、哪些任务需要前置结果。宿主在分配前校验 `delegate_plan` 的全部依赖和会话引用。等待前置结果的任务保留在队列中，不占执行名额。执行中的补充要求在下一轮处理，不能代替问题答复或审批。

每组在会话目录下使用一个 `.tasks-<id>.json`，写入时加锁并原子替换。组内记录依赖、指定文件、尚待完成的编辑、必需校验、暂停标记、共享背景、定向消息、阻塞原因和交付快照。原任务正文留在对应子会话的 `queued_task`。复用会话不会改写上一次交付。恢复执行仍使用 Penhin 的会话检查点。

`delegate_plan` 的每项工作可以通过 `required_edits` 声明必须由该子对话使用 `edit` 写入的路径。分析、可选修改和命令生成的文件应省略这项约定。宿主用工具返回结果记录该子对话各个目标的最后一次编辑是否成功。每轮结束时扣除已履行的路径，后续补充任务只需完成剩余部分。`edited_files` 按本轮最后一次编辑成功的路径计数。`changed_files` 比较整个工作区前后快照，两者分别提供执行者和工作区层面的证据。

### 工作区和读写范围

- `order_writers` 按拓扑顺序为声明相同路径的任务补充依赖。`FileClaims` 在执行前占用文件，在编辑预检和执行时复核。单次申请遇到冲突会释放这一批新取得的锁。等待审批时保留占用，进程退出后由系统释放。
- `read_only` 只提供读取和协作工具。`private_inputs` 绑定到专属读取者的会话 ID，目录搜索、单文件读取和编辑预览使用同一范围。提前用 `/access --reserve` 保留的路径在指派前无人可读。存在专属输入时，Coordinator 禁用原始会话检查，子任务停用 Shell 和输出引用，直到用户解除限制。
- `worktree=true` 使用计划和会话标识定位独立的 Git 工作树。检查点、审批和报告仍保存在原工作区。交接前比对原仓库 HEAD、声明的目标和直接前置输入，整批预检后仅写回指定的 UTF-8 文本文件。冲突或执行失败保留副本。成功交接后若存在额外改动也保留副本。

### 交接与恢复

- 有下游的任务通过 `submit_report` 向本轮 `CodingReport` 提交结果。后续编辑或命令使旧提交失效。执行者已有工作证据、没有阻塞和排队的追问却漏交时，宿主可以再请求一次，只提供提交和报告阻塞两个工具。没有下游的任务沿用普通答复。
- `TaskPlan.handoff` 核对会话身份、交付内容、必需编辑和检查证据。执行者主动调用 `report_blocker`、拒绝操作、未纠正的编辑失败或缺少交付依据都会保留依赖。执行状态由 `status` 表示，交付结果另有 `delivery`。真正的执行异常和等待输入分别沿用原来的错误与交互流程。
- `delegate_delivery` 把文件变更、单独的交付和并行文件任务一次转成同一个 `TaskPlan`。编辑仅限各自声明的路径。只有前置负责人可以执行约定的独立命令，仍经过常规审批。校验非零退出后等待用户决定，保留命令历史。修订输入需要新编辑、新校验和新提交。一般开发和多前置任务继续用 `delegate_plan`，允许排错和复验。
- 宿主只在交付写入后检查直接下游。会话仍在队列时更新依赖，重启后则核对计划标识、待执行正文、暂停标记和会话能否接收新请求。打开项目本身不调度任务。修订后的已验证输入和原输出要求一起交给接收者。整组交付后移除未完成索引，并在最后一批报告中提供 `completed_plan`。
- `answer_worker` 可以凭当前问题标识转交用户对近期普通澄清问题的回答。自动汇报期间只处理本批问题，无法回答工具审批。组内消息只在接收方下次请求模型时提供，不能唤醒会话或授予权限。调度器不解析自然语言来判定业务结果。

## 调用方的约定

- 使用 `Session(core, model)` 借用一个客户端，关闭会话不会关闭该客户端。使用 `Session(core, runtime=manager)` 转移连接管理责任，`Session.close()` 负责取消、排空并关闭所持资源。两种方式互斥。
- 执行调用 `run()`、`resume()`。JSON 的持久化审批 ID 使用 `reply_permission()`；问题和规划回复使用 `reply_question()`。入口不解释数字选项、不翻译批准含义、不读取规划元数据。
- 模型切换调用 `switch_model()`，认证变化后调用 `reload_model()`。连接更换、执行引用同步和上下文失效在同一个串行操作中完成；旧连接关闭失败也不会恢复已经关闭的对象。没有全局 `runtime_manager`。
- 历史变化调用 `restore_session()`、`fork_session()`。成功后交互身份立即更新，草稿即使收不到展示事件也会失效；失败的恢复或只读历史查询不影响草稿。派生会话不继承当前会话的临时授权。
- 工具栏读取不等待运行锁的 `status()`；JSON 读取 `snapshot()`。每次前台命令结束时，宿主将退出状态和日志引用记录到当前报告。
- 跨调用运行的服务由外部工具管理。工作区写入锁仅覆盖宿主内的编辑与前台命令。Coordinator 的子会话仍由 `coordinator/scheduler.py` 管理。

终端和 JSON 不再访问业务会话的 `.core`、`.agent` 或 `.runner`，也不创建运行中的模型管理器。终端启动处负责装配；磁盘会话列表及检查可以直接读取 Penhin 的持久化接口。业务模块不导入终端。

## 增加或修改功能

| 变化 | 修改位置 | 不需要跟着修改的地方 |
| --- | --- | --- |
| 改 read/edit 的参数、行为、提示或预览错误 | `tools/files.py` | 通用上下文构建器、终端适配器、JSON 入口 |
| 改 shell 自动复核、命令前缀或外部工具指引 | `tools/shell.py` | 终端选项映射、会话规划流程、上下文构建器 |
| 改批准动作或显示文字 | `permissions.py` 的 `Choice` 与回复规则 | 终端和 JSON 不再各自维护数字含义及翻译表 |
| 改规划阶段、恢复或批准后的行为 | `agent/session.py` | 不需要协调另一个 Runner 对象及其锁、会话反向引用 |
| 改模型切换或历史恢复后的状态更新 | `agent/session.py` | 命令分派之后没有补做同步或缓存清理 |
| 改草稿冲突、线程检查或录音交互 | `cli/ui.py` | 插件无需访问终端私有字段 |
| 增加普通命令或修改其说明、补全与行为 | `cli/commands.py` | 不再跨类型文件、注册表和小处理器文件；复杂流程调用已有所有者 |
| 改执行事件展示、暂停核对或交互续跑 | `cli/main.py` | 终端入口与事件适配器不再隔着文件协商私有流程 |
| 改可选模块目录、安装规则或启停关联 | `modules.py` | 不再跨基础设施和运行时目录维护同一模块生命周期 |

`agent/context.py` 组装主提示词。工具描述和参数由原生 `Tool` 传给模型，工具模块用 `USAGE_INSTRUCTIONS` 补充操作建议。新增工具在所属模块的 `TOOLS` 登记，新增工具族在 Session 的 `TOOL_MODULES` 登记。

权限说明随当前模式变化，执行时仍由 `permissions.py` 判断是否放行。只有规划期间才发送规划回复协议。有可用技能时才列出元数据，正文按需读取。`AGENTS.md` 作为首条用户消息单独传入。

改变公开交互契约、引入新的终端能力或跨越多个真实业务行为，仍可能合理地修改多个模块。这里禁止的是把同一行为的私有步骤拆开，让调用方负责记住执行顺序。不要为了减少单个文件行数增加转发层、镜像状态或没有独立用途的接口。

## 内部导入迁移

本次直接删除旧内部路径，仓库内消费者、评估入口和测试已迁移：

| 原调用 | 当前调用 |
| --- | --- |
| `AgentRunner(Session(core), model)` | `Session(core, model)`，从 `penhin_code.agent.session` 导入 |
| `runner.session` / `session.runner` | 使用同一个编码 `Session` |
| `runner.switch_model(manager, provider, model)` | 构造时注入 `runtime=manager`，再调用 `session.switch_model(provider, model)` |
| 全局 `runtime_manager` | 在装配处创建 `ModelManager()` 并交给 Session 管理 |
| `drive_runner(...)` | `drive_session(...)` |
| 自行组装 JSON 状态、审批数字和规划等待状态 | `snapshot()`、`reply_permission()`、`reply_question()` |

文件合并后的导入位置：

| 原位置 | 当前位置 |
| --- | --- |
| `runtime/models.py` | `models.py`；模型连接类型使用 `ModelManager`、`ModelStatus`、`ModelCleanupError` |
| `infrastructure/config.py` | `config.py` |
| `infrastructure/atomic_io.py` | `atomic_io.py` |
| `cli/agent_adapter.py` | `cli/main.py`，包含 `TerminalAgentAdapter` 和 `drive_session()` |
| `cli/i18n.py` | `cli/ui.py` 的 `tr()` |
| `infrastructure/observability.py` | 终端不再显示进程资源用量，已移除相关辅助函数 |
| `cli/commands/__init__.py`、`router.py`、`settings.py`、`session.py` | `cli/commands.py`，包含 `CommandSpec`、`CommandRouter`、补全器和小处理器 |
| `cli/commands/providers.py` | `cli/providers.py`；命令声明归 `cli/commands.py` |
| `infrastructure/modules.py`、`runtime/enhancements.py` | `modules.py` |

先前重构的路径迁移仍有效：

| 原位置 | 当前位置 |
| --- | --- |
| `agent/planning.py`、`clarification.py`、`dialogue.py`、`session_store.py` | `agent/session.py`；回复处理改为 Session 方法 |
| `agent/prompts.py`、`projection.py` | `agent/context.py`；规划专属协议和指令在 Session；提示构建函数显式接收工具集合 |
| `tools/coding.py` 的 `read`、`edit`、`Edit` | `tools/files.py` |
| `tools/coding.py` 的 `bash` | `tools/shell.py` |
| `tools/coding.py` 的 `Question`、`ask_user` | `agent/session.py` |
| `tools/coding.py` 的 `CODING_TOOLS` | `agent/session.py` |
| `core_result(result)` | `result.to_tool_result()` |
| `approval_rules.py`、`tools/auto_review.py` | 授权策略在 `permissions.py`；shell 解析与复核在 `tools/shell.py` |
| `runtime/manager.py`、`settings.py` | `models.py` |
| `tools/builtin/files.py`、`changes.py` | `tools/files.py` |
| `tools/builtin/shell.py` | `tools/shell.py` |
| `tools/builtin/workspace.py`、`builtin/cache.py` | `tools/workspace.py`；文件签名与校验器在 `files.py` |
| `tools/artifacts.py`、`output_budget.py` | `tools/outputs.py` |
| `cli/commands/auth.py`、`runtime.py` | `cli/providers.py` |
| `cli/commands/language.py`、`permissions.py` | `cli/commands.py` |
| `cli/commands/modules.py` | `cli/modules.py` |
| `cli/commands/types.py` | `cli/commands.py` |
| `cli/agent_adapter.py` 的 `report_text` | `cli/outputs.py` |
| `cli/prompt_queue.py` | `cli/main.py` 的私有 `_PromptQueue` |
| `cli/drafts.py` | `cli/ui.py` 的私有调度器、草稿目标和绑定器；调用方使用 `TerminalInterface` 的方法 |
| `cli/audio.py` 的 `BoundAudioInput` | `cli/ui.py` 的私有录音绑定器，由 `TerminalInterface.bind_audio()` 创建 |
| `cli/audio.py` 的 `_capture_pcm16` | `cli/audio.py` 的 `capture_pcm16`，作为设备采集边界供 UI 调用 |

源码新增或移动后，strict editable 开发环境需执行 `uv pip install --no-deps -e .` 刷新安装映射。

## 历史验证记录

下列数据来自早期 Session 重构，记录的是当时的六工具版本。当前基础编码工具为 `read`、`edit`、`bash`、`ask_user`，命令工具契约为版本 5。

Session 重构前离线基线为 582 项通过。重构保持 CLI 命令、JSON 字段、持久化元数据和原生工具契约；删除的是内部双对象 API，不为它保留兼容转发层。

已使用重构前的源代码实际生成暂停会话，再由新实现续跑：bash（含已完成的副作用）、带快照的 edit、回答到一半的 ask_user、待审核计划、已批准但尚未提交模型的计划。五类均沿用原请求 ID 完成，六个内置工具的 fingerprint 逐值相同；没有重复命令、答案或批准提交。

Session 重构后的离线回归为 **593 项通过**。覆盖模型切换失败与清理失败、独立会话的连接归属、借用客户端的关闭语义、展示观察者失败时的草稿失效、工具说明变化自动进入模型请求，以及 CLI 不依赖执行内部状态的边界检查。

本次文件合并前后均为 **593 项通过**。更新了所有调用和测试导入、打包列表及退役路径检查；冷启动检查还验证模块目录与已安装模块的发现不加载插件工厂、终端或模型 SDK。

目录整理后仍为 **593 项通过**。边界检查覆盖全部根层共享模块与 `agent/`、`tools/`，确保它们不依赖终端；冷启动检查显式导入新位置的 `ModelManager`。安装烟测与可选实模评估入口也已迁移到新的导入路径和类型名称。

分批提交前的独立快照验证还发现了登录清理与终端关闭的竞态：关闭可能发生在状态检查和 UI 调度之间。清理现在忽略已关闭终端的调度拒绝，其他调度错误继续传播；新增确定性回归覆盖这两个分支。

目录整理后的 sdist 和 wheel 构建通过；wheel 中的 30 个 Python 文件与当前源码逐字节一致，没有退役模块残留。在源码目录外新建隔离环境安装实际 wheel 后，验证了入口、延迟导入、结果映射、可选模块目录，以及无需模型的状态/核对、审批、拒绝、过期编辑与中断恢复。

安装烟测还修正了一个基线中已有的过期断言：过期快照现在由编辑预检拒绝，原生错误为 `permission_denied`，业务原因是 `invalid_edit` / `edit_preflight`。已用重构前源码复现；新断言同时检查原因和文件内容，未放宽过期编辑保护。本次没有执行真实模型或麦克风验收。

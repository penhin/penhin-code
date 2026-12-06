# 模块职责审计与重构

当前布局按完整行为及其共同修改原因组织。调整规划流程时，状态、协议、保存和恢复都在会话模块；调整文件工具时，参数声明和执行都在文件模块。终端入口只调用这些操作，再展示结果。

审计以实际修改场景为依据：同一行为的状态、规则和私有辅助实现应当集中；一个类可以单独命名、单独测试，不代表它需要独立文件。当前共有 38 个 Python 文件（含包初始化文件），文件数量仅记录结构变化。

## 当前业务归属

以下路径均相对于 `src/`。

| 要修改的行为 | 所有者 | 集中的内容 | 调用方需要知道什么 |
| --- | --- | --- | --- |
| 规划、澄清与会话续跑 | `agent/session.py` | 问题 schema、`ask_user` 工具、状态转换、规划提示协议、元数据保存、输入请求、回复去重、崩溃恢复和会话存储 | CLI 调用 `start_planning()`；runner 调用 `run()` / `resume()` |
| 模型请求与历史压缩 | `agent/context.py` | 系统及项目指令、历史投影、旧大结果缩减、token 估算、压缩策略 | runner 调用 `prepare_context()`、`create_compactor()` |
| 文件读取与编辑 | `tools/files.py` | `read` / `edit` 的参数、工具声明、校验、读取、搜索、快照、编辑预览、执行及文件缓存有效性 | 调用工具，或请求编辑预览 |
| shell 工具 | `tools/shell.py` | `bash`、`task_output`、`task_stop` 参数、工具声明和命令限制 | 调用工具，或使用静态风险检查 |
| 命令进程 | `tools/processes.py` | 前后台共用的进程执行、取消、超时、输出读取及宿主内任务句柄 | Workspace 持有资源，runner 关闭时统一清理 |
| 工具审批 | `permissions.py` | 权限模式、规划门禁、自动复核、预览、审批选项、回复验证、精确及前缀授权 | 调用 `ApprovalFlow.permission()`、`request()`、`answer()` |
| 业务结果进入 Penhin | `result.py` | 业务结果、截断、JSON 编码和原生 ToolResult 映射 | 调用 `Result.to_tool_result()` |
| 模型连接生命周期 | `runtime/models.py` | 目录、环境解析、连接构建、配置保存和旧连接清理 | 独立使用 RuntimeManager；运行中的宿主通过 runner 切换或重连 |
| 运行中的模型与历史切换 | `agent/runner.py` | 串行切换模型引用；恢复或派生会话后刷新报告、上下文估算、缓存与模型续接状态 | 调用 `switch_model()` / `reload_model()`、`restore_session()` / `fork_session()` |
| 终端登录与模型选择 | `cli/commands/providers.py` | 登录、模型选择、思考级别与运行状态展示；维护各流程的返回路径 | 命令路由只注册处理函数；服务商元数据和模型能力从内核读取 |
| 可选模块交互 | `cli/modules.py` | 独立入口及会话内的浏览、选择、安装确认和启停 | 共用同一终端流程 |
| 任务报告展示 | `cli/outputs.py` | 报告格式化、输出选择与分页浏览 | 事件适配器展示任务报告；恢复核对流程浏览命令输出 |
| 终端输入的排队与执行 | `cli/main.py` | 输入队列、绑定后的插件命令、消费、队列取回、worker 启停与退出清理 | 队列是当前输入循环的私有实现，不向 UI 暴露队列对象 |
| 终端草稿及录音交互 | `cli/ui.py` | 草稿身份、版本、读写、线程调度、录音浮层、能力绑定、取消与关闭 | 通过 `capture_draft()`、`bind_draft()`、`bind_audio()` 操作，绑定器不跨文件访问终端私有状态 |
| 麦克风设备采集 | `cli/audio.py` | 可选设备库检测与加载、PCM16 采集、采样上限、设备错误与关闭 | UI 提供停止信号及调用范围，设备关闭后返回音频 |

`agent/runner.py` 负责组装内置工具、Penhin Agent、模型和插件；持有事件循环、串行锁、取消与退出流程，并接入报告及终端事件。第二轮将其从 667 行缩减到约 390 行。它传递当前模型、工具目录和权限模式，不再解析规划 JSON、保存规划回复、生成审批选项或解释批准答案。

`agent/session.py` 的 `run()` / `resume()` 在 runner 持有锁及工作区上下文时调用。runner 校验回复请求身份并准备当前执行资源；Session 负责对话的下一步。模型调用、工具执行、原子提交和中断核对仍通过 Penhin 的 Agent / Session 完成。

模型切换与执行共用 runner 的串行锁。RuntimeManager 负责连接的创建与关闭，runner 在操作结束时同步 Agent 的模型引用；即使旧连接清理失败，也使用已提交的新连接。`runner.model` 只读取 Agent 当前引用，CLI 不再在命令分派后补做同步。JSON 入口显式注入的连接仍由其调用方关闭。

恢复或派生历史成功后，runner 立即更新报告引用，清除上下文估算、结果缩减缓存、文件结果缓存和模型 continuation，并通知终端使旧草稿绑定失效；列出历史或无效修订不触发这些操作。派生会话使用新的会话授权集合，恢复同一会话保留本会话授权。文件内容快照仍可用于恢复后的分页及编辑核对。

## 独立边界

- `auth.py`：宿主凭据位置与存储后端策略，供模型运行时、终端和 JSON 入口共用。
- `runtime/enhancements.py`：活跃扩展实例；`infrastructure/modules.py`：环境安装；`cli/modules.py`：用户交互。这三个生命周期分别维护。
- `agent/report.py`：当前任务的文件基线、命令、用量与输出证据，不成为执行恢复的权威。
- `tools/workspace.py`：运行隔离状态、缓存容器、共享的工作区遍历及 Git 信息；文件缓存失效规则由 `files.py` 维护。缓存命中返回完整的限长结果及快照证据，不根据文件未变化来假设原文仍在模型上下文中。
- `tools/outputs.py`：输出截断、脱敏流存储与分页，供文件、shell 和 runner 共用。
- `cli/audio.py` 隔离可选原生设备依赖；该模块不再持有终端对象或操作草稿、录音浮层。
- `cli/tool_preview.py` 提供脱敏、控制字符清理及有遍历上限的预览，供终端和无界面 `core_host` 共用，避免无界面入口加载完整 UI。
- `cli/i18n.py` 是命令与展示共用的轻量文本选择入口；`cli/outputs.py` 完整处理任务报告及证据分页，两者不访问终端私有状态。
- 原子文件写入与配置持久化继续作为基础设施。输入队列和草稿辅助类属于终端流程内部，已并回所有者。

业务模块不导入 CLI。工具集合在 runner 的组装点定义，`tools/__init__.py` 不通过导入全部工具来建立隐式初始化链。规划协议与交互规则由 Session 提供，上下文模块负责将它们放入模型请求。

## 内部导入迁移

旧内部模块已删除，没有纯转发兼容文件。仓库内消费者和测试已迁移；直接引用这些内部 Python 路径的外部调用方按下表更新。

| 原位置 | 当前位置 |
| --- | --- |
| `agent/planning.py`、`clarification.py`、`dialogue.py`、`session_store.py` | `agent/session.py`；回复处理改为 Session 方法 |
| `agent/prompts.py`、`projection.py` | `agent/context.py`；规划专属协议和指令在 Session；提示构建函数显式接收工具集合 |
| `tools/coding.py` 的 `read`、`edit`、`Edit` | `tools/files.py` |
| `tools/coding.py` 的 `bash` | `tools/shell.py` |
| `tools/coding.py` 的 `Question`、`ask_user` | `agent/session.py` |
| `tools/coding.py` 的 `CODING_TOOLS` | `agent/runner.py` |
| `core_result(result)` | `result.to_tool_result()` |
| `approval_rules.py`、`tools/auto_review.py` | `permissions.py` |
| `runtime/manager.py`、`settings.py` | `runtime/models.py` |
| `tools/builtin/files.py`、`changes.py` | `tools/files.py` |
| `tools/builtin/shell.py` | `tools/shell.py` |
| `tools/builtin/workspace.py`、`builtin/cache.py` | `tools/workspace.py`；文件签名与校验器在 `files.py` |
| `tools/artifacts.py`、`output_budget.py` | `tools/outputs.py` |
| `cli/commands/auth.py`、`runtime.py` | `cli/commands/providers.py` |
| `cli/commands/language.py`、`permissions.py` | `cli/commands/settings.py` |
| `cli/commands/modules.py` | `cli/modules.py` |
| `cli/commands/types.py` | `cli/commands/__init__.py` |
| `cli/agent_adapter.py` 的 `report_text` | `cli/outputs.py` |
| `cli/prompt_queue.py` | `cli/main.py` 的私有 `_PromptQueue` |
| `cli/drafts.py` | `cli/ui.py` 的私有调度器、草稿目标和绑定器；调用方使用 `TerminalInterface` 的方法 |
| `cli/audio.py` 的 `BoundAudioInput` | `cli/ui.py` 的私有录音绑定器，由 `TerminalInterface.bind_audio()` 创建 |
| `cli/audio.py` 的 `_capture_pcm16` | `cli/audio.py` 的 `capture_pcm16`，作为设备采集边界供 UI 调用 |

新增或移动源码后，strict editable 开发环境需要执行 `uv pip install --no-deps -e .` 刷新静态链接；无需更新运行依赖。

## 行为与验证

命令名称、CLI/JSON 入口、持久化字段、工具参数和 Penhin 插件契约保持原有行为。四个内置工具的 descriptor、version 和 fingerprint 均与第二轮基线逐值一致，移动声明不使已有工具审批失效。规划批准、澄清回答和工具授权仍有独立语义。

修复了一处原有恢复问题：计划批准已经保存、尚待续跑时，拒绝新任务不再提前创建新报告。新增真实持久化回归验证原报告及基线保留，继续执行不重复追加回复或执行工具；另一项验证模型已完成回复而审批状态保存失败时，重启直接恢复审批页面，无新增模型调用。

第二轮验证：

- 全量测试：468 项通过，包含上述两项新增恢复测试。
- 跨重构恢复：用第二轮基线创建 bash、edit、ask_user 和规划的待处理会话，再用新实现及原请求 ID 继续，四类均完成；请求标识与工具指纹保持一致。
- 构建及安装：sdist 和 wheel 构建成功，wheel 中的 40 个 Python 文件与当时源码逐字节一致，无退役模块残留。
- 隔离安装验证：在源码目录外安装 wheel，入口、延迟导入、结果映射、可选模块目录，以及审批、拒绝、过期编辑和执行中断核对均通过。

第三轮集中终端内部实现，删除 `prompt_queue.py`、`drafts.py`，录音绑定器归入 UI。队列及输入循环保持同一所有者；草稿和录音交互不再跨文件读写终端私有状态。移除了只有赋值、没有读取的 `status_queue`，UI 不再接收队列对象。

整理时修复 Ctrl-Q 恢复队列覆盖现有草稿、污染临时提问回答的问题。恢复前检查当前是否为可接收输入的普通草稿，再将排队内容与未发送草稿合并；提问、录音和等待认证期间不取走队列。

第三轮验证：

- 基线 468 项测试通过；最终 472 项通过。新增四项真实终端交互回归先复现失败，再验证草稿保留、恢复项不执行、临时提问不串入命令，以及录音和等待认证期间队列保留。
- 草稿、音频、队列、UI 和终端韧性相关的 99 项定向测试通过，含 UI 线程调度、身份及版本校验、取消时等待设备关闭；音频测试使用设备替身，不涉及真实麦克风。
- sdist / wheel 构建及源码目录外的隔离安装验证通过；wheel 与当前 38 个 Python 源文件逐字节一致，无已删除模块残留。

## 维护方式

从要改变的行为找到上表中的所有者。该行为的声明、校验、状态与操作优先放在一起；终端只负责交互，runner 只负责执行资源和编排。私有辅助类默认与所有者放在同一文件，独立文件需要有实际共享用途、依赖隔离或独立维护理由。允许职责连贯的文件变长，避免用转发层或跨文件访问私有字段来维持表面上的拆分。

本轮按以下修改场景检查边界：

| 修改场景 | 应集中查看的位置 |
| --- | --- |
| 改变排队顺序、退出时停止消费或取回未执行输入 | `cli/main.py`：队列及 worker 都在此处 |
| 改变草稿有效期、版本冲突或跨线程更新规则 | `cli/ui.py`：状态、检查、绑定器和线程调度都在此处 |
| 改变录音时的输入、浮层、取消或关闭行为 | `cli/ui.py`：录音绑定器和终端状态都在此处 |
| 改变设备选择、PCM 数据或原生设备错误处理 | `cli/audio.py`：不需要理解终端内部状态 |

测试通过验证行为保持；上述场景是否需要跨文件追踪同一组内部状态，才是职责集中程度的验收依据。

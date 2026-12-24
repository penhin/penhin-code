# Penhin Code 开发指南

Penhin Code 是围绕 [Penhin 内核](https://github.com/penhin/penhin) 运行的本地 coding CLI。Penhin 负责模型调用、工具执行、会话、等待恢复、认证和插件运行。penhin-code 提供终端交互、编码工具、工作区规则和规划流程。

## 从源码运行

需要 Python 3.11+、Git 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。安装已发布版本和日常操作见[使用指南](usage.md)。

从源码运行时，克隆本仓库即可。需要修改 Penhin 内核时，请参考[同时开发内核](#同时开发内核)。

```sh
git clone https://github.com/penhin/penhin-code.git
cd penhin-code
uv sync
# 可选：浏览增强模块。默认选中取消，回车即可跳过。
uv run penhin module
uv run penhin
```

uv 会创建 `.venv`，从 PyPI 自动安装 `penhin[providers,keyring]>=0.1.2,<0.2` 及其它依赖。开发和运行测试时使用 `uv sync --extra dev`。

也可以使用 pip。在克隆后的本仓库目录创建并激活独立虚拟环境，然后安装 CLI。

```sh
python -m venv .venv
# 激活环境后：
python -m pip install .
penhin
```

Penhin 作为独立包发布到 [PyPI](https://pypi.org/project/penhin/)，其他项目也可以通过包名和版本范围依赖它。依赖没有本地路径或 Git 提交覆盖。两个项目的 Python 导入名分别是 `penhin_code` 和 `penhin`。

### IDE 与源码导入

两个项目都把 `src/` 映射到各自的导入包名。setuptools 默认 editable 安装可能使用动态 import hook，Python 可以运行，但 Pylance/Pyright 无法解析这些路径。uv 已为 CLI 配置 `editable_mode=strict`。使用 pip 开发 CLI 时，在上面的安装命令中把 `.` 换成 `--config-settings editable_mode=strict -e '.[dev]'`。这种方式生成静态分析器可读取的路径和源码链接。默认安装的 Penhin 是虚拟环境中的普通包。

VS Code 的仓库配置默认使用本仓库的 `.venv`。如果之前选过其他解释器，请执行 `Python: Select Interpreter`，选择当前仓库的 `.venv`，再执行 `Python: Restart Language Server`。单独打开 Penhin 内核仓库时，按其 README 创建它自己的 `.venv`。

strict 模式下，编辑已有文件会立即生效。新增或重命名模块后，需要刷新源码链接。

```sh
uv sync --extra dev --reinstall-package penhin-code
```

使用 pip 时重新执行上面的 editable 安装命令。开发期间保留 `build/__editable__.*`。删除 `build/` 后也需要重新安装。

### 同时开发内核

需要联调本机 Penhin 源码时，在本仓库目录中一次安装两个项目。下面假设 `../penhin` 是包含所需接口的内核源码目录，已有虚拟环境时跳过第一行。

```sh
uv venv
uv pip install --config-settings-package penhin:editable_mode=strict -e '../penhin[providers,keyring]' -e '.[dev]'
uv run --no-sync penhin
uv run --no-sync python -m pytest -q
```

这里的路径可换成任意 Penhin checkout。新增内核模块后重新执行 editable 安装。联调期间使用 `--no-sync`。执行 `uv sync --extra dev` 会恢复包索引中的依赖。升级内核时，先发布 Penhin 新版本，再按接口兼容性调整本仓库的版本范围，运行 `uv lock --upgrade-package penhin` 并完成测试与 wheel 检查。

## 编码工具与审批

基础编码工具为 `read`、`edit`、`bash`、`ask_user`，均使用原生 `penhin.Tool`，参数 Schema 与执行校验由同一个 Pydantic 模型生成。`read(path=".")` 列出文件，`pattern="**/*.py"` 筛选文件名，`query="文本"` 搜索内容，自动排除内部文件。`edit(edits=[{path,snapshot_id,old,new}], creates=[{path,content}])` 可在同一次审批中修改和新建多个文件，保留单文件 `path/old/new` 精确替换。审批显示文件列表、增删行数和 unified diff。过长的 diff 可通过输出引用回看。执行时重新校验快照，新建路径若已存在则拒绝覆盖。整批预检后再写入，普通写入异常会回滚已写文件，多文件修改不保证系统崩溃时的事务原子性。

普通文件每次默认读取 200 行，可用 `limit` 指定最多 2000 行，仍受输出字节上限约束。按需用 `next_offset` 和 `snapshot_id` 续读。重启后，路径和文件内容仍与快照匹配时可以直接续读。

多个关键词可以合并成一次 `read(path="app.py", query=["start", "stop"])`。任意一个关键词命中就返回该行，一行只出现一次。`query="start|stop"` 仍按字面文本匹配。搜索单个小文件时，若返回了 `snapshot_id`，可直接用它编辑。同一批中同一文件的每处修改都填入该文件的初始快照号。下一次编辑可直接使用上次结果 `data.change_set` 中对应文件的新快照号。若有其他程序修改了文件，旧快照仍会触发冲突。

`auto-review` 自动通过已识别的常见检查和简单组合命令，例如 `ls; wc -l README.md`、`find . -type f -not -path '*/.git/*' | head -50`、`python3 -m unittest -q`。检查参数而非只看命令名：`sed -i`、`find -delete`、`rg --pre` 等仍需要人工确认。文件变更显示批量 diff，未知或复杂 Shell 保留审批。不再直接拒绝 `edit`。`default` 保留逐次审批，`full-access` 跳过工具审批。规划门禁和确定的工作区限制始终生效。

Shell 在审批前与执行前使用相同预检，拒绝时给出具体路径和可行下一步。扫描忽略目录与受保护资源分开处理：排除模式和搜索文本不会被当作文件访问，`/dev/null` 可作输出目标，凭据和内部会话文件仍受保护。预检只理解有限命令语法。脚本、展开、heredoc 等不能据此证明安全，审批不是操作系统沙箱。

`ask_user` 接受 0–3 个真实候选项，空列表直接输入文本，其余情况按实际数量添加“其它”。原来的三选项仍使用 1–3 和 4。回答不授予工具权限。工具 Schema 更新后，旧契约的待执行调用由内核拒绝并要求重新提出，不绕过契约校验。

命令日志、过长 diff 和大工具结果由宿主保存在 `.penhin/outputs/`。恢复核对界面可查看相关命令日志，使用“下一页”和“返回”阅读，日志与导航同时显示。模型使用 `read(path="output:...", offset=1, limit=16000)` 读取。跟随 `next_offset` 可继续读取，偏移是 UTF-8 字节位置，文件读取仍使用行号偏移。引用可以跨 CLI 重启使用，不会开放任意内部状态文件的读取权限。

`bash` 契约版本 5 增加 `tail_lines`。行数限制在日志脱敏、保存后分别作用于两路预览。`meta.truncated` 表示预览有截断，`storage_truncated` 表示对应日志达到保存上限。命令报告保留原始 Shell 的 `returncode` 和进程状态。常见测试命令把输出送入管道时，报告和工具结果的 `meta` 都标记 `test_pipeline`。管道返回 0 时，工具返回 `unverified_test_exit` 和下一步建议。非零退出、超时和取消沿用原有语义。识别只用于诊断，不改写命令、不影响授权，也不会自动重放。

每次新建工具审批，`waiting.payload.reason` 记录原因，`report.approval_reasons` 按原因累加。默认 Shell 审批计入 `bash.default`，自动复核转人工时使用 `bash.` 加复核原因，例如 `bash.compound_or_unsupported`。文件写入和插件调用分别计入 `edit` 和 `plugin`。记忆建议由终端单独确认。已放行、预检阻止、澄清问题和重复展示均不计入。

指定校验的工具契约包含实际 Shell 路径和命令。无参数的 `run_required_check()` 复用 Shell 预检、审批、执行和报告链路。编辑、读取或命令连续失败两次时，宿主会拒绝下一次完全相同的调用并提示排查。相同命令改变输出行数也算重试。用户明确拒绝的同一操作在本轮保持拒绝，新用户请求开始新的报告。

宿主启用内核的 64 KiB 工具结果预算。包括插件在内的超大结果保存为本地输出，模型收到有限预览和引用，并保留原来的错误状态。普通运行和审批/澄清恢复使用相同的上下文超限处理：压缩后继续已提交的执行，不重新提交问题、批准或重跑已完成工具。上下文数字是宿主投影估算，插件变换可能增加内容。内核在全部变换完成后执行最终预算检查。`/status` 重新估算当前会话，并显示最近的模型用量和压缩前后估算。`/chat compact [提示]` 对已完成的单轮对话也可摘要，超长历史按摘要模型的预算分段处理，未完成请求和工具交换保持完整。成功后显示压缩前后数字并刷新状态栏。摘要失败或取消时保留原历史。

会话名称、规划和澄清通过内核 `update_metadata()` 保存。旧会话中已有的上下文隐藏标记仍会在投影和压缩时生效。

## 插件与增强模块

### 开发与部署边界

| 层次 | 责任 |
| --- | --- |
| Python 环境及部署工具 | 用 pip 或 uv 准备、升级和卸载实现包及其依赖 |
| Penhin | 发现与加载扩展、校验贡献、注册工具和命令、管理生命周期 |
| penhin-code | 提供独立模块选择入口与能力开关，定义应用扩展边界，将贡献接入流程和终端，实现宿主资源接口 |

当前能力名称使用 `penhin.plugins` entry point 的稳定名称，例如 `voice-input`。其值指向内部工厂 `penhin_asr:create`，分发包名为 `penhin-asr`。首版一个公开能力名称启用一个 Plugin 实例，宿主不维护逐个插件的映射表。普通能力入口仅接受环境中已发现的名称，不接受 `module:factory`。包作者应让命令命名空间同样表达用户能力。

这一映射是当前界面的简化，不是 Penhin 对插件的通用定义。插件可以面向某个项目或领域。复用要求宿主支持相同契约，不要求每个插件适配所有 Penhin 应用。第三方实现不必先进入 Penhin 或官方插件仓库。项目也可以公开自己的资源契约。目前自定义资源类型可用于 `Command` 调用，`contributions` 仍仅接受 `Command`，任意项目扩展点尚未完成。

`penhin module list` 展示宿主维护的可选安装目录。会话内 `/module list` 同时列出安装目录和环境中已发现的能力，包括用户自己的实现。列表每项只有名称和简介，`/module list --json` 可读取详细安装与启用状态。`--list-capabilities` 仅列环境中的能力名称。`penhin modules` 保留为终端入口别名。安装目录不限制扩展接入，也不构成来源认证或适配保证。显式启用时才校验贡献和资源要求。职责、现状与后续边界见[插件边界说明](architecture-design.md#7-插件的三方职责与依赖方向)。

开发调试可显式使用启动参数 `--plugin <entry-point 或 module:factory>`。该参数不出现在普通帮助中。交互入口已移除底层 `/plugin` 管理命令。通过开发入口直接激活的对象不冒充由能力开关启用的项。

工具名和命令注册仍由 Penhin 管理。完整插件接口见 [Penhin 的 Plugin 说明](https://github.com/penhin/penhin#plugin)。异步回调在同一个宿主事件循环运行。默认权限下工具等待审批，用户可选择仅批准本次或在本会话批准相同工具契约与参数。`full-access` 下允许执行，规划限制始终生效。停用后，尚未批准的旧调用不能继续执行。退出时先排空正在运行的工作，再清理扩展与模型连接。

插件是可信的进程内 Python 代码，权限钩子和工作区检查不构成操作系统沙箱。激活只作用于当前进程。恢复涉及插件的会话时，需再次显式提供相同插件。

从 `0.1.2` 起，插件可以提供命令。命令名为 `/<Plugin.name>:<Command.name>`，例如 `/voice-input:transcribe`，帮助与补全随启用、停用更新。参数用 shell 引号拆分。命令返回的字符串仅作为本地提示。执行命令不自动请求模型、不写入会话工具记录。执行中或同步工作尚在取消排空时，启停操作会收到忙碌诊断。Esc 可取消当前调用。

交互终端的 `DraftEditor.read()` 返回文本和 revision，`replace(text, expected_revision=...)` 只更新原普通草稿。用户编辑产生冲突，提交、切换会话、进入凭据/问答/选择输入、取消或退出会使旧绑定失效。插件不能写入这些特殊输入。回填后仍需用户编辑并按 Enter 提交。能力不可跨调用保存。

无 UI 的 `--once` 支持无需交互资源的本地命令，但在 startup 前拒绝需要 `DraftEditor` 的实现。JSON 入口不提供命令处理器或草稿能力，工具类增强仍可使用。草稿插入与引用实现已移到 penhin-plugins 的 `tests/fixtures/`，仅用于开发验收，不在正式插件目录中。

公共契约与完整生命周期见 [Penhin 的 Plugin 说明](https://github.com/penhin/penhin#plugin)，设计及各阶段验证证据见 [架构设计与实施计划](architecture-design.md)。

### 历史可见性与中断恢复

Penhin Code 通过 Penhin 0.1.2 的 `Agent(project_history=...)` 统一排除隐藏轮次，覆盖主请求、手动和自动摘要。工作区指令和项目记忆只随主请求注入。旧检查点仍保留原始内容。

插件工具在外部写入可能已生效、无法确认结果时可抛出 `penhin.ToolOutcomeUnknown`。终端沿用中断核对流程。JSON 调用会以 `InterruptedTool` 停止，使用原会话的 `--status` 查看调用 ID，核实后用 `--resolve` 记录结果，再单独继续会话。普通超时仍按工具错误处理。

### 语音模块验收

语音实现处于未发布实验阶段，目标平台为 Linux x86_64 / CPU。它使用通用 `AudioInput` 和同一 `DraftEditor`，识别器来自独立 `penhin-asr` 包。原“按住说话、松开结束、实时部分结果”需求仍未完成。当前终端路径为显式命令开始、Enter 结束、Esc 取消、最终文本回填。

安装和设备准备见[语音输入](usage.md#语音输入)。

此前验收使用的 WSL2 环境的 PortAudio 仅枚举 ALSA/OSS、输入设备列表为空，尚未完成现场麦克风验收。可复现的真人验收步骤和已完成的设备替身/真实本地文件识别证据分别记录在 ASR 文档与架构计划中，不以模拟设备测试替代真实录音。

## 代码边界与验证

源码放在 `src/`。安装后的 Python 包名为 `penhin_code`，发行包名为 `penhin-code`。以下路径均相对于 `src/`。

按行为选择修改和验证的位置。模型连接、配置、认证等共享模块直接放在根层。

| 想修改的行为 | 实现 | 离线验证 |
| --- | --- | --- |
| 单个会话执行、历史和上下文 | [agent](../src/agent/) | `python -m pytest -q tests/agent` |
| 多会话调度、交接、记忆和工作树 | [coordinator](../src/coordinator/) | `python -m pytest -q tests/coordinator` |
| 终端展示和命令交互 | [cli](../src/cli/) | `python -m pytest -q tests/cli` |
| 文件、搜索、Shell 和进程 | [tools](../src/tools/) | `python -m pytest -q tests/tools` |
| 评测题目、执行与评分 | [evals](../evals/) | `python -m pytest -q tests/evals` |

共享模块、打包和导入检查在 `tests/` 根层。离线模型与工具结果辅助函数在 `tests/helpers.py`，无窗口终端操作在 `tests/terminal.py`。完整回归运行 `python -m pytest -q`。仓库评测的固定 Git 快照仍使用快照当时的测试路径。

### 模块职责

| 模块 | 职责 |
| --- | --- |
| `penhin` 依赖 | Agent 执行、原生工具校验、会话存储、恢复、压缩、Provider、认证、插件运行 |
| `cli/` | `main.py` 管理输入队列、执行事件展示和交互续跑，`ui.py` 管理展示、界面语言、配色、状态栏、草稿及录音交互。`reply.py` 负责回复排版和文件跳转，`tool_preview.py` 提取工具卡片所需的预览信息。`audio.py` 隔离设备采集，`modules.py` 负责模块管理对话，`outputs.py` 负责报告展示 |
| `cli/commands.py` | 命令声明、注册、补全，以及偏好设置和会话操作的小处理器。复杂登录与模型选择流程在 `cli/providers.py` |
| `agent/` | `session.py` 统一执行、规划、澄清、模型与历史切换及资源关闭，`context.py` 构建模型请求并管理历史压缩，`report.py` 记录本轮执行证据 |
| `coordinator/scheduler.py`、`coordinator/tasks.py`、`cli/threads.py` | 分别负责会话调度、任务依赖与定向消息、主对话中的进度和决定 |
| `coordinator/worktree.py`、`tools/workspace.py` | 管理可选的独立工作树、文件占用、跨进程写入互斥和专属输入范围 |
| `coordinator/project.py` | 按工作区读写项目偏好、近期会话标识和项目记忆，提供按主题读取决策的工具 |
| `tools/` | `files.py` 定义和执行 read/edit，`shell.py` 定义命令工具及限制，`processes.py` 选择 Shell、流式读取输出并清理前台进程，`workspace.py` 管理工作区及资源归属，`outputs.py` 管理工具输出 |
| `permissions.py` | 权限模式、决策、审批动作及标签、回复处理与会话授权。工具专属校验与预览归工具模块 |
| `interaction.py` | 终端与 JSON 共用的请求身份、选项显示、动作解析及序列化 |
| `models.py` | 模型目录、配置解析、客户端构建与切换，由 `ModelManager` 管理连接 |
| `modules.py` | 可选模块目录、安装、发现、启停和当前实例关联。安装与启用仍是独立操作 |
| `auth.py` | 宿主凭据位置与存储后端策略 |
| `config.py` | 用户偏好、配置位置与持久化 |
| `atomic_io.py` | 配置、报告和文件工具共用的原子写入 |

终端和 JSON 共用 `Session` 的完整操作与状态快照，不访问其执行内部对象。每次启动独立创建模型管理器并交给会话关闭。不存在命令执行后由入口补做模型同步的流程。

领域术语见 [CONTEXT.md](../CONTEXT.md)。工具、会话与插件的内核接口以 [Penhin 文档](https://github.com/penhin/penhin#readme)为准。

文件归属、合并依据和内部导入迁移见 [模块职责审计](module-responsibilities.md)。源码新增或移动文件后，strict editable 开发环境需执行 `uv sync --extra dev --reinstall-package penhin-code` 刷新安装映射。

Runtime、公开 API、模型与认证、结果契约及插件系统的分阶段设计与历史验收记录，见 [架构设计与实施计划](architecture-design.md)。当前宿主边界以模块职责文档为准。

```sh
uv sync --extra dev
uv run pytest -q
uv run python -m compileall -q src
uv build
# 从实际 wheel 新建隔离环境验证。core 路径不要求相邻：
python tests/wheel_smoke.py --core-wheel /absolute/path/penhin-0.1.2-py3-none-any.whl
```

离线测试覆盖主 CLI、跨进程审批/恢复、文件冲突、规划与澄清、原生插件生命周期和终端展示，无需真实账户或付费模型请求。

[任务评估指南](../evals/README.md)收录多会话协作、重启交付、单会话固定任务、仓库快照和性能基准。运行 `python -m evals --help` 查看入口，`python -m pytest -q tests/evals` 离线验证执行与评分。实模评估需要显式启动。复测结论和脱敏数据收录在[评测记录](evaluations/README.md)。

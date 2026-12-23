# Penhin Code

Penhin Code 是围绕 [Penhin 内核](https://github.com/penhin/penhin) 运行的本地 coding CLI。Penhin 负责模型调用、工具执行、会话、等待恢复、认证和插件运行；penhin-code 提供终端交互、编码工具、工作区规则和规划流程。

## 安装

需要 Python 3.11+ 和 Git。可用 [uv](https://docs.astral.sh/uv/getting-started/installation/) 直接运行 PyPI 上的 Penhin Code。

```sh
uvx --from penhin-code==0.1.2 penhin
```

从源码运行时，克隆本仓库即可。需要修改 Penhin 内核时，请参考[同时开发内核](#同时开发内核)。

```sh
git clone https://github.com/penhin/penhin-code.git
cd penhin-code
uv sync
# 可选：浏览增强模块；默认选中取消，回车即可跳过。
uv run penhin module
uv run penhin
```

uv 会创建 `.venv`，从 PyPI 自动安装 `penhin[providers,keyring]>=0.1.2,<0.2` 及其它依赖。开发和运行测试时使用 `uv sync --extra dev`。

也可以使用 pip。在克隆后的本仓库目录创建并激活独立虚拟环境，然后安装 CLI：

```sh
python -m venv .venv
# 激活环境后：
python -m pip install .
penhin
```

Penhin 作为独立包发布到 [PyPI](https://pypi.org/project/penhin/)，其他项目也可以通过包名和版本范围依赖它。依赖没有本地路径或 Git 提交覆盖。两个项目的 Python 导入名分别是 `penhin_code` 和 `penhin`。

### IDE 与源码导入

两个项目都把 `src/` 映射到各自的导入包名。setuptools 默认 editable 安装可能使用动态 import hook，Python 可以运行，但 Pylance/Pyright 无法解析这些路径。uv 已为 CLI 配置 `editable_mode=strict`；使用 pip 开发 CLI 时，在上面的安装命令中把 `.` 换成 `--config-settings editable_mode=strict -e '.[dev]'`。这种方式生成静态分析器可读取的路径和源码链接。默认安装的 Penhin 是虚拟环境中的普通包。

VS Code 的仓库配置默认使用本仓库的 `.venv`。如果之前选过其他解释器，请执行 `Python: Select Interpreter`，选择当前仓库的 `.venv`，再执行 `Python: Restart Language Server`。单独打开 Penhin 内核仓库时，按其 README 创建它自己的 `.venv`。

strict 模式下，编辑已有文件会立即生效；新增或重命名模块后，需要刷新源码链接：

```sh
uv sync --extra dev --reinstall-package penhin-code
```

使用 pip 时重新执行上面的 editable 安装命令。开发期间保留 `build/__editable__.*`；删除 `build/` 后也需要重新安装。

### 同时开发内核

需要联调本机 Penhin 源码时，在本仓库目录中一次安装两个项目。下面假设 `../penhin` 是包含所需接口的内核源码目录，已有虚拟环境时跳过第一行。

```sh
uv venv
uv pip install --config-settings-package penhin:editable_mode=strict -e '../penhin[providers,keyring]' -e '.[dev]'
uv run --no-sync penhin
uv run --no-sync python -m pytest -q
```

这里的路径可换成任意 Penhin checkout。新增内核模块后重新执行 editable 安装。联调期间使用 `--no-sync`；执行 `uv sync --extra dev` 会恢复包索引中的依赖。升级内核时，先发布 Penhin 新版本，再按接口兼容性调整本仓库的版本范围，运行 `uv lock --upgrade-package penhin` 并完成测试与 wheel 检查。

## 开始使用

进入目标项目，运行 `penhin`，首次使用输入 `/login`，选择 Provider 和模型，然后描述需求：

```text
帮我理解这个项目的结构，并找出测试入口。
```

```sh
penhin --workspace ./my-project
penhin --mode coordinator
penhin --once "解释这个项目的主要模块"
penhin --sessions
penhin --resume SESSION_ID
penhin --inspect-session SESSION_ID
```

`--provider`、`--model` 可覆盖本次选择。`--once` 执行一个输入，遇到审批或问题时仍会收集回答；无人值守脚本使用下文的 JSON 入口。

```text
/login                 登录或保存 API Key
/logout                删除已保存的凭据
/model                 选择模型和推理强度
/mode                  在 Solo 与 Coordinator 之间切换
/memory                查看或添加共享项目记忆
/permission <mode>     default、auto-review、full-access
/status                查看会话、模型、认证和上下文用量
/plan                  为下一条需求开启规划
/compact [提示]        压缩上下文，保留历史检查点
/tree [revision]       列出检查点，或恢复指定版本
/fork [revision]       从当前或指定版本派生会话
/rename <name>         为会话命名
/module                浏览增强模块，选择安装、启用或停用
/language [en|zh]      选择界面语言：English 或简体中文
/help                  查看全部命令
```

会话内直接输入 `module` 也会打开增强模块列表。输入框开头键入 `/` 可补全本地命令及 `skills/**/SKILL.md`。使用 ↑/↓ 选择候选项，Tab 接受当前候选而不提交；候选列表打开时 Enter 也先接受候选，再按 Enter 提交。Skill 使用 `/skill:名称`，可追加需求；每次模型请求会刷新工作区 skill 元信息与 `AGENTS.md`。这些业务上下文由宿主投影，原始会话由内核保存。

交互终端会实时显示工具调用和命令输出。本轮完成后，执行过程默认收起，保留耗时和最终回答。按 `Ctrl+O` 展开或收起最近一次执行记录，也可以点击任意一轮的耗时行。展开只查看记录，不会重新执行命令。耗时扣除了等待你答复的时间。长命令输出在终端保留末尾 8,000 个字符。`--once` 仍逐条打印执行过程。

界面默认英文。输入 `/language` 打开语言选择器，或用 `/language zh`、`/language en` 直接切换。选择保存在 `~/.penhin/config.json`，立即应用到命令简介、模块列表、菜单和界面提示，并在下次启动时沿用。模型回答和第三方内容保留原文。选择项按终端显示宽度截断，中文字符按实际占用列数计算。

`/login` 先选择“使用账号登录”或“使用 API 密钥登录”，再选择相应服务商；列表只显示服务商名称，不重复添加认证类型标签。`/model` 先选择模型，再选择该模型支持的推理强度。登录、模型选择和模块浏览中，Esc 返回上一步，最外层返回输入框；Ctrl-C 退出整个选择流程。只有完成选择才保存模型配置，返回不会改变当前模型。也可直接输入 `/model provider/model:level`。任务执行时按 Esc 取消；任务暂停后通过界面选择继续或保持暂停，无需额外命令。

认证使用 Penhin 的 `AuthService`，应用负责选择凭据位置：系统钥匙串使用 `penhin-code` 服务名，文件后端为 `~/.penhin/auth.json`。文件凭据是明文，首次选择该后端时会提示确认。内核优先读取已保存凭据，再读取环境变量；钥匙串不可用而环境凭据已设置时可直接运行。服务商 ID、名称与认证方式来自 `penhin.auth`，模型及能力数据来自 `penhin.models`；宿主只负责交互和翻译提示。现有 Anthropic、OpenAI、OpenAI Codex、Google Gemini、DeepSeek 的内置清单按 2026-12-03 的官方资料核对，OpenAI API 与 Codex 分别使用各自支持的模型清单。自定义模型 ID 也可使用。

## Solo 与 Coordinator

首次进入工作区默认使用 **Solo**。你直接和一个编码 Agent 对话。输入 `/mode coordinator` 或启动时运行 `penhin --mode coordinator`，进入这个工作区的长期主对话。交互终端记住上次选择。普通 Solo 启动仍会新建会话，`--resume ID` 可以恢复指定会话。`--once` 和 `penhin-core` 继续面向单会话执行。

在 **Coordinator** 里可以直接说「检查登录失败的原因，同时查一下 CI 为什么变红」。Coordinator 在主对话回答简单问题、阅读项目文件，按需要查看本工作区的 Solo 历史，自动决定为哪些工作新建或复用子对话。你可以持续补充需求，无需自己创建、命名或切换子对话。

**子对话**是一段可以保存、恢复的独立会话。**子 Agent** 在其中执行具体工作，有独立的模型连接和工具审批。同一个子对话可以先排查问题，再根据你的追问修改代码。即便前一次执行实例已经退出，下一次也能接着这段历史工作。

### 用一句话安排多项工作

比如「分别检查登录接口和前端表单，等两边都查完，再独立复核登录流程。都要兼容旧客户端。」Coordinator 可以把三个任务放在同一组。接口和表单可以同时排查，复核行会显示正在等哪几项。前置结果齐全后，宿主自动启动复核，等待期间不占用执行名额。你仍然可以在主对话里继续说话。

| 你可以这样说 | Coordinator 的处理方式 |
| --- | --- |
| 登录排查也看一下 Cookie | 把补充要求送到原来的子对话。尚未开工时合并到任务中，运行中则等本轮结束后接着做，后续复核会等补充工作结束 |
| 登录问题查得怎么样了？ | 查看相关会话并汇报进展 |
| 展开登录排查的详细对话 | 在当前界面展示子会话、工具输入输出和本轮文件变化，之后可以说「收起详情」 |
| 接下来优先查 CI | 将排队中的 CI 任务移到队首，仍会等待必要的前置任务 |
| 登录那项先停一下 | 暂停等待前置任务、排队中或运行中的工作 |
| 继续刚才的登录排查 | 恢复任务或重新显示待处理的决定。执行结果不确定时，先请你核对 |
| 登录问题已经解决，可以归档了 | 把已完成的子对话移出最近列表，保留历史 |
| 上次归档的登录问题又出现了 | 按名称或之前的请求查找历史，确认相关后在原来的子对话里继续 |

Coordinator 可以看到最近更新的最多 8 个子对话的名称和状态。重启后会从会话记录重新读取状态。更早的工作可以按名称和可见的请求内容查找。只有已结束且没有待处理工作的受管子对话可以归档。你也可以要求只取消归档，保留现状。

一组可包含 2 到 12 个任务，共享一份简短的背景和约束。后续任务会收到直接前置任务的限长答复和执行计数。同组成员也能按任务名称发送简短消息，收件方在下次请求模型时读到。主对话的完整历史和其他任务的工具记录不会自动复制过去。

任务暂停、等待答复、执行异常、用户拒绝操作或执行者明确报告受阻时，依赖它的任务会继续等待。前置任务交回正常答复即可解除依赖。是否达到了业务目标仍需要核对，可以像上面的例子一样专门安排独立复核。简单修复通常用 Solo 更省模型调用。

### 查看进度与处理决定

任务行原地更新状态和当前操作。可以要求展开或收起子会话详情。查看详情不会触发模型请求、继续任务或批准操作。同组任务正常推进时，Coordinator 合并汇报结果。问题、审批和异常会及时呈现。

子会话本轮结束后，Coordinator 会收到子 Agent 的答复，以及宿主统计的命令数、非零退出数、工具失败数和工作区变更文件数。这些数字记录整个过程，可能包含已经修好的失败，也可能包含其他会话的文件变化。主动停止后台服务产生的退出码不计入非零退出数。展开详情可以核对具体操作。

子 Agent 的普通问题会先交给 Coordinator。已有明确答复时，Coordinator 可以直接转达。需要你决定时，主对话会显示具体问题。权限审批由终端直接展示，写入前可查看差异。每次选择只对应当前任务的请求。按 Esc 可以稍后处理，之后说「继续登录排查」即可重新打开请求。说「继续」不会批准写入。

### 项目记忆

固定约定适用于每个任务。只在特定情境下有用的决策可以按主题保存。Coordinator 和子任务默认收到固定约定及主题名，需要时再读取相关主题的正文。普通 Solo 会话继续读取 `AGENTS.md`，不会自动收到项目记忆。

| 输入 | 效果 |
| --- | --- |
| `/memory` | 查看当前工作区的固定约定和主题内容 |
| `/memory 提交前运行测试` | 添加一条固定约定 |
| `/memory --set 导出格式 = 保持旧版字段名` | 保存一个主题，使用同名主题可以更新内容 |
| `/memory --forget 导出格式` | 删除这个主题，保留其他项目记忆 |
| `/memory --clear` | 清空固定约定和所有主题 |

你也可以直接在主对话里说明长期偏好。Coordinator 会判断是否值得保存，并按当前权限模式处理写入。默认模式会先请求批准。子任务只能读取项目记忆，汇报也不能修改记忆或归档子对话。更新或删除记忆不会改写之前的聊天记录。项目偏好、记忆和近期子对话的标识保存在会话目录下按工作区区分的 `.project-*.json` 中，请勿存放密钥。

### 模型与本地运行

子 Agent 默认跟随主对话的模型，`/model worker` 可以单独选择，`/model worker default` 恢复跟随。切换模型不影响正在运行的请求。每个子任务和主对话的汇总都会产生模型用量。

同一终端最多同时执行 4 个子任务。读取和分析可以并行，同一进程内同一工作区的内置编辑和前台 Shell 依次执行。若另一个会话仍有后台命令运行，须先停止该命令才能写入。子 Agent 暂停或结束时会清理自己启动的后台命令。多个会话共享真实文件，写入锁无法约束另一个终端、外部程序或插件直接进行的修改。任务报告中的变化也可能来自其他会话。

输入 `/mode solo` 回到上次的 Solo 会话。若该会话正在工作或仍有待交付的分组任务，会新开一个。已分配的任务继续执行，结果和待处理请求会等你输入 `/mode coordinator` 回到主对话后再处理。关闭终端时停止本机执行，保留排队的任务和运行检查点。再次打开 Coordinator 会列出未完成的任务，告诉它想继续哪项即可。暂停的任务不会自动重跑。子 Agent 使用内置编码工具，临时授权和插件实例不会从主对话继承。

## 工具、规划与恢复

内置工具为 `read`、`edit`、`bash`、`task_output`、`task_stop`、`ask_user`，均使用原生 `penhin.Tool`，参数 Schema 与执行校验由同一个 Pydantic 模型生成。`read(path=".")` 列出文件，`pattern="**/*.py"` 筛选文件名，`query="文本"` 搜索内容，自动排除内部文件。`edit(edits=[{path,snapshot_id,old,new}], creates=[{path,content}])` 可在同一次审批中修改和新建多个文件，保留单文件 `path/old/new` 精确替换。审批显示文件列表、增删行数和 unified diff；过长的 diff 可通过输出引用回看。执行时重新校验快照，新建路径若已存在则拒绝覆盖；整批预检后再写入，普通写入异常会回滚已写文件，多文件修改不保证系统崩溃时的事务原子性。

`auto-review` 自动通过已识别的常见检查和简单组合命令，例如 `ls; wc -l README.md`、`find . -type f -not -path '*/.git/*' | head -50`、`python3 -m unittest -q`。检查参数而非只看命令名：`sed -i`、`find -delete`、`rg --pre` 等仍需要人工确认。文件变更显示批量 diff，未知或复杂 Shell 保留审批；不再直接拒绝 `edit`。`default` 保留逐次审批，`full-access` 跳过工具审批；规划门禁和确定的工作区限制始终生效。

Shell 在审批前与执行前使用相同预检，拒绝时给出具体路径和可行下一步。扫描忽略目录与受保护资源分开处理：排除模式和搜索文本不会被当作文件访问，`/dev/null` 可作输出目标，凭据和内部会话文件仍受保护。预检只理解有限命令语法；脚本、展开、heredoc 等不能据此证明安全，审批不是操作系统沙箱。

`ask_user` 接受 0–3 个真实候选项，空列表直接输入文本，其余情况按实际数量添加“其它”；原来的三选项仍使用 1–3 和 4。回答不授予工具权限。工具 Schema 更新后，旧契约的待执行调用由内核拒绝并要求重新提出，不绕过契约校验。

运行结束默认显示“本轮结束”、文件变化和命令退出情况，不将模型结束回复或退出码 0 当作任务成功。回答会说明实际核验范围，数据任务应检查规则顺序、计数及反例；这不保证模型生成的结果始终正确。

`bash` 用于执行命令与检查，`timeout_seconds` 默认 300 秒，可设置到 86400 秒，表示命令从启动起的总运行期限。前台 stdout/stderr 持续读取、脱敏并展示，结果保留有限尾部；每路输出最多保存 32 MiB，达到上限会明确返回 `storage_truncated`。内存使用不随总日志量增长。超时或取消会清理命令进程；POSIX 使用独立进程组，Windows 使用进程树终止，主动脱离进程组的程序不属于这个清理保证。`bash` 工具契约升为版本 3，旧版本待审批调用需重新提出。

开发服务器、watcher 等长命令可显式使用 `bash(command="npm run dev", run_in_background=true, timeout_seconds=3600)`。工具启动进程后立即返回 `task_id`，Agent 可继续修改文件、调用接口或运行测试；`running` 只表示进程仍运行，服务就绪需要另外验证。此接口参考 [Claude Code 的后台 Bash](https://code.claude.com/docs/en/tools-reference#background-commands)。

- `task_output(task_id="...")` 查看状态、当前输出尾部、退出码和日志引用；`timeout_seconds=0..30` 可等待完成，等待期限不会终止进程。不传 `task_id` 列出当前宿主的任务。
- `task_stop(task_id="...")` 停止该任务并回收普通子进程，可重复调用。`auto-review` 下停止本宿主持有的任务无需再审批；`default` 下仍询问。普通执行期间查询不要求审批，规划期间仍只允许 `read` 和 `ask_user`。
- 后台日志持续脱敏保存，查询时通过工具结果展示，不异步插入其它回复。使用 `read` 及其偏移读取日志；状态分别为 `running`、`completed`、`failed`、`stopped`、`timed_out`，结束后保留真实退出码。

后台任务归当前 CLI 进程所有，可跨普通对话轮次以及 `/fork`、`/tree` 继续运行；命令记录始终更新启动它的原始任务报告。取消一次输出等待或之后的模型回复不会停止已返回句柄的任务；显式停止、达到总运行期限或正常关闭宿主会清理它。`--once` 和 JSON 入口退出时也会停止后台任务，不能用不同 CLI 进程继续操作旧句柄。日志引用可以跨重启读取，旧任务编号则明确报不可用，不自动重新执行命令。宿主最多保留 64 个后台任务句柄，达到上限时淘汰最早的已结束任务；全为运行中时拒绝继续启动。

命令日志、过长 diff 和大工具结果由宿主保存在 `.penhin/outputs/`。恢复核对界面可查看相关命令日志，使用“下一页”和“返回”阅读，日志与导航同时显示。模型使用 `read(path="output:...", offset=1, limit=16000)` 读取；跟随 `next_offset` 可继续读取，偏移是 UTF-8 字节位置，文件读取仍使用行号偏移。引用可以跨 CLI 重启使用，不会开放任意内部状态文件的读取权限。

宿主启用内核的 64 KiB 工具结果预算。包括插件在内的超大结果保存为本地输出，模型收到有限预览和引用，并保留原来的错误状态。普通运行和审批/澄清恢复使用相同的上下文超限处理：压缩后继续已提交的执行，不重新提交问题、批准或重跑已完成工具。上下文数字是宿主投影估算，插件变换可能增加内容；内核在全部变换完成后执行最终预算检查。`/status` 重新估算当前会话，并显示最近的模型用量和压缩前后估算。`/compact [提示]` 对已完成的单轮对话也可摘要，超长历史按摘要模型的预算分段处理，未完成请求和工具交换保持完整。成功后显示压缩前后数字并刷新状态栏；摘要失败或取消时保留原历史。

`/plan` 只能由用户开启。规划期间只允许 `read` 和 `ask_user`，包括插件在内的其它工具都会被拒绝。模型通过问题完善需求，随后展示完整计划；回答问题不等于批准实施。选择「实施计划」后自动继续，工具调用仍遵守当前权限。选择「计划有问题」后可输入反馈，再次等待完整计划批准。

澄清支持三项建议及自由文本。问题、逐项答案、规划反馈和批准随内核会话保存；取消输入后可以恢复。执行前保存检查点，执行结果未能确认时不会盲目重跑。

所有入口共用 `.penhin/core-sessions/`，可用 `--state-dir` 覆盖。恢复时校验工作区身份。`/tree` 使用内核的数字 revision；恢复或派生对话不会撤销文件、Shell 等外部副作用。

执行中取消可能留下结果待核对的工具。恢复界面展示调用和已保存的命令输出，用户检查实际结果后选择记录成功或失败，也可暂不处理。记录本身不重跑工具；随后明确选择继续，默认保持暂停。旧任务尚待继续时输入的新需求会回到草稿，等待再次发送；无交互输入框时会明确显示该文本尚未发送。JSON 入口保留 `--resolve`。任务报告保存在工作区 `.penhin/reports/`，报告引用通过会话 metadata 提交；日志与报告不随 `--state-dir` 移动。报告比较任务开始时与暂停/结束时的文件内容，单列 Git 中原有修改，记录执行命令、退出码、失败项和模型用量。它表示本轮期间观察到的变化，不把外部编辑自动归因于 Agent，也不承担执行恢复的事实来源；以 Penhin 会话状态为准。

会话名称、规划和澄清通过内核 `update_metadata()` 保存。旧会话中已有的上下文隐藏标记仍会在投影和压缩时生效。

交互命令中的 `/workspace`、`/session`、`/auth` 已合并到 `/status`；内部诊断命令 `/circuit` 已删除。增强能力统一使用 `/module`，原 `/capability` 不再注册。

## 可选增强能力

penhin-code 的基础安装不包含语音识别等可选增强模块，所有增强默认关闭。每个模块以独立包交付自己的实现和依赖；用户可以选择官方实现，也可以通过已有扩展入口接入自己的工作流。官方维护不意味着默认安装或默认启用。

会话内输入 `module` 或 `/module`，通过方向键选择增强能力，Enter 确认，Esc 返回上一页；在模块列表按 Esc 返回输入框。也可以在启动会话前运行：

```sh
penhin module             # 打开模块列表，默认取消
penhin module list        # 查看模块名和一句简介
penhin module list --json # 读取包含安装状态的模块目录，不导入实现
```

选择器每项只显示一行模块名和简介，例如 `voice-input  Transcribe speech into your draft`，中文界面显示 `voice-input  将语音转写到草稿`。选中后再展示状态和安装内容，确认安装后调用当前虚拟环境的 pip；没有 pip 时使用 uv，并明确指定当前解释器。依赖解析和安装由包管理器负责，当前 Penhin 与 penhin-code 版本被固定，冲突时报告失败。浏览和安装不请求模型、不打开设备，也不自动启用模块。选择已安装且可用的能力，可在会话中显式启用或停用。安装新依赖后按提示重启，以刷新宿主资源。

当前目录只有未发布的实验模块 `voice-input`。选择它时需提供候选 wheel；也可以直接执行：

```sh
penhin module install voice-input --wheel /path/to/penhin_asr-0.1.0-py3-none-any.whl
```

会一并安装宿主的 `audio` 可选依赖。脚本调用时加 `--yes` 明确选择安装；不提供候选包时不会尝试从包索引获取未发布实现。模型权重与系统 PortAudio 仍按语音文档准备，安装完成不表示设备和模型已经可用。

模块选择不改项目依赖声明。使用 uv 管理源码环境时，后续同步需保留额外安装包，例如 `uv sync --inexact`；默认 `uv run` 保留这些包，默认 `uv sync` 会移除未声明的包，见 [uv 同步说明](https://docs.astral.sh/uv/concepts/projects/sync/#handling-of-extraneous-packages)。

当前环境已经提供相应实现后，可以使用：

```sh
penhin --list-capabilities
penhin --enable voice-input
```

```text
/module list
/module enable voice-input
/module active
/module disable voice-input
```

`--enable` 可重复传入，开关只作用于当前进程；所有能力默认关闭。列表只读取环境元数据，不导入扩展代码、启动模型或打开设备。发现某项能力不代表当前入口具备它要求的全部宿主资源，启用时会检查。能力不可用、名称冲突或缺少依赖时给出错误，不自动安装或下载。

### 开发与部署边界

| 层次 | 责任 |
| --- | --- |
| Python 环境及部署工具 | 用 pip 或 uv 准备、升级和卸载实现包及其依赖 |
| Penhin | 发现与加载扩展、校验贡献、注册工具和命令、管理生命周期 |
| penhin-code | 提供独立模块选择入口与能力开关，定义应用扩展边界，将贡献接入流程和终端，实现宿主资源接口 |

当前能力名称使用 `penhin.plugins` entry point 的稳定名称，例如 `voice-input`；其值指向内部工厂 `penhin_asr:create`，分发包名为 `penhin-asr`。首版一个公开能力名称启用一个 Plugin 实例，宿主不维护逐个插件的映射表。普通能力入口仅接受环境中已发现的名称，不接受 `module:factory`。包作者应让命令命名空间同样表达用户能力。

这一映射是当前界面的简化，不是 Penhin 对插件的通用定义。插件可以面向某个项目或领域；复用要求宿主支持相同契约，不要求每个插件适配所有 Penhin 应用。第三方实现不必先进入 Penhin 或官方插件仓库；项目也可以公开自己的资源契约。目前自定义资源类型可用于 `Command` 调用，`contributions` 仍仅接受 `Command`，任意项目扩展点尚未完成。

`penhin module list` 展示宿主维护的可选安装目录；会话内 `/module list` 同时列出安装目录和环境中已发现的能力，包括用户自己的实现。列表每项只有名称和简介，`/module list --json` 可读取详细安装与启用状态。`--list-capabilities` 仅列环境中的能力名称。`penhin modules` 保留为终端入口别名。安装目录不限制扩展接入，也不构成来源认证或适配保证；显式启用时才校验贡献和资源要求。职责、现状与后续边界见[插件边界说明](docs/architecture-design.md#7-插件的三方职责与依赖方向)。

开发调试可显式使用启动参数 `--plugin <entry-point 或 module:factory>`；该参数不出现在普通帮助中。交互入口已移除底层 `/plugin` 管理命令。通过开发入口直接激活的对象不冒充由能力开关启用的项。

工具名和命令注册仍由 Penhin 管理。完整插件接口见 [Penhin 的 Plugin 说明](https://github.com/penhin/penhin#plugin)。异步回调在同一个宿主事件循环运行。默认权限下工具等待审批，用户可选择仅批准本次或在本会话批准相同工具契约与参数；`full-access` 下允许执行，规划限制始终生效。停用后，尚未批准的旧调用不能继续执行。退出时先排空正在运行的工作，再清理扩展与模型连接。

插件是可信的进程内 Python 代码，权限钩子和工作区检查不构成操作系统沙箱。激活只作用于当前进程；恢复涉及插件的会话时，需再次显式提供相同插件。

从 `0.1.2` 起，插件可以提供命令。命令名为 `/<Plugin.name>:<Command.name>`，例如 `/voice-input:transcribe`，帮助与补全随启用、停用更新。参数用 shell 引号拆分。命令返回的字符串仅作为本地提示。执行命令不自动请求模型、不写入会话工具记录。执行中或同步工作尚在取消排空时，启停操作会收到忙碌诊断。Esc 可取消当前调用。

交互终端的 `DraftEditor.read()` 返回文本和 revision，`replace(text, expected_revision=...)` 只更新原普通草稿。用户编辑产生冲突，提交、切换会话、进入凭据/问答/选择输入、取消或退出会使旧绑定失效；插件不能写入这些特殊输入。回填后仍需用户编辑并按 Enter 提交。能力不可跨调用保存。

无 UI 的 `--once` 支持无需交互资源的本地命令，但在 startup 前拒绝需要 `DraftEditor` 的实现；JSON 入口不提供命令处理器或草稿能力，工具类增强仍可使用。草稿插入与引用实现已移到 penhin-plugins 的 `tests/fixtures/`，仅用于开发验收，不在正式插件目录中。

公共契约与完整生命周期见 [Penhin 的 Plugin 说明](https://github.com/penhin/penhin#plugin)，设计及各阶段验证证据见 [架构设计与实施计划](docs/architecture-design.md)。

### 历史可见性与中断恢复

Penhin Code 通过 Penhin 0.1.2 的 `Agent(project_history=...)` 统一排除隐藏轮次，覆盖主请求、手动和自动摘要。工作区指令和项目记忆只随主请求注入。旧检查点仍保留原始内容。

插件工具在外部写入可能已生效、无法确认结果时可抛出 `penhin.ToolOutcomeUnknown`。终端沿用中断核对流程。JSON 调用会以 `InterruptedTool` 停止，使用原会话的 `--status` 查看调用 ID，核实后用 `--resolve` 记录结果，再单独继续会话。普通超时仍按工具错误处理。

### 语音实验路径

语音实现处于未发布实验阶段，目标平台为 Linux x86_64 / CPU。它使用通用 `AudioInput` 和同一 `DraftEditor`，识别器来自独立 `penhin-asr` 包。原“按住说话、松开结束、实时部分结果”需求仍未完成；当前终端路径为显式命令开始、Enter 结束、Esc 取消、最终文本回填。

从本地候选制品安装 `penhin-code[audio]`、相同版本 Penhin 和 ASR wheel；系统还需 PortAudio 与可用输入设备。模型准备、固定版本及摘要见 [ASR 文档](https://github.com/penhin/penhin-plugins/tree/main/plugins/asr)。模型不会在激活时自动下载。

```sh
python -m pip install /path/to/penhin-0.1.2-py3-none-any.whl \
  '/path/to/penhin_code-0.1.2-py3-none-any.whl[audio]' \
  /path/to/penhin_asr-0.1.0-py3-none-any.whl
export PENHIN_ASR_MODEL_DIR=/absolute/path/to/verified-model
# 可选：设备索引或名称；不设置时使用 PortAudio 默认输入设备。
export PENHIN_AUDIO_DEVICE=0
penhin --enable voice-input
```

输入 `/voice-input:transcribe` 开始录音，口述后按 Enter 结束；等待最终文本出现在普通输入框，修改后再主动按 Enter 提交。结束录音的 Enter 不提交草稿，录音期间手动编辑会保留并报告冲突。录音和推理期间均可按 Esc 取消；同步原生工作排空前仍显示忙碌。录音固定为 16 kHz、单声道、PCM16，小于等于 60 秒（默认 30 秒），内容仅在内存中传给插件，不保存或上传原始音频。

当前 WSL2 环境的 PortAudio 仅枚举 ALSA/OSS、输入设备列表为空，尚未完成现场麦克风验收。可复现的真人验收步骤和已完成的设备替身/真实本地文件识别证据分别记录在 ASR 文档与架构计划中，不以模拟设备测试替代真实录音。

## JSON 自动化入口

`penhin-core` 与主 CLI 使用同一个 coding host、工具和会话。流式文本输出到 stderr，stdout 返回 JSON：

```sh
penhin-core --workspace ./my-project --provider openai --model YOUR_MODEL "Read README.md and improve its introduction"
penhin-core --workspace ./my-project --session SESSION_ID --status
penhin-core --workspace ./my-project --model YOUR_MODEL --session SESSION_ID --reply WAITING_ID --approve
# 拒绝使用 --deny；澄清使用返回的 request.id：
penhin-core --workspace ./my-project --model YOUR_MODEL --session SESSION_ID --reply REQUEST_ID --answer "1"
# 继续达到限制或失败后尚未完成的运行：
penhin-core --workspace ./my-project --model YOUR_MODEL --session SESSION_ID
# 自行核对副作用后记录结果；记录后不会自动继续：
penhin-core --workspace ./my-project --session SESSION_ID --resolve CALL_ID --result '{"value":"verified file contents"}'
```

审批用 `waiting.id`；宿主问题用 `request.id`，每次回答后使用新返回的 ID。`--status` 和记录核对结果的 `--resolve` 无需模型和凭据。JSON 入口同样支持 `--list-capabilities` 和可重复传入的 `--enable`，所有入口均不会隐式启用增强能力。

## 代码边界与验证

源码放在 `src/`；安装后的 Python 包名为 `penhin_code`，发行包名为 `penhin-code`。以下路径均相对于 `src/`。

源码只保留 `agent/`、`cli/`、`tools/` 三个职责目录。模型连接、配置、认证等共享模块直接放在根层，不再通过 `runtime/` 或 `infrastructure/` 增加一级分类。

| 模块 | 职责 |
| --- | --- |
| `penhin` 依赖 | Agent 执行、原生工具校验、会话存储、恢复、压缩、Provider、认证、插件运行 |
| `cli/` | `main.py` 管理输入队列、执行事件展示和交互续跑，`ui.py` 管理展示、界面语言、进程状态、草稿及录音交互；`audio.py` 隔离设备采集，`modules.py` 负责模块管理对话，`outputs.py` 负责报告展示 |
| `cli/commands.py` | 命令声明、注册、补全，以及偏好设置和会话操作的小处理器；复杂登录与模型选择流程在 `cli/providers.py` |
| `agent/` | `session.py` 统一执行、规划、澄清、模型与历史切换及资源关闭，`context.py` 构建模型请求并管理历史压缩 |
| `agent/coordinator.py`、`agent/tasks.py`、`cli/threads.py` | 分别负责会话调度、任务依赖与定向消息、主对话中的进度和决定 |
| `agent/project.py` | 按工作区读写项目偏好、近期会话标识和项目记忆，提供按主题读取决策的工具 |
| `tools/` | `files.py` 定义和执行 read/edit，`shell.py` 定义命令工具及限制，`processes.py` 管理命令进程与后台句柄，`workspace.py` 管理工作区及资源归属，`outputs.py` 管理工具输出 |
| `permissions.py` | 权限模式、决策、审批动作及标签、回复处理与会话授权；工具专属校验与预览归工具模块 |
| `interaction.py` | 终端与 JSON 共用的请求身份、选项显示、动作解析及序列化 |
| `models.py` | 模型目录、配置解析、客户端构建与切换，由 `ModelManager` 管理连接 |
| `modules.py` | 可选模块目录、安装、发现、启停和当前实例关联；安装与启用仍是独立操作 |
| `auth.py` | 宿主凭据位置与存储后端策略 |
| `config.py` | 用户偏好、配置位置与持久化 |
| `atomic_io.py` | 配置、报告和文件工具共用的原子写入 |

终端和 JSON 共用 `Session` 的完整操作与状态快照，不访问其执行内部对象。每次启动独立创建模型管理器并交给会话关闭；不存在命令执行后由入口补做模型同步的流程。

领域术语见 [CONTEXT.md](CONTEXT.md)。工具、会话与插件的内核接口以 [Penhin 文档](https://github.com/penhin/penhin#readme)为准。

文件归属、合并依据和内部导入迁移见 [模块职责审计](docs/module-responsibilities.md)。源码新增或移动文件后，strict editable 开发环境需执行 `uv pip install --no-deps -e .` 刷新安装映射。

Runtime、公开 API、模型与认证、结果契约及插件系统的分阶段设计与历史验收记录，见 [架构设计与实施计划](docs/architecture-design.md)。当前宿主边界以模块职责文档为准。

```sh
uv run pytest -q
uv run python -m compileall -q src
uv build
# 从实际 wheel 新建隔离环境验证；core 路径不要求相邻：
python tests/wheel_smoke.py --core-wheel /absolute/path/penhin-0.1.2-py3-none-any.whl
```

离线测试覆盖主 CLI、跨进程审批/恢复、文件冲突、规划与澄清、原生插件生命周期和终端展示，无需真实账户或付费模型请求。

[任务评估指南](evals/README.md)介绍了十项固定任务和五项基于本仓库 Git 快照的编码任务。实模评估需要显式启动。可单独运行 `python -m evals.benchmark_report` 离线测量暂停时的工作区报告耗时。

## 旧版本升级

旧版占用 `penhin` 导入名的 penhin-code 应先移除或使用新虚拟环境。旧 `.penhin/sessions/*.jsonl` 不自动迁移，旧 YAML/Artifact 插件不加载；插件需改用原生 `penhin.Plugin`。已有会话文件和插件文件不会被删除。

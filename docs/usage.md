# Penhin Code 使用指南

[登录与常用命令](#登录与常用命令) · [多任务协作](#solo-与-coordinator) · [权限与规划](#权限与规划) · [选择 Shell](#命令执行与外部服务) · [恢复会话](#恢复会话) · [增强模块](#可选增强能力) · [自动化](#json-自动化入口)

## 安装与启动

需要 Python 3.11+ 和 Git。在已激活的 Python 虚拟环境中安装后，从目标项目目录启动。

```sh
python -m pip install penhin-code
penhin
```

如果只想试用，安装 [uv](https://docs.astral.sh/uv/getting-started/installation/) 后可以运行 `uvx --from penhin-code penhin`。下文的 `penhin` 和 `penhin-core` 命令假设你已经安装了 Penhin Code。

```sh
penhin --workspace ./my-project
penhin --mode coordinator
penhin --once "解释这个项目的主要模块"
penhin --sessions
penhin --resume SESSION_ID
penhin --inspect-session SESSION_ID
```

`--provider`、`--model` 可覆盖本次选择。`--once` 执行一个输入，遇到审批或问题时仍会收集回答。无人值守脚本使用下文的 JSON 入口。

## 登录与常用命令

进入目标项目，运行 `penhin`，首次使用输入 `/login`，选择 Provider 和模型，然后描述需求。

```text
帮我理解这个项目的结构，并找出测试入口。
```

输入 `/` 先看到五个常用入口。连接模型前显示 `/login`，连接后换成 `/model`。继续输入名称，可以查找其他命令、插件命令和工作区技能。用 ↑/↓ 选择，Tab 补全，Enter 提交。命令还没写全时，第一次 Enter 接受候选。输入完整的 `/mode` 可以直接按一次 Enter 打开菜单。

```text
/login       登录并选择模型
/model       更换模型和推理强度
/plan        启用规划模式
/mode        切换 Solo 和 Coordinator
/settings    设置界面语言、配色和工具权限
/help        查看所有内置命令和已启用的插件命令
/chat        重命名、创建分支、查看检查点、恢复或压缩会话
/status      查看当前会话、模型、权限和上下文用量
/logout      移除所选服务商的本地凭据
/memory      查看和管理项目记忆
/module      浏览、安装、启用或停用增强模块
```

用 `/skill:名称` 调用 `skills/**/SKILL.md` 中的技能，可追加需求。每次请求模型时会刷新工作区技能信息与 `AGENTS.md`。

交互终端实时显示工具调用和命令输出。连续读取文件时，点击汇总行即可查看各条记录。回合结束后，回答下方会列出本轮读取和变更的文件数、命令数、失败次数和耗时，只显示有记录的项目。耗时扣除了等待你答复的时间。`+/-` 统计成功编辑时增删的行数。重复编辑同一文件、编辑目标与工作区变更不一致或文件过大时，摘要会省略行数。

按 `Ctrl+O` 展开或收起最近一轮的执行记录，也可以点击任意一轮的执行过程标题或摘要。终端保留命令输出末尾 8,000 个字符。点击已保存的输出或错误可分页查看日志，展开和翻页都不会重新执行命令。`--once` 仍逐条打印执行过程。

向上翻看历史时，正在输出的回复和命令会保留当前阅读位置。滚回底部后继续跟随新内容。发送新消息或需要你审批时，界面会回到最新位置。

回复支持 Markdown 标题、列表、强调、行内代码、代码块和 diff 着色。超过 12 行的代码块默认只显示前 12 行，点击代码块标题可展开或收起。点击带下划线的文件路径（如 `src/cli/ui.py:42`），终端会通过 `code --goto` 在 VS Code 中定位到该行。此功能需要本机提供 `code` 命令，只打开当前工作区允许访问的现有文件。

输入 `/settings` 选择偏好，也可以直接输入下列命令。设置会立即生效并保存在 `~/.penhin/config.json`。

- `/settings language zh` 切换到简体中文，`/settings language en` 恢复默认英文。模型回答和第三方内容保留原文。
- `/settings theme` 选择配色。默认的 `terminal` 使用终端调色板。`dark` 和 `light` 分别适合深色和浅色背景，保留终端原有背景色。
- `/settings permission` 选择工具执行前何时需要确认。各模式的区别见[权限与规划](#权限与规划)。

输入框下方的浅蓝色状态栏固定使用英文。第一行左侧显示工作模式，例如 `Mode: Coordinator (Ctrl+T)`，右侧显示模型名。模式旁的任务数包括正在执行和已就绪排队的子任务，等待前置任务的不计入，数量为零时隐藏。

第二行左侧显示工具权限。绿色 `Approval` 表示默认审批，黄色 `Auto-review` 表示自动审核，红色 `Full access` 表示跳过工具审批。右侧显示上下文用量，例如 `15.4k/200k (7.7%)`。窄屏时先隐藏快捷键提示，再省略左侧标签。可用 `/status` 查看详细信息。

在普通输入框中，补全菜单关闭时，按 `Ctrl+T` 切换 Solo 和 Coordinator，按 `Shift+Tab` 循环切换工具权限。两者都会保留未发送的草稿。模式、权限或模型切换成功后，带 `◇` 的提示会显示切换前后的值。

`/login` 先选择“使用账号登录”或“使用 API 密钥登录”，再选择相应服务商。列表只显示服务商名称，不重复添加认证类型标签。`/model` 先选择模型，再选择该模型支持的推理强度。登录、模型选择和模块浏览中，Esc 返回上一步，最外层返回输入框。Ctrl-C 退出整个选择流程。只有完成选择才保存模型配置，返回不会改变当前模型。也可直接输入 `/model provider/model:level`。任务执行时按 Esc 取消。任务暂停后通过界面选择继续或保持暂停，无需额外命令。

登录凭据默认保存在系统钥匙串，服务名为 `penhin-code`。选择文件存储时，凭据会以明文保存在 `~/.penhin/auth.json`，首次选择需要确认。Penhin 优先使用已保存的凭据，其次读取环境变量。可选择 Anthropic、OpenAI、OpenAI Codex、Google Gemini、DeepSeek 等服务商，也可以指定自定义模型 ID。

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

任务暂停、等待答复、执行异常、用户拒绝操作或执行者明确报告受阻时，依赖它的任务会继续等待。自动汇报不能代替你暂停、恢复任务或重派被拒绝的工作。无关任务可以继续。

如果某个文件编辑失败，本轮在同一文件上修正成功才能消除这次失败。分组时还可以约定某项工作必须由负责的子对话亲自编辑哪些文件。其他子对话改了文件，或执行者只回复「已完成」，都无法满足这项约定。只读分析不需要编辑文件。业务结果是否正确，仍需要测试或单独复核。简单修复通常用 Solo 更省模型调用。

如果后续工作必须等校验通过，可以说「先改配置，在项目根目录运行 `python check.py`，通过后再让交付同事生成清单」。分组时，Coordinator 可以为前置任务指定一条必需的检查命令。负责的子对话须在本轮最后一次编辑后单独执行这条命令，正常结束且退出码为 0 才能交接。漏跑、失败、超时、取消、拒绝或把检查与其他命令拼在一起，都会让下游继续等待。让原负责人修正并重新校验，通过后会自动启动等待中的任务。

这项约束只适用于计划中明确声明了检查和依赖的任务。展开任务可以核对分工及实际命令。自动汇报中有失败时，Coordinator 只能把修正工作交回本批失败的会话。你仍可主动安排其他工作。子对话共用工作区，交接前会复核本轮经编辑工具写入的文件，仍需避免多人同时改同一个文件。

### 查看进度与处理决定

任务行原地更新当前操作、耗时和结果摘要。点击任务行即可展开或收起子会话详情，保留当前输入草稿。查看详情不会触发模型请求、继续任务或批准操作。同组任务正常推进时，Coordinator 合并汇报结果。问题、审批和异常会及时呈现。

任务行的灰色圆点表示子会话本轮已经结束。Coordinator 会收到子 Agent 的答复、命令数、测试管道数、非零退出数和工具失败数。文件统计区分本轮子对话通过编辑工具写入的文件和整个工作区出现变化的文件。前者按路径去重，后者可能包含其他会话的修改。失败计数包含后来修好的错误。已取消的命令不计入非零退出数。展开详情可以核对具体操作。

子 Agent 的普通问题会先交给 Coordinator。已有明确答复时，Coordinator 可以直接转达。需要你决定时，主对话会显示具体问题。权限审批由终端直接展示，写入前可查看差异。每次选择只对应当前任务的请求。按 Esc 可以稍后处理，之后说「继续登录排查」即可重新打开请求。说「继续」不会批准写入。

### 项目记忆

固定约定适用于每个任务。只在特定情境下有用的决策可以按主题保存。Coordinator 和子任务始终收到固定约定。当前请求点名了一个或多个已存主题时，默认只展示对应的主题名。没有匹配时展示全部主题名。需要时，模型仍可查看完整目录或按主题读取正文。普通 Solo 会话继续读取 `AGENTS.md`，不会自动收到项目记忆。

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

同一终端最多同时执行 4 个子任务。读取和分析可以并行，同一进程内同一工作区的内置编辑和前台 Shell 依次执行。多个会话共享真实文件，写入锁无法约束另一个终端、外部程序或插件直接进行的修改。任务报告中的变化也可能来自其他会话。

输入 `/mode solo` 回到上次的 Solo 会话。若该会话正在工作或仍有待交付的分组任务，会新开一个。已分配的任务继续执行，结果和待处理请求会等你输入 `/mode coordinator` 回到主对话后再处理。关闭终端时停止本机执行，保留排队的任务和运行检查点。再次打开 Coordinator 会列出未完成的任务，告诉它想继续哪项即可。暂停的任务不会自动重跑。子 Agent 使用内置编码工具，临时授权和插件实例不会从主对话继承。

## 权限与规划

| 权限模式 | 行为 |
| --- | --- |
| `default` | 修改文件、运行 Shell 命令和调用插件工具时通常需要确认。可仅同意本次，也可在当前会话中允许相同的调用 |
| `auto-review` | 自动放行已识别的常规检查。文件修改仍展示差异，复杂或不确定的命令会请求确认 |
| `full-access` | 跳过工具审批，仍遵守规划阶段和工作区限制 |

用 `/settings permission <模式>` 切换，也可以按 Shift+Tab 循环切换。Shell 直接在本机运行，工作区检查只能识别部分命令语法。批准前请核对命令和文件路径。多文件编辑会先检查所有目标，文件自上次读取后发生变化时，需要重新读取。

`/plan` 只能由用户开启。规划期间只允许 `read` 和 `ask_user`，包括插件在内的其它工具都会被拒绝。模型通过问题完善需求，随后展示完整计划。回答问题不等于批准实施。选择「实施计划」后自动继续，工具调用仍遵守当前权限。选择「计划有问题」后可输入反馈，再次等待完整计划批准。

澄清支持三项建议及自由文本。问题、逐项答案、规划反馈和批准随内核会话保存。取消输入后可以恢复。执行前保存检查点，执行结果未能确认时不会盲目重跑。

运行结束默认显示“本轮结束”、文件变化和命令退出情况，不将模型结束回复或退出码 0 当作任务成功。回答会说明实际核验范围，数据任务应检查规则顺序、计数及反例。这不保证模型生成的结果始终正确。

### 命令执行与外部服务

`bash` 在工作区根目录执行一条前台命令，结束后返回退出码、输出末尾和日志引用。`timeout_seconds` 默认 300 秒，最长 86400 秒。终端实时显示脱敏后的标准输出和错误输出，每路最多保存 32 MiB，超限会标记 `storage_truncated`。取消或超时时，POSIX 系统清理进程组，Windows 使用 `taskkill /T` 清理进程树。已主动脱离的进程可能继续运行。

如果只需要测试摘要，可以说「直接运行 pytest，只看末尾 20 行」。Agent 可用 `bash(command="python -m pytest -q", tail_lines=20)` 分别限制返回给模型的标准输出和错误输出。每路默认最多 2,000 行，可设为 1 到 2,000 的整数，仍受字节上限约束。终端实时输出、保存的日志和命令的退出码不受这个参数影响。

像 `pytest | tail` 这样的管道即使在测试失败时也可能返回 0。Penhin 识别到常见测试管道时会在报告中提示。若管道返回 0，工具会给出 `unverified_test_exit`，提醒 Agent 单独运行测试。这个标记表示本次管道没有提供可靠的测试退出码。复杂脚本中的管道可能无法识别。

| 环境 | 默认 Shell 查找顺序 | 跨多次调用保留服务时可选的工具 |
| --- | --- | --- |
| Linux、macOS | `/bin/bash` → PATH 中的 `bash` → `/bin/sh` → PATH 中的 `sh` | 已安装的 `tmux` |
| Windows | 常见安装目录中的 Git Bash → 通过 PATH 中的 Git 定位 Bash → PATH 中的本机 `bash.exe` → 系统 `cmd.exe` | PowerShell 的 `Start-Process` |

Penhin 启动时选定 Shell，在工具说明里告诉模型所用的解释器。Windows 自动查找时跳过系统目录和 WindowsApps 中的 WSL 启动器。其他外部命令由模型按需检查，普通命令无需额外安装进程管理工具。

要指定 Shell，在用户配置 `~/.penhin/config.json` 中加入 `shell_path` 字段，保留已有字段。下面的示例使用 Git Bash。

```json
{
  "shell_path": "C:/Program Files/Git/bin/bash.exe"
}
```

填写可执行文件的绝对路径，不附带参数。可指定 `/bin/sh` 等支持 `-c` 的 Shell、Windows 的 `cmd.exe` 或 PowerShell。PowerShell 使用非交互模式且不加载个人配置。修改后重启 Penhin 生效，移除该字段可恢复自动查找。路径无效时，命令会在审批前返回错误。切换解释器路径后，旧会话中待审批的命令需要重新提出。

- **一次性检查**可用一个前台脚本启动服务、请求健康检查接口，并在 `finally` 中关闭服务。可直接要求 Agent “启动本地服务，实际请求 /health 并验证返回内容，检查完关闭服务”。
- **持续联调**时，先确认外部工具可用。使用独立的 tmux 会话名或记录 PowerShell 返回的进程 ID，重定向日志，实际请求接口确认服务就绪。结束后只清理本次启动的服务。外部服务独立运行，退出 Penhin、切换会话或暂停子任务都不会自动关闭它。工作区写入锁、日志脱敏和超时仅覆盖宿主执行的命令。

## 恢复会话

用 `penhin --sessions` 查看工作区内的会话 ID 和名称，运行 `penhin --resume SESSION_ID` 继续。进入会话后，用 `/chat` 选择操作。

- `/chat rename [名称]` 修改当前会话的名字。
- `/chat fork` 在 Solo 模式下从当前会话或先前某轮对话创建分支，保留原会话。
- `/chat history` 显示当前修订号、检查点总数，以及当前上下文中的用户输入次数和子任务汇报批次。已压缩或隐藏的旧消息不计入输入次数。工具执行和会话更新也会创建检查点。
- `/chat history all` 同时列出所有可用修订号。
- `/chat restore` 按请求内容选择要回到的对话位置，确认后恢复。恢复对话不会撤销文件改动或已执行的命令。

已知检查点编号时，可以直接输入 `/chat fork 12` 或 `/chat restore 12`。指定编号的恢复会直接执行，不再弹出确认。

如果中断时命令的结果还不确定，请先在恢复界面核对命令输出和文件状态，再记录成功或失败。记录结果后仍会保持暂停，选择继续才会恢复任务。旧任务尚待继续时输入的新需求会回到草稿，等待再次发送。无交互输入框时会明确显示该文本尚未发送。JSON 入口保留 `--resolve`。

- `.penhin/core-sessions/` 保存会话。可通过 `--state-dir` 覆盖这个目录，恢复时会检查工作区身份。
- `.penhin/reports/` 中的报告会列出文件变化、命令退出码、失败项、模型用量，以及按原因统计的审批请求次数（`approval_reasons`）。同一审批在重启后再次显示只计一次。其他程序在任务期间的修改也可能出现在报告中。
- `.penhin/outputs/` 保存命令日志、过长的差异和工具输出。可在恢复界面翻页查看。更改 `--state-dir` 不会移动报告或日志。

用 `/status` 查看上下文估算和最近的模型用量。输入 `/chat compact` 可压缩历史，也可以附上要保留的重点。压缩失败或取消时会保留原历史。

## 可选增强能力

penhin-code 的基础安装不包含语音识别等可选增强模块，所有增强默认关闭。每个模块以独立包交付自己的实现和依赖。用户可以选择官方实现，也可以通过已有扩展入口接入自己的工作流。官方维护不意味着默认安装或默认启用。

会话内输入 `/module`，通过方向键选择增强能力，Enter 确认，Esc 返回上一页。在模块列表按 Esc 返回输入框。也可以在启动会话前运行以下命令。

```sh
penhin module             # 打开模块列表，默认取消
penhin module list        # 查看模块名和一句简介
penhin module list --json # 读取包含安装状态的模块目录，不导入实现
```

选择器每项只显示一行模块名和简介，例如 `voice-input  Transcribe speech into your draft`，中文界面显示 `voice-input  将语音转写到草稿`。选中后再展示状态和安装内容，确认安装后调用当前虚拟环境的 pip。没有 pip 时使用 uv，并明确指定当前解释器。依赖解析和安装由包管理器负责，当前 Penhin 与 penhin-code 版本被固定，冲突时报告失败。浏览和安装不请求模型、不打开设备，也不自动启用模块。选择已安装且可用的能力，可在会话中显式启用或停用。安装新依赖后按提示重启，以刷新宿主资源。

当前目录只有未发布的实验模块 `voice-input`。选择它时需提供候选 wheel。也可以直接使用以下命令。

```sh
penhin module install voice-input --wheel /path/to/penhin_asr-0.1.0-py3-none-any.whl
```

会一并安装宿主的 `audio` 可选依赖。脚本调用时加 `--yes` 明确选择安装。不提供候选包时不会尝试从包索引获取未发布实现。模型权重与系统 PortAudio 仍按语音文档准备，安装完成不表示设备和模型已经可用。

模块选择不改项目依赖声明。使用 uv 管理源码环境时，后续同步需保留额外安装包，例如 `uv sync --inexact`。默认 `uv run` 保留这些包，默认 `uv sync` 会移除未声明的包，见 [uv 同步说明](https://docs.astral.sh/uv/concepts/projects/sync/#handling-of-extraneous-packages)。

模块安装完成后，可从命令行或交互终端启用。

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

`/module active` 列出已启用的模块。要读取完整的结构化状态，使用 `/module list --json`。`--enable` 可重复传入，开关只作用于当前进程。所有能力默认关闭。列表只读取环境元数据，不导入扩展代码、启动模型或打开设备。发现某项能力不代表当前入口具备它要求的全部宿主资源，启用时会检查。能力不可用、名称冲突或缺少依赖时给出错误，不自动安装或下载。

只启用你信任的插件。插件代码会在本机运行。恢复涉及插件的会话时，需要再次显式启用相应插件。

### 语音输入

语音输入目前处于实验阶段，目标平台为 Linux x86_64 CPU。使用前需要准备本地安装包、模型文件和录音设备。

从本地候选制品安装 `penhin-code[audio]`、相同版本 Penhin 和 ASR wheel。系统还需 PortAudio 与可用输入设备。模型准备、固定版本及摘要见 [ASR 文档](https://github.com/penhin/penhin-plugins/tree/main/plugins/asr)。模型不会在激活时自动下载。

```sh
python -m pip install /path/to/penhin-0.1.2-py3-none-any.whl \
  '/path/to/penhin_code-0.1.2-py3-none-any.whl[audio]' \
  /path/to/penhin_asr-0.1.0-py3-none-any.whl
export PENHIN_ASR_MODEL_DIR=/absolute/path/to/verified-model
# 可选：设备索引或名称。不设置时使用 PortAudio 默认输入设备。
export PENHIN_AUDIO_DEVICE=0
penhin --enable voice-input
```

输入 `/voice-input:transcribe` 开始录音，口述后按 Enter 结束。等待最终文本出现在普通输入框，修改后再主动按 Enter 提交。结束录音的 Enter 不提交草稿，录音期间手动编辑会保留并报告冲突。录音和推理期间均可按 Esc 取消。同步原生工作排空前仍显示忙碌。录音固定为 16 kHz、单声道、PCM16，小于等于 60 秒（默认 30 秒），内容仅在内存中传给插件，不保存或上传原始音频。

## JSON 自动化入口

`penhin-core` 与主程序共用工具和会话。流式文本输出到 stderr，stdout 返回 JSON。

```sh
penhin-core --workspace ./my-project --provider openai --model YOUR_MODEL "Read README.md and improve its introduction"
penhin-core --workspace ./my-project --session SESSION_ID --status
penhin-core --workspace ./my-project --model YOUR_MODEL --session SESSION_ID --reply WAITING_ID --approve
# 拒绝使用 --deny。澄清使用返回的 request.id：
penhin-core --workspace ./my-project --model YOUR_MODEL --session SESSION_ID --reply REQUEST_ID --answer "1"
# 继续达到限制或失败后尚未完成的运行：
penhin-core --workspace ./my-project --model YOUR_MODEL --session SESSION_ID
# 自行核对副作用后记录结果。记录后不会自动继续：
penhin-core --workspace ./my-project --session SESSION_ID --resolve CALL_ID --result '{"value":"verified file contents"}'
```

审批用 `waiting.id`。宿主问题用 `request.id`，每次回答后使用新返回的 ID。`--status` 和记录核对结果的 `--resolve` 无需模型和凭据。JSON 入口同样支持 `--list-capabilities` 和可重复传入的 `--enable`，所有入口均不会隐式启用增强能力。

## 旧版本升级

旧版占用 `penhin` 导入名的 penhin-code 应先移除或使用新虚拟环境。旧 `.penhin/sessions/*.jsonl` 不自动迁移，旧 YAML/Artifact 插件不加载。插件需改用原生 `penhin.Plugin`。已有会话文件和插件文件不会被删除。

`bash` 在新版本中只执行前台命令，移除了 `run_in_background`、`task_output` 和 `task_stop`。待审批的旧命令需要重新提出，已保存的日志仍可通过引用读取。

原先的 `/language` 和 `/permission` 改为 `/settings language` 和 `/settings permission`。`/rename`、`/fork`、`/compact` 分别改为 `/chat rename`、`/chat fork`、`/chat compact`。原先的 `/tree` 拆为 `/chat history` 查看检查点和 `/chat restore` 恢复会话。`/logout` 仍是独立命令。会话内单独输入 `module` 会作为普通消息发送，请用 `/module` 打开模块列表。

交互命令中的 `/workspace`、`/session`、`/auth` 已合并到 `/status`。内部诊断命令 `/circuit` 已删除。增强能力统一使用 `/module`，原 `/capability` 不再注册。

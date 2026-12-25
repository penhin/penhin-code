# Penhin Code 使用指南

[首次登录](../README.md#快速开始) · [日常任务](#日常任务) · [权限](#规划和权限) · [恢复会话](#恢复会话) · [协作](#多任务协作) · [自动化](#json-自动化)

本页对应当前源码。安装版以 `/help` 为准。`v0.1.2` 用 `/language zh` 切换中文、`/permission` 调整权限，运行中补充要求和下文的智能审批机制属于后续改动。

## 日常任务

在项目目录运行 `penhin`。新工作区默认使用 Solo，直接描述想得到的结果和需要保留的行为。

| 场景 | 可以这样说 |
| --- | --- |
| 了解项目 | 对照启动脚本和安装说明，指出过时的步骤，先别改文件。 |
| 修复问题 | 配置里缺少可选字段时启动失败。请修复并验证旧配置仍然可用。 |
| 核对改动 | 帮我检查还没提交的改动。优先找会影响现有用户的问题，给出复现方法。 |
| 整理资料 | 从日志里按路径统计失败次数，写入报告，保留原始日志。 |

不用预先指定语言或测试框架。团队有固定做法时，可以在工作区根目录的 `AGENTS.md` 写几句，例如「导出样例放在 `examples/`。改动格式后，用项目自带的导入功能读回样例，核对列名和行数。」项目规则会随请求提供给模型。请勿写入密钥。

也可以指定工作区或只问一次。`--once` 遇到审批或问题仍会等你回答。`--provider` 和 `--model` 仅覆盖本次选择。

```sh
penhin --workspace ./my-project
penhin --once "对照启动脚本和安装说明，列出过时的步骤"
```

在交互终端输入 `/` 查找命令，Tab 补全。

| 操作 | 输入 |
| --- | --- |
| 选择模型和推理强度 | `/model` 或 `/model provider/model:level` |
| 切换语言、配色 | `/settings language zh`、`/settings language en`、`/settings theme` |
| 查看模型、权限和上下文用量 | `/status` |
| 查看工具记录和日志 | Ctrl+O 展开最近一轮，点击输出翻页 |
| 调用项目技能 | 如 `skills/release/SKILL.md` 定义了 `release`，输入 `/skill:release 整理本次变更` |
| 移除服务商的本地凭据 | `/logout` |

偏好保存在 `~/.penhin/config.json`。凭据默认存入系统钥匙串。选择文件存储会以明文写入 `~/.penhin/auth.json`。

### 运行中调整任务

| 目的 | 操作 |
| --- | --- |
| 补充当前要求，如「保留旧列名」 | 在普通输入框按 Enter。当前回复和整批工具调用结束后，模型会按顺序收到补充 |
| 排入下一项任务 | Alt+Enter，或先按 Ctrl+X 再按 Enter |
| 取回尚未发送的消息 | Alt+↑ 或 Ctrl+Q，原草稿保留在后面 |
| 立即中断 | Esc。已写入的改动会保留，未发送的消息回到草稿。按提示决定是否继续 |

补充要求无法打断已经发出的操作。在审批或提问界面，Enter 只确认当前选择或回答。排队消息不会代答。Coordinator 主对话收到的补充不会直达后台子任务。

## 规划和权限

想先看方案时，输入 `/plan` 再描述需求。规划期间只能读取资料和提问。选择「实施计划」后才开始执行，仍遵守当前权限。

**Shell 命令直接在本机执行，没有系统沙箱。** 请检查项目、命令和路径。用 `/settings permission` 选择权限，或按 Shift+Tab 循环切换。

| 模式 | 处理方式 |
| --- | --- |
| `default` | 常见只读查询直接执行。其他命令、文件修改和插件工具通常请你确认，审批本身不调用模型 |
| `auto-review` | 常见只读查询和普通项目文件的编辑直接执行。其余命令及受保护文件的修改交给模型审核。插件工具仍需确认 |
| `full-access` | 跳过工具审批。规划和工作区限制仍然有效 |

### 核对一次操作

- 查看**文件差异**时，`edit` 表示局部或批量修改，`write` 表示新建或整份写入。覆盖已有文件需核对快照。审批期间目标发生变化，写入会停止。
- 确认**命令**时，请看完整内容。在 Bash、sh 或 dash 中，`git status` 等常见查询可直接执行。首次确认 `git status && npm test` 时，`requires_approval` 只列出 `npm test`。同意后原样执行，拒绝则整条取消。混合管道、重定向和切换目录等组合按整条处理。
- 选择**本会话允许所列待确认命令**后，同一工作区内再次运行 `npm test` 可复用授权。只改预览行数不影响授权，改变参数或超时会重新判断。切换权限模式或重启后需要重新授权。

### 减少人工确认

输入 `/settings permission auto-review`。命令在本机运行，没有执行沙箱。规划、工作区限制和文件快照校验仍然有效。

- **普通项目文件**可以直接新建、局部修改、整份覆盖或批量更新。无需为每次写入单独请求模型。只想看方案时，先开启规划模式。
- **受保护路径**包括 `.vscode/`、`.claude/`、`.husky/`、`.gitmodules` 和 Shell 启动文件等。用 `edit` 或 `write` 操作这些文件时，审核整批差异。通过链接间接改动受保护文件或差异中有需要脱敏的密钥时，只能由你确认本次操作。
- **Shell 操作**会逐段检查管道、命令链和重定向。纯查询和可识别的普通项目写入可以直接运行，例如把查询结果保存到项目文档。只要有一步无法确定，就按整条原文审核。运行测试、安装项目声明的依赖和清理临时产物通常可以自动通过。

模型依据本轮要求、后续补充、工作区原有改动情况和实际操作判断。它会考虑你明确授权的对象和影响。未经授权丢弃已有工作、泄露敏感数据或改变生产环境的操作默认拦截。普通推送只有在目标仍为会话开始时的仓库远端、符合任务且没有额外风险时才默认允许。

每次送审会额外调用当前模型，支持时使用较低推理强度。审核结论仅对当次操作有效。连续拦截 3 次或累计拦截 20 次后，转为人工确认，批准后恢复自动审核。审核不可用、差异不完整或结论不明确时也会请你决定。模型可能误判。需要逐次确认编辑时，使用 `/settings permission default`。

### 核对执行结果

报告显示 Shell 退出码和输出。管道末端成功可能掩盖前面的失败。要精简输出，可以说「直接运行项目的检查命令，只显示末尾 20 行」。

默认优先使用 Bash，找不到时在 Windows 回退到 `cmd.exe`，在 Linux 和 macOS 回退到 `sh`。需要指定解释器时，在 `~/.penhin/config.json` 中加入 `"shell_path": "C:/Program Files/Git/bin/bash.exe"`，保留其他字段并重启。使用可执行文件的绝对路径，不附加参数。

## 恢复会话

Solo 启动时通常新建会话。要继续以前的工作，在同一工作区列出会话，再用实际编号替换 `SESSION_ID`。

```sh
penhin --sessions
penhin --inspect-session SESSION_ID
penhin --resume SESSION_ID
```

用 `/chat history all` 查看检查点，`/chat restore 12` 立即恢复到第 12 号检查点，`/chat fork` 在 Solo 下创建分支。**恢复对话不会回滚文件或撤销命令。** 如果中断时命令结果未知，请先核对文件和日志。

`/chat rename 名称` 重命名会话，`/chat compact 保留导出格式约束` 压缩长对话。工作区的 `.penhin/` 下，`core-sessions/` 保存会话，`reports/` 保存报告，`outputs/` 保存日志和长输出。`--state-dir` 只更改会话目录。

## 多任务协作

需要分工或按依赖交付时，输入 `/mode coordinator` 或运行 `penhin --mode coordinator`。交互终端记住工作区上次选择。用 `/mode solo` 切回单会话，Ctrl+T 切换时会保留草稿。每个子任务和汇总都消耗模型用量。

> 先修改导出配置，运行项目的检查命令。通过后再让另一人生成清单。同时整理变更记录。

点击任务行核对负责人、依赖和检查命令。只有登记在计划中的检查会阻止提前交付。失败时下游等待，独立任务可继续。可直接说「暂停整理」或「让原负责人修正配置再校验」。关闭终端会停止本机执行，重开后可继续。

- **子任务模型**默认跟随主对话。用 `/model worker` 单独配置，`/model worker default` 恢复跟随。
- **共享工作区**是默认方式。同组任务声明写同一个文件时依次执行。内置编辑工具检查文件占用，外部编辑器和脚本仍能改动文件。
- **隔离修改**时，在已有提交的 Git 仓库根目录明确要求使用 Git worktree，并说明目标文件和检查命令。副本包含已跟踪的本地修改、指定目标和直接前置任务的输出。最后一次修改通过检查后，只写回声明的 UTF-8 文本文件，不自动提交。原目录的 HEAD、目标或前置输入发生冲突时保留副本，用 `git worktree list` 查看。

### 限制谁能读取文件

输入 `/access --reserve gateway.log`，再要求「只让只读排障者查看 gateway.log，整理者根据报告写摘要」。用 `/access` 查看清单，`/access --release gateway.log` 解除限制。

设置跨重启保留。**有专属输入时，Coordinator 暂停命令执行、命令校验和新建工作树。** 限制覆盖内置工具，无法撤回已发送的内容，也无法约束 Solo、外部进程和报告里引用的文字。

### 项目记忆

输入 `/memory` 查看固定约定、主题和建议。手动写入立即生效。所有权限模式下，模型建议都须经你确认才保存，退出时丢弃待确认建议。

| 操作 | 示例 |
| --- | --- |
| 接受或丢弃建议 | `/memory --accept 编号`、`/memory --reject 编号` |
| 添加固定约定 | `/memory 金额保留两位小数` |
| 新增或更新主题 | `/memory --set 导出格式 = 保留旧字段名` |
| 删除主题或清空记忆 | `/memory --forget 导出格式`、`/memory --clear` |

## 可选模块

用 `/module` 查看、安装和启停模块。每次启动或恢复会话时都需显式启用。插件在本机运行，请只使用可信来源。

```sh
penhin module list
penhin --list-capabilities
penhin module install voice-input --wheel /path/to/penhin_asr-0.1.0-py3-none-any.whl
penhin --enable voice-input
```

实验性语音输入需要实际的 ASR wheel、PortAudio、录音设备和[模型文件](https://github.com/penhin/penhin-plugins/tree/main/plugins/asr)。将 `PENHIN_ASR_MODEL_DIR` 指向本地模型目录。启用后用 `/voice-input:transcribe` 录音，Enter 结束，Esc 取消。转写结果进入草稿。

## JSON 自动化

`penhin-core` 处理单会话请求，标准输出返回 JSON，流式文本写入标准错误。默认服务商为 OpenAI，其他服务商用 `--provider` 指定。后续命令使用同一个工作区、会话 ID 和模型。

```sh
penhin-core --model MODEL_ID "查找导出入口"
penhin-core --session SESSION_ID --status
penhin-core --session SESSION_ID --model MODEL_ID --reply WAITING_ID --approve
penhin-core --session SESSION_ID --model MODEL_ID --reply REQUEST_ID --answer "保留旧字段名"
```

工具审批使用最新的 `waiting.id`，用 `--approve` 允许或 `--deny` 拒绝。普通问题使用 `request.id`。人工核实中断结果后，用 `--resolve CALL_ID --result` 记录 ToolResult JSON，再单独继续会话。详见 `penhin-core --help`。

# Penhin Code 使用指南

[安装与首次登录](../README.md#快速开始) · [任务协作](#多任务协作) · [恢复会话](#恢复会话) · [自动化](#json-自动化)

## 启动和常用操作

本指南对应当前仓库。已安装版本以 `/help` 为准。使用 `v0.1.2` 时，切换中文用 `/language zh`，调整权限用 `/permission`。

在项目目录运行 `penhin`，输入 `/login` 选择服务商和模型。也可以从其他目录指定工作区。

```sh
penhin --workspace ./my-project
penhin --once "找到测试入口并说明如何运行"
penhin --mode coordinator
```

`--once` 执行一个请求，遇到审批或提问仍会等待回答。`--provider` 和 `--model` 只覆盖本次选择。输入 `/` 搜索命令，Tab 补全，`/help` 查看当前可用命令。

| 想做什么 | 操作 |
| --- | --- |
| 更换模型和推理强度 | `/model` 或 `/model provider/model:level` |
| 切换中文、英文或调整配色 | `/settings language zh`、`/settings language en`、`/settings theme` |
| 查看模型、权限和上下文用量 | `/status` |
| 查看工具记录和日志 | Ctrl+O 展开最近一轮，点击输出可翻页 |
| 补充当前任务的要求 | 运行中在普通输入框按 Enter |
| 排入下一个任务 | Alt+Enter。如果终端拦截这个组合键，先按 Ctrl+X 再按 Enter |
| 取回尚未发送的消息 | Alt+↑ 或 Ctrl+Q，原有草稿保留在后面 |
| 取消正在执行的任务 | Esc，已经写入的文件会保留 |
| 使用项目技能 | `/skill:名称 具体需求`，技能来自工作区的 `skills/**/SKILL.md` |
| 移除服务商的本地凭据 | `/logout` |

偏好保存在 `~/.penhin/config.json`。登录凭据默认保存在系统钥匙串。选择文件存储会以明文写入 `~/.penhin/auth.json`。项目规则写在工作区根目录的 `AGENTS.md`，不要把密钥写进项目规则或记忆。

### 运行中调整任务

例如，检查项目时输入「先别改数据库」并按 Enter。当前回复和这一批工具调用结束后，模型会在下一次请求中收到补充要求。连续补充的多条消息按提交顺序一起送达。要接着做另一件事，比如「再整理发布说明」，按 Alt+Enter，等当前任务完成后再开始。

补充消息不会打断已发出的工具调用。需要立即停止时按 Esc，尚未发送的消息会回到草稿。已暂停的任务可按提示选择是否继续。审批和提问期间，Enter 只确认眼前的选项或回答，排队消息不会代答。

这套按键适用于 Solo 和 Coordinator 主对话。补充要求不会直接发给后台执行的子任务。`/` 命令和技能仍按各自的规则处理。

## 规划和权限

输入 `/plan` 先讨论需求。规划期间只能读取资料和提问。选择「实施计划」后才开始执行，工具审批仍按当前权限处理。

在工具记录中，`edit` 表示局部替换或批量修改，`write` 表示新建或整份写入。两者都能预览差异。`write` 覆盖已有文件需要当前快照。如果审批期间文件被改动，写入会停止，原有改动会保留。

用 `/settings permission` 选择权限，也可以按 Shift+Tab 循环切换。

| 模式 | 何时需要确认 |
| --- | --- |
| `default` | 编辑文件、执行命令或使用插件工具前通常会询问 |
| `auto-review` | 自动放行能识别的常规检查，编辑和不确定的命令仍需确认 |
| `full-access` | 跳过工具审批，规划和工作区限制仍然有效 |

**Shell 命令直接在本机运行。** 批准前请检查命令和路径。需要测试摘要时可以说「直接运行 pytest，只显示末尾 20 行」。用管道截断输出可能掩盖测试失败。

默认优先选择 Bash，找不到时在 Windows 回退到 `cmd.exe`，在 Linux 和 macOS 回退到 `sh`。要指定 Shell，在 `~/.penhin/config.json` 中加入 `"shell_path": "C:/Program Files/Git/bin/bash.exe"`，保留其他字段并重启。使用可执行文件的绝对路径，不附加参数。

## 多任务协作

**Solo** 适合单个问题或一次修改。输入 `/mode coordinator` 可在同一个主对话里安排多项工作。用 Ctrl+T 切换模式会保留草稿。每个子任务和主对话的汇总都会产生模型用量。

> 先改导出配置，运行 `python check.py`。通过后再让另一位同事生成清单。同时整理变更记录。

点击任务行核对负责人、依赖和检查命令。只有登记在计划里的检查会阻止提前交付。检查失败时，下游继续等待，独立任务可以完成。重开同一工作区后，可以直接说「把导出量改成 280，再校验」，原负责人通过校验后会放行下游。

- 直接说「暂停整理」「继续排查登录」或「展开登录排查」即可**跟进任务**。继续任务仍需单独处理审批。关闭终端会停止本机执行，重开后按需恢复。
- **子任务模型**默认跟随主对话，`/model worker` 可单独设置，`/model worker default` 恢复跟随。
- 默认**共享工作区**。同组任务声明写同一个文件时依次执行。其他 Penhin Code 终端的内置编辑工具也会检查文件占用。外部编辑器和脚本仍能修改文件。

要**隔离修改**，在已有提交的 Git 仓库根目录说「用 Git worktree 修改 `src/export.py`，运行 `python check.py` 通过后再写回」。检查失败后，原负责人可以在授权范围内修正实现并复验。最后一次修改通过检查后，才会写回主目录并放行下游任务。工具审批仍按当前权限执行。

独立副本包含已跟踪的本地修改、指定目标和直接前置任务的输出。只写回声明的 UTF-8 文本文件，不自动提交。原目录的 HEAD、目标或前置输入发生冲突时会保留副本，用 `git worktree list` 查看。

### 限制谁能读取文件

先输入 `/access --reserve gateway.log`，再要求「只让只读排障者查看 gateway.log，整理者根据排障报告写摘要」。输入 `/access` 查看清单，`/access --release gateway.log` 解除限制。

设置会跨重启保留。**有专属输入时，Coordinator 暂停命令执行、命令校验和新建工作树。** 限制覆盖内置工具，无法撤回已经发送的内容，也无法约束 Solo、外部进程和报告里主动引用的文字。

### 项目记忆

输入 `/memory` 查看固定约定、主题和待确认建议。模型的建议只有经你确认才保存，所有权限模式都一样。未确认的建议在退出终端时丢弃。手动写入立即生效。

| 操作 | 示例 |
| --- | --- |
| 接受或丢弃建议 | `/memory --accept 编号`、`/memory --reject 编号` |
| 添加固定约定 | `/memory 提交前运行测试` |
| 新增或更新主题 | `/memory --set 导出格式 = 保留旧字段名` |
| 删除主题或清空记忆 | `/memory --forget 导出格式`、`/memory --clear` |

## 恢复会话

```sh
penhin --sessions
penhin --inspect-session SESSION_ID
penhin --resume SESSION_ID
```

用 `/chat` 管理当前会话。`/chat history all` 列出检查点，`/chat fork` 在 Solo 下创建分支，`/chat restore` 回到历史位置。直接指定编号（如 `/chat restore 12`）会立即恢复。**恢复对话不会回滚文件或撤销命令。**

用 `/chat rename 名称` 重命名，`/chat compact 保留导出格式约束` 压缩长对话。如果中断时命令结果不确定，先核对实际文件和日志，记录结果后再继续。

工作区的 `.penhin/core-sessions/` 保存会话，`.penhin/reports/` 保存执行报告，`.penhin/outputs/` 保存日志和长输出。`--state-dir` 只更改会话目录。

## 可选模块

用 `/module` 查看、安装和启停模块。安装后需显式启用，重新启动或恢复会话时也要重新启用。插件会在本机运行，请只使用可信来源。

```sh
penhin module list
penhin --list-capabilities
penhin module install voice-input --wheel /path/to/penhin_asr-0.1.0-py3-none-any.whl
penhin --enable voice-input
```

实验性的语音输入需要实际的 ASR wheel、PortAudio、录音设备和[模型文件](https://github.com/penhin/penhin-plugins/tree/main/plugins/asr)。把 `PENHIN_ASR_MODEL_DIR` 指向本地模型目录。启用后输入 `/voice-input:transcribe` 开始录音，Enter 结束，Esc 取消。转写结果进入草稿，检查后再发送。

## JSON 自动化

`penhin-core` 处理单会话请求，标准输出返回 JSON，流式文本写入标准错误。默认服务商为 OpenAI，其他服务商用 `--provider` 指定。后续命令使用同一个工作区、会话 ID 和模型。

```sh
penhin-core --model MODEL_ID "查找测试入口"
penhin-core --session SESSION_ID --status
penhin-core --session SESSION_ID --model MODEL_ID --reply WAITING_ID --approve
penhin-core --session SESSION_ID --model MODEL_ID --reply REQUEST_ID --answer "保留旧字段名"
```

工具审批使用 `waiting.id`，可用 `--deny` 拒绝。普通问题使用 `request.id`。每次都读取最新返回的 ID。中断结果经人工核实后，用 `--resolve CALL_ID --result` 记录 ToolResult JSON，再单独继续会话。参数说明见 `penhin-core --help`。

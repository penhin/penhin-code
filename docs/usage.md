# Penhin Code 使用指南

[快速开始](../README.md#快速开始) · [桌面客户端](#桌面客户端) · [终端](#终端) · [权限](#规划和权限) · [恢复会话](#恢复会话) · [协作](#多任务协作) · [自动化](#json-自动化)

本页对应仓库源码。已安装版本支持的命令以会话内的 `/help` 和 `penhin --help` 为准。

## 工作区与配置

打开要处理的项目，说明目标、需要保留的行为和验收方法。常用约定可以写进项目根目录的 `AGENTS.md`。子目录也可以有自己的 `AGENTS.md`，更靠近目标文件的约定优先。内置文件工具会检查沿途的约定，Shell 和插件不会自动读取这些文件。

桌面和终端共用凭据、默认模型和工具权限。需要更换服务商时，在桌面打开「设置 → 模型」，或在终端使用 `/login` 和 `/model`。

- 用户配置保存在 `~/.penhin/config.json`。凭据默认存入系统密钥环。改用文件存储后，凭据会以明文写入 `~/.penhin/auth.json`。
- 进程环境和用户的 `~/.penhin/.env` 优先于项目 `.env`。个人服务地址和凭据放在用户配置中。
- 使用项目自定义地址时，将该服务商的地址和项目专用 API 密钥直接写在同一个项目 `.env` 中。使用可信的 HTTPS 或本机 HTTP 地址。项目配置不展开变量，不能借用个人凭据。不要提交密钥文件。

## 桌面客户端

桌面包自带 Python。安装版可在「设置 → 关于」检查更新，便携版升级时请解压到新目录并保留随包提供的 `runtime/`。从源码启动见[开发指南](development.md#运行桌面客户端)。

- **Windows x64** 需要 WebView2 Runtime。运行安装程序，或完整解压便携包后启动 `penhin-desktop.exe`。遇到共享目录文件锁错误时，换用本地磁盘上的工作区。
- **Linux x64** 可在下载目录执行 `sudo apt install ./Penhin-Code-Linux-x64.deb`，然后从应用菜单启动。便携版解压后运行 `./penhin-code/penhin-desktop`，需要兼容的 glibc、GTK 3、WebKitGTK 4.1 和 D-Bus。系统密钥环需要可用的 Secret Service。

### 工作区和任务

| 操作 | 入口 |
| --- | --- |
| 切换工作区、新建或查找会话 | Ctrl+O、Ctrl+N、Ctrl+K |
| 选择模型和推理强度 | 输入框下方的模型菜单，选择作用于当前工作区 |
| 添加文件、目录或图片 | 回形针菜单或拖入输入框。文件引用由模型按需读取 |
| 查看后台任务、回到待审批会话 | Ctrl+J 或 `/tasks` |
| 查看当前 Git 改动 | Ctrl+Shift+G 或 `/review` |
| 查看账号额度与本机调用统计 | 「设置 → 用量」，分别显示服务商提供的额度和本机记录 |
| 归档、恢复或删除 | 右键点击空闲 Solo 会话归档，在「已归档」中恢复或永久删除 |

切换工作区会保留原会话的草稿和附件，后台任务可以继续运行。永久删除会移除该会话、附件和对应报告，项目源文件会保留。请避免同时从多个客户端修改同一会话。

### 功能与编辑辅助

打开「设置 → 功能」或输入 `/settings features`。各项单独保存到本机，与终端的编辑偏好相互独立。

| 功能 | 默认 | 使用方式 |
| --- | --- | --- |
| 输入预测 | 关 | 回复完成且输入框为空时，模型根据最近对话和工具结果预测下一条消息。按 Tab 将灰色文字填入草稿，按 Esc 或直接打字放弃。采纳后仍需手动发送 |
| 英文拼写检查 | 关 | 暂停输入时在本机查词，点选候选才会替换单词 |
| 文件与路径 | 开 | 输入 `@` 引用项目文件或目录，也可以在本地命令中补全路径 |
| 命令与技能 | 开 | 输入 `/` 查看可用操作，输入 `/skill:` 查找工作区技能 |
| GitHub 议题 | 开 | 在有 GitHub `origin` 的项目中输入 `#42`。选中后才用本机 `gh` 查询标题、状态和正文节选，查询失败时保留链接 |

关闭自动辅助后，仍可用 Ctrl+Alt+S 或 `/settings editor` 手动检查拼写，在已完成的会话中用 `/editor` 请求一次输入预测。新会话中的 `/review recent` 根据本地 Git 提交起草复查请求。

### 变更审阅

从一轮答复中的「审阅变更」查看该轮记录的净变化。旧记录缺少证据或文件版本已变化时，可能只能看到文件清单。`/review` 打开当前工作区的 Git 差异，包含已暂存、未暂存和未跟踪的改动。审阅只读，按 Esc 返回对话。

## 终端

在项目目录执行 `penhin`。也可以指定工作区或只提交一次请求。`--once` 遇到审批或提问时仍需要你回答。

```sh
penhin --workspace ./my-project
penhin --once "找出导出功能的入口，先别修改文件"
```

| 操作 | 输入 |
| --- | --- |
| 查看快捷键、临时执行一条助手命令 | 空框按 `?`，或按 Alt+/ 保留草稿并输入命令 |
| 切换语言和主题 | `/settings language zh`、`/settings language en`、`/settings theme` |
| 查看执行报告、文件变化和命令退出码 | Ctrl+O |
| 选择模型或退出登录 | `/model`、`/logout` |
| 使用项目技能 | `/skill:名称 任务描述` |

用 `/settings editor` 查看终端编辑选项。用 `/settings editor spelling on` 开启英文拼写检查，需要在当前环境安装 `penhin-code[spell]`。将 `spelling` 换成 `opening`、`suggestions` 或 `reminders`，可以分别调整本地开场建议、模型后续问题和遗漏提醒。用 `off` 关闭对应功能。

## 运行中调整任务

| 目的 | 桌面 | 终端 |
| --- | --- | --- |
| 补充当前要求 | 点「补充」或用发送快捷键 | Enter |
| 优先纠偏 | Ctrl+Shift+Enter | 先按 Ctrl+X，再按 Ctrl+S |
| 排入下一项任务 | Alt+Enter | Alt+Enter |
| 取回未送达的内容 | 点「取回」 | 空框按 ↑ 取回最近一条，Alt+↑ 取回全部 |
| 暂停任务 | Esc | Esc |

`/queue` 可查看待发内容。补充不能代替审批和答复。优先纠偏可以中止部分搜索，已经开始的写入和命令仍可能完成。快速连按两次 Esc 可以尝试撤回尚未产生进展的 Solo 消息。暂停和撤回都不会还原已写入的文件。

要临时了解进展，可以用 `/status`。用 `/btw 刚才哪一步失败了？` 单独询问模型，旁问只读最近保存的对话和工具结果，不执行工具，问答也不会写入主会话。

## 规划和权限

输入 `/plan` 后描述需求。规划期间可以读取资料、提问和修订方案。确认实施后，工具仍遵循当前权限。桌面从模式菜单调整权限，终端使用 `/settings permission` 或 Shift+Tab。

| 模式 | 处理方式 |
| --- | --- |
| `default` | 常见只读查询直接执行，文件修改和其他命令通常需要确认 |
| `auto-review` | 普通项目编辑可直接执行，受保护文件和其他命令由模型审核，无法判定时交给你确认 |
| `full-access` | 跳过工具审批，规划和工作区限制仍然生效 |

**Shell 命令直接以本机权限执行，没有系统沙箱。** 请核对完整命令、目标路径和文件差异。可以拒绝并说明理由。选择会话授权前请确认范围，参数变化后可能需要重新审批。

任务空闲时，输入 `! git status --short` 可在确认后查看输出。用 `$ git diff --stat` 可把结果放入草稿，核对后再发送。交互终端还可用 Alt+$ 进入本地 Shell，输入 `exit` 返回。规划期间或工作区有专属输入时，本地命令受限。

## 恢复会话

桌面从工作区的会话列表重新打开。断线时先刷新会话，核对最后一轮的状态再决定是否重发。终端在同一工作区运行以下命令，用实际编号替换 `SESSION_ID`。

```sh
penhin --sessions
penhin --inspect-session SESSION_ID
penhin --resume SESSION_ID
```

`/chat history all` 列出检查点，`/chat restore 12` 恢复到修订号 12，Solo 中可用 `/chat fork` 创建分支。**恢复对话不会回滚文件或撤销命令。** 如果工具执行结果未知，先核对实际文件或日志，再记录结果并继续，避免重复执行。

工作区的 `.penhin/` 保存会话、执行报告和日志。`--state-dir` 只改变会话目录。相对路径在 `penhin` 中相对于所选工作区，在 `penhin-core` 中相对于启动目录。

## 多任务协作

用 `/mode coordinator` 开启协作，`/mode solo` 返回单会话。桌面和交互终端也支持 Ctrl+T。需要分工时说明目标文件、依赖和检查命令。登记的必要检查通过后，下游任务才会放行。成员的审批和提问需要分别处理。

- **隔离修改**。默认共用工作区。在已有提交的 Git 仓库根目录，可以明确要求用 Git worktree 隔离修改。遇到写回冲突时用 `git worktree list` 查找保留的副本。
- **专属输入**。终端用 `/access --reserve gateway.log` 限制协作成员读取，`/access --release gateway.log` 解除。启用期间会限制命令执行和新建工作树。限制不覆盖 Solo、外部进程或已经发出的内容。
- **项目记忆**。`/memory` 查看约定、主题和待确认建议。模型提出的记忆需要你确认才会保存。桌面可从项目菜单管理记忆、专属输入和子任务模型。

## 可选模块

`penhin module list` 列出模块，`penhin --list-capabilities` 查看可用能力。使用 `penhin --enable CAPABILITY` 为当前会话启用指定能力。桌面用 `/module` 管理已安装的能力。插件在本机运行，请只安装和启用可信来源的模块。

## JSON 自动化

`penhin-core` 将会话快照作为 JSON 写到标准输出，流式文本和工具输出写到标准错误。执行时必须指定模型，默认服务商为 `openai`。在同一工作区中使用实际的模型和会话编号。

```sh
penhin-core --model MODEL_ID "查找导出入口"
penhin-core --session SESSION_ID --status
```

根据最新快照选择下一步。工具审批使用 `waiting.id`，普通提问使用 `request.id`。请核对请求后选择对应操作。

```sh
penhin-core --session SESSION_ID --model MODEL_ID --reply WAITING_ID --approve
penhin-core --session SESSION_ID --model MODEL_ID --reply REQUEST_ID --answer "保留旧字段名"
```

拒绝时把 `--approve` 换为 `--deny`。手动核实中断结果后，可用 `--resolve CALL_ID --result` 和 ToolResult JSON 记录结果，再单独继续会话。参数组合见 `penhin-core --help`。

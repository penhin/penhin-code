# Penhin Code

Penhin 是在本地项目目录中运行的命令行 coding agent。它可以读取和修改文件、运行命令，并把会话保存在当前项目中。

## 开始使用

安装后，进入你想处理的项目目录，直接运行：

```powershell
penhin
```

首次使用时输入 `/login`，按提示选择 Provider 并登录。随后直接描述你的需求即可：

```text
帮我理解这个项目的结构，并找出测试入口。
```

一次性执行而不进入交互界面：

```powershell
penhin --once "解释这个项目的主要模块"
```

## 安装

推荐通过 pip 安装：

```powershell
python -m pip install --user penhin-code
```

如果从源码运行，克隆后在仓库根目录执行：

```powershell
python -m pip install --user -e .
```

重新打开终端后即可使用 `penhin`。如果 Windows 提示找不到命令，请将 Python 用户 Scripts 目录加入 `PATH`。

## 常用命令

```text
/login                 登录或保存 API Key
/logout                删除已保存的凭据
/auth status           查看认证状态
/model                 选择模型
/permission <mode>     调整工具执行权限
/status                查看当前会话状态
/plan                  开启规划模式，然后输入需求
/help                  查看全部本地命令
```

Penhin 默认创建新会话。使用 `penhin --resume <id>` 恢复指定会话，使用 `penhin --sessions` 可查看已有会话。

在输入框开头键入 `/` 查看命令和可用 skill，继续输入可过滤候选。使用方向键或 Tab / Shift+Tab 切换，Enter 接受补全，再按 Enter 执行；Esc 关闭列表。Skill 使用 `/skill:名称`，可追加任务描述；列表包含本地 `skills/**/SKILL.md` 与当前已激活插件提供的 skill。

## 规划与实现

默认模型工具为 `read`、`edit`、`bash`，以及普通工作和规划中都可用的结构化澄清工具 `ask_user`。`/plan` 是用户显式输入的本地 CLI 命令，会出现在帮助和补全中，模型无法调用它，也不能自行开启规划模式。输入 `/plan` 后，再描述需求，模型会根据你的设想逐步澄清。过程中可以提出多组问题，每组提供三个选项和「其它」。选择「其它」后，选项会切换为空白输入框，不显示占位文字或键位提示。

问题回答只用于完善计划，不代表同意实施。模型最后展示一份完整计划，由你选择「实施计划」或「计划有问题」。选择实施后自动继续，具体工具调用仍遵守当前权限设置；选择计划有问题后，可在空白输入框中反馈，模型随后修订计划并重新等待批准。

取消会暂停规划；回答、反馈、待答问题和最终批准都随会话保存，也随分支和派生会话恢复。恢复后可输入待选项目的编号或直接反馈。

规划期间可通过 `read` 浏览目录、按文件名模式查找文件、搜索代码内容并读取文件，禁止执行修改和 shell 命令。目录结果支持分页，内容搜索超限时可缩小目录或关键词；这些操作沿用工作区边界及忽略规则。规划状态与权限模式独立，不能通过切换到 `full-access` 跳过方案选择。上下文仍会自动压缩，也可以使用 `/compact [提示]` 手动压缩；压缩不占用模型工具目录。任务进度管理工具和功能已移除，不再创建或更新任务、待办记录。

每次构建模型请求时扫描当前工作区 `skills/**/SKILL.md`，把每个 skill 的 `name`、`description`、`location` 放入 system prompt，模型按需通过 `read` 读取正文；不提供 `load_skill` 工具。新增或修改 skill 后下次模型请求即可刷新元信息，显式 `/skill:名称` 仍可加载当前内容。

`edit` 支持携带 `read` 快照 ID 的多文件 `edits`，所有快照校验通过后才应用修改；旧的单文件精确替换输入仍可用。新文件通过 `bash` 创建，遵守同一权限及规划限制。当前聚焦单 Agent；多 Agent 编排实现已移除。普通澄清取消后可随会话恢复，回答不授予实施或工具权限。能力归属及后续依赖见 [模型能力契约](docs/model-capabilities.md)。

## 插件

当前采用可信本地执行：启用插件意味着信任其代码及依赖，插件拥有宿主用户可用的系统访问权限。签名和摘要验证用于确认来源与完整性；broker 授权只约束经过 broker 的请求，不构成操作系统隔离。现阶段插件功能不以沙箱交付为前提，范围和后续依赖见[可信本地执行决策](docs/adr/0003-trusted-local-execution-before-sandboxing.md)。

插件必须由用户显式安装，既不会随 Penhin 内置，也不会自动激活。安装已签名、已验证的 Artifact 后，再授权并在当前会话中激活：

```text
/plugin install <name> <source> [--project|--global]
/plugin authorize <name>
/plugin activate <name>
```

若要一步完成验证安装、授权并在当前会话启用，可使用：

```text
/plugin add <name> <source> [--project|--global]
```

`--project` 是默认值：Artifact 和 `plugins.lock.json` 写入当前项目的 `.penhin/`。`--global` 则写入 `~/.penhin/`。安装时会验证 Artifact 的发布者、签名、内容摘要、依赖锁和模型资产锁。更新也采用相同的验证安装流程；当前会话仅会在执行 `/plugin reload` 后切换到新 Artifact。

## 当前架构

Python 应用包现在是 `penhin_code`，原 `penhin` 命令继续可用。导入应用模块或编写旧平台 Plugin 时使用 `penhin_code.*`；`penhin` 导入名留给独立 Agent 内核。凭据格式、`.penhin/` 数据目录和旧 CLI 会话格式保持原有约定。升级已有环境时重新安装当前源码，不要继续混用仍导出 `penhin` 的旧发行包。

### 新内核接入

`penhin-core` 使用独立 Penhin 内核，提供文件读取与带快照校验、逐次批准的编辑流程。它复用应用现有的文件工具和工作区限制，支持流式文本、检查等待状态、跨进程恢复，以及执行结果未知时的人工核对。模型由调用者指定。

在两个相邻仓库的父目录创建独立环境并安装当前源码：

```sh
python -m venv .venv-penhin-core
# 激活环境后：
python -m pip install -e './penhin[dev,providers,keyring]' -e './penhin-code[dev,core]'
penhin-core --workspace ./my-project --provider openai --model YOUR_MODEL "Read README.md and improve its introduction"
```

凭据使用内核 AuthService 的环境变量规则；当前入口不读取旧 CLI 的登录配置。普通文本流输出到 stderr，stdout 返回 JSON，包含 session ID、状态、等待请求 ID 和待批准的具体参数。编辑前需要 `read` 返回的 snapshot_id；重启后重新读取并校验文件，外部修改会导致冲突而不会覆盖。

```sh
penhin-core --workspace ./my-project --session SESSION_ID --status
penhin-core --workspace ./my-project --model YOUR_MODEL --session SESSION_ID --reply REQUEST_ID --approve
# 拒绝本次调用时改用 --deny；继续达到限制或已核对的会话：
penhin-core --workspace ./my-project --model YOUR_MODEL --session SESSION_ID
# 先自行核对文件，再记录结果；记录后不会自动继续：
penhin-core --workspace ./my-project --model YOUR_MODEL --session SESSION_ID --resolve CALL_ID --result '{"value":"verified file contents"}'
```

新会话保存在工作区的 `.penhin/core-sessions/`，也可显式指定 `--state-dir`。恢复时校验工作区身份；状态查询使用内核 `Session.inspect()`，不依赖 pending 的内部字段。该入口的当前范围是 read/edit；原交互 CLI 的规划、shell 和旧 Plugin 平台仍由原执行链提供，旧 JSONL 不自动导入。`tests/test_core_host.py` 用假模型和真实文件工具启动多个独立进程验证上述流程，无需凭据或付费请求；安装 core extra 后纳入测试，基础安装会跳过它。

执行入口为 `AgentRunner.run / resume`：模型响应写入会话，工具逐个经过 `run_tool` 的校验与审批，执行结果保存后再继续调用模型。需要输入时返回请求；CLI 负责展示和收集回答。插件提供的工具合入同一目录，经过相同的执行入口。

| 模块 | 职责 |
| --- | --- |
| `cli/` | 终端、命令、输入与展示 |
| `agent/` | 执行循环、会话、规划与澄清、上下文压缩 |
| `tools/` | 工具目录、审批和执行、工作区文件与命令操作 |
| `runtime/`、`providers/`、`auth/` | 模型选择、调用与重试、Provider 协议、凭据 |
| `plugins/` | 安装验证、授权、激活、贡献、输入增强与生命周期 |
| `infrastructure/` | 配置、原子文件写入、进程指标 |

本轮移除多 Agent／DAG／后台 Worker、编排数据库、独立评测平台和 Linux 沙箱预检及实验代码；同时删除通用阶段状态机、运行信封、事件总线和 Tool Effect 协议。插件平台继续保留。旧实验设计保存在 [Linux Sandbox 文档](docs/linux-sandbox.md)，尚未交付操作系统隔离。

## 验证安装与开发

```powershell
penhin --version
```

源码检验使用标准工具：

```powershell
python -m pip install -e ".[dev]"
python -m pytest -q
python -m compileall -q penhin_code
```

`penhin-eval` 和 `--quality-gate` 入口已移除。测试使用假模型和临时工作区验证主链路，真实模型检查需要显式启用。

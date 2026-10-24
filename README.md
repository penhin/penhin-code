# Penhin Code

Penhin Code 是围绕 [Penhin 内核](https://github.com/penhin/penhin) 运行的本地 coding CLI。Penhin 负责模型调用、工具执行、会话、等待恢复、认证和插件运行；penhin-code 提供终端交互、编码工具、工作区规则和规划流程。

## 安装

Python 3.11+。从源码开发时，把 `penhin` 与 `penhin-code` 放在相邻目录，在本仓库执行：

```sh
uv sync --extra dev
uv run penhin
```

`pyproject.toml` 的 uv source 指向相邻仓库的 Penhin 源码。也可以在独立虚拟环境中安装两个项目：

```sh
python -m venv .venv
# 激活环境后，在 penhin-code 仓库中执行：
python -m pip install -e '../penhin[providers,keyring]' -e '.[dev]'
penhin
```

发行包依赖 `penhin[providers,keyring]>=0.1,<0.2`。发布 penhin-code 前，需要先发布满足当前接口的 Penhin 版本。两个项目的 Python 导入名分别是 `penhin_code` 和 `penhin`。

## 开始使用

进入目标项目，运行 `penhin`，首次使用输入 `/login`，选择 Provider 和模型，然后描述需求：

```text
帮我理解这个项目的结构，并找出测试入口。
```

```sh
penhin --workspace ./my-project
penhin --once "解释这个项目的主要模块"
penhin --sessions
penhin --resume SESSION_ID
penhin --inspect-session SESSION_ID
```

`--provider`、`--model` 可覆盖本次选择。`--once` 执行一个输入，遇到审批或问题时仍会收集回答；无人值守脚本使用下文的 JSON 入口。

```text
/login                 登录或保存 API Key
/logout                删除已保存的凭据
/auth status           查看认证状态
/model                 选择模型
/thinking              设置模型推理强度
/permission <mode>     default、auto-review、full-access
/status                查看当前会话与模型
/plan                  为下一条需求开启规划
/compact [提示]        压缩上下文，保留历史检查点
/force-snip [轮次]      从模型上下文隐藏指定的完整轮次
/session               查看内核会话状态
/tree [revision]       列出检查点，或恢复指定版本
/fork [revision]       从当前或指定版本派生会话
/rename <name>         为会话命名
/plugin                查看已安装的原生 Penhin 插件
/help                  查看全部命令
```

输入框开头键入 `/` 可补全本地命令及 `skills/**/SKILL.md`。Skill 使用 `/skill:名称`，可追加需求；每次模型请求会刷新工作区 skill 元信息与 `AGENTS.md`。这些业务上下文由宿主投影，原始会话由内核保存。

认证使用 Penhin 的 `AuthService`，应用负责选择凭据位置：系统钥匙串使用 `penhin-code` 服务名，文件后端为 `~/.penhin/auth.json`。文件凭据是明文，首次选择该后端时会提示确认。内核优先读取已保存凭据，再读取环境变量；钥匙串不可用而环境凭据已设置时可直接运行。模型能力数据来自 `penhin.models`，自定义模型 ID 也可使用。

## 工具、规划与恢复

内置工具为 `read`、`edit`、`bash`、`ask_user`，均使用原生 `penhin.Tool`，参数 Schema 与执行校验由同一个 Pydantic 模型生成。`read` 支持目录分页、文件名过滤、内容搜索和文件快照；`edit` 支持快照校验的多文件修改，并保留单文件 `path/old/new` 精确替换；`bash` 用于新建文件和运行检查。

`/plan` 只能由用户开启。规划期间只允许 `read` 和 `ask_user`，包括插件在内的其它工具都会被拒绝。模型通过问题完善需求，随后展示完整计划；回答问题不等于批准实施。选择「实施计划」后自动继续，工具调用仍遵守当前权限。选择「计划有问题」后可输入反馈，再次等待完整计划批准。

澄清支持三项建议及自由文本。问题、逐项答案、规划反馈和批准随内核会话保存；取消输入后可以恢复。执行前保存检查点，执行结果未能确认时不会盲目重跑。

所有入口共用 `.penhin/core-sessions/`，可用 `--state-dir` 覆盖。恢复时校验工作区身份。`/tree` 使用内核的数字 revision；恢复或派生对话不会撤销文件、Shell 等外部副作用。

## 插件属于 Penhin

插件发现、加载、命名空间、运行租约、事件、上下文变换和生命周期全部由 Penhin 提供。penhin-code 只提供终端命令，并将同一个 `PluginRuntime` 传给内核 Agent。

先用 pip 安装可信插件，再显式激活已安装的 `penhin.plugins` entry point 或 Python 工厂：

```sh
python -m pip install /path/to/plugin-project
penhin --plugin my_plugin:create
# 已声明 entry point 的包也可直接使用名称：
penhin --plugin notes
```

```text
/plugin list
/plugin activate my_plugin:create
/plugin active
/plugin deactivate notes
```

工厂不接收 CLI 参数，返回原生 `penhin.Plugin`：

```python
from penhin import Plugin, tool

@tool
def greeting(name: str) -> str:
    """Return a greeting."""
    return f"Hello, {name}"

def create() -> Plugin:
    return Plugin("notes", "1", tools=(greeting,))
```

工具名由内核生成，如 `notes__greeting`。完整插件接口见 [Penhin 的 Plugin 说明](https://github.com/penhin/penhin#plugin)。异步回调在同一个宿主事件循环运行。默认权限下插件工具等待审批，用户可选择仅批准本次或在本会话批准相同工具契约与参数；`full-access` 下允许执行，规划限制始终生效。停用插件后，尚未批准的旧调用不能继续执行。退出时先排空正在运行的工作，再清理插件与模型连接。

插件是可信的进程内 Python 代码，权限钩子和工作区检查不构成操作系统沙箱。激活只作用于当前进程；恢复涉及插件的会话时，需再次显式提供相同插件。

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

审批用 `waiting.id`；宿主问题用 `request.id`，每次回答后使用新返回的 ID。`--status` 和记录核对结果的 `--resolve` 无需模型和凭据。`--plugin` 可重复传入，所有入口均不会隐式激活插件。

## 代码边界与验证

源码放在 `src/`；安装后的 Python 包名为 `penhin_code`，发行包名为 `penhin-code`。以下路径均相对于 `src/`。

| 模块 | 职责 |
| --- | --- |
| `penhin` 依赖 | Agent 执行、原生工具校验、会话存储、恢复、压缩、Provider、认证、插件运行 |
| `cli/` | 终端、命令、回答与展示 |
| `agent/` | 编码提示、规划/澄清流程、内核到终端的适配、宿主元数据 |
| `tools/` | 原生编码工具、文件快照、工作区规则 |
| `permissions.py` | 权限模式与会话审批记录，直接使用原生工具及其指纹 |
| `runtime/`、`auth.py` | 模型选择、应用配置、凭据位置 |
| `infrastructure/` | 应用配置、文件写入、进程指标 |

领域术语见 [CONTEXT.md](CONTEXT.md)。工具、会话与插件的内核接口以 [Penhin 文档](https://github.com/penhin/penhin#readme)为准。

```sh
uv run pytest -q
uv run python -m compileall -q src
uv build
```

离线测试覆盖主 CLI、跨进程审批/恢复、文件冲突、规划与澄清、原生插件生命周期和终端展示，无需真实账户或付费模型请求。

## 旧版本升级

旧版占用 `penhin` 导入名的 penhin-code 应先移除或使用新虚拟环境。旧 `.penhin/sessions/*.jsonl` 不自动迁移，旧 YAML/Artifact 插件不加载；插件需改用原生 `penhin.Plugin`。已有会话文件和插件文件不会被删除。

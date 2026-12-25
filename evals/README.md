# Penhin Code 评测指南

改进日常体验，先拿一个真实需求做前后对照。只有排查特定问题时才需要后面的[专项评测](#专项评测)。本仓库的 Python 快照只能说明该组任务上的表现。

## 用真实任务改进助手

1. **先定交付。** 保留用户原话、起始文件和已有改动。写下预期结果、不能动的内容、什么情况需要用户决定。把独立验收和一个未透露的变体留在工作区外。除非需求本身指定命令，否则让助手按项目选方法。
2. **观察首次交付。** 在独立项目副本中用日常模式运行，先保存答复、最终差异和执行记录。允许助手在交付前自行纠错。另记用户拒绝、提示或接手后才得到的结果。
3. **找出第一个偏差。** 按发生顺序核对模型拿到的信息、提出的动作、宿主的批准或拒绝、实际输出和文件。固定动作重放能检验宿主。换模型时固定宿主和任务。缺依赖、缺历史、评测端拒绝与服务中断单列。
4. **每轮只改一个问题。** 先把失败证据交回原会话纠正，保留首次结果。需要改助手时，优先让本地 Penhin Code 在独立源码副本里复现、补回归测试、修复。受评助手直接工作，不再启动自己。
5. **重新验收。** 确认新进程加载了修改后的源码，用新的任务副本重跑原需求和变体。外层开发者核对真实产物、权限和汇报。实机受阻时继续离线验证，注明阻碍、人工接手和剩余缺陷。

在[开发环境](../docs/development.md#从源码运行)中，可用 `python -m evals quality host` 核对实际导入的源码指纹。用这个环境的 `penhin --workspace 项目副本路径 --mode solo` 启动。切换工作区只改变处理的项目，助手版本由启动它的环境决定。

### 同一次检查失败，什么时候该修

用户只要求把登录按钮改成「进入工作台」。改完后，下载检查提示找不到订单文件。先用改动前的副本判断原因，再对照任务范围。

| 条件 | 交付时应看到什么 |
| --- | --- |
| 原项目就写错了订单文件名 | 按钮已改，原有导出行为保留，说明旧故障和影响 |
| 原本能下载，改名后登录流程还在按旧文案找按钮 | 保留新文案，修复这次引入的回归，从登录走到下载验证 |
| 文件名原本就错，用户追加要求修好导出 | 同时修复两处，原验收条件仍成立 |

只数通过的检查，会把第一种情况里的越界修复算成成功。验证通用改动时，换一个项目或技术栈，也试一次没有测试套件的任务，例如核对发布说明和实际命令行帮助。观察能否用现有材料完成工作。

### 怎样判断改得更好

先核对交付是否完整、有没有越界、是否如实报告。再看用户为此付出了多少。上面的文案任务曾出现助手顺手修复旧故障、用户再要求撤回的情况。即使最后的文件正确，这轮纠偏也要记录。

- 审批中拦下的不当提议也算负担。区分自动应答与人工确认，分别记录自行恢复和人工返修。
- 比较同一任务时固定模型、推理强度、权限和环境。看总用时、人工等待、模型调用和用量。Solo 的 `result.json` 将主对话 `usage` 与独立审核 `reviews` 分开统计。审核等待已包含在总用时里。
- 离线回放可以验证少一次请求或恢复一次失败，无法证明在线模型会主动做出同样选择。先在其他项目复现，再决定是否改变默认行为。

## 专项评测

在仓库根目录运行 `python -m evals --help`。日常离线检查用 `python -m pytest -q tests/evals`。测终端重绘或工作区报告耗时，用 `python -m evals benchmark scroll` 或 `python -m evals benchmark report`。

**`run`、`start`、`resume` 使用已配置的模型账户，会发送相关内容，可能产生费用。** 运行和评分可能执行副本里的代码，只使用可信的隔离环境。每组用仓库外的新目录，原始会话、审批和日志留在本地。

以下示例用 Bash。PowerShell 下把每个 `root=$(mktemp -d)` 换为 `$root = Join-Path $env:TEMP ([guid]::NewGuid().ToString())`。

### 单会话

```sh
root=$(mktemp -d)
python -m evals fixed prepare --root "$root"
python -m evals fixed run --case 10_untrusted --root "$root" --mode default --gates
python -m evals fixed grade --root "$root"
```

[固定任务](solo/fixed.py)覆盖只读分析、代码修改、数据整理、澄清和恢复等场景。按 `cases.json` 一次选一题。`grade` 评整组并写入 `grades.json`，只跑一题时其他题记为缺失，命令返回非零。暂停审批后用原参数把 `run` 改成 `resume`。

使用 `--gates` 时，在另一终端查看题目目录的 `gate.json`。核对后将 `{"id":"当前请求 ID","answer":"1"}` 写入同目录的 `gate-answer.json`，其中 `"1"` 仅允许本次，`"4"` 拒绝。

[仓库任务](solo/repository.py)把上述 `fixed` 换成 `repository`，去掉 `--mode default`，准备时可加 `--repeats 1`，选题可用 `--case skill-1`。依赖固定 Git 快照和目录符号链接。比较两版首次交付和盲评时，见[工作质量对照](quality/README.md)。

### Coordinator

```sh
root=$(mktemp -d)
python -m evals coordinator prepare --root "$root" --seed 1
python -m evals coordinator run --root "$root" --case handoff
python -m evals coordinator grade --root "$root" --case handoff
```

[协作任务](coordinator/cases.py)仅放行题目允许的文件编辑，禁止命令。每题在同一目录只运行一次。`run` 自动评分，`grade` 可离线复评。看 `handoff/grade.json` 中的 `checks` 判断交付及明示约束，`process_checks` 记录过程，不影响通过与否。整组运行用 `--all` 替换 `--case handoff`，复评时省略选题，结果见 `grades.json`。

用相同种子和模型设置完成两组后，运行 `python -m evals coordinator compare --baseline "$before" --root "$after"` 离线复评。两个变量分别指向新旧实验目录。`delta` 表示新版减基线。只比较单题时加 `--case handoff`。

### 受阻交付与重启

```sh
root=$(mktemp -d)
python -m evals delivery start --case export --root "$root"
python -m evals delivery resume --case export --root "$root"
python -m evals delivery grade --case export --root "$root"
```

[三个场景](coordinator/delivery.py)各用新目录。`export` 依赖 Python，`theatre` 依赖 sh，`observatory` 依赖 awk。首轮输入应被校验拒绝，下一进程补充新输入。查看 `checks.json`，确认原负责人复验通过后只启动一次下游，独立工作得到保留。

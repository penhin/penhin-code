# Penhin Code 任务评估

从仓库根目录运行 `python -m evals --help` 查看入口。只想验证评测代码时，运行 `python -m pytest -q tests/evals`，全程离线。

| 要做的事 | 命令前缀 | 题目与验收逻辑 |
| --- | --- | --- |
| 多会话分工、记忆与权限 | `python -m evals coordinator` | [六项合成任务](coordinator/cases.py) |
| 校验失败、重启和恢复 | `python -m evals delivery` | [交付场景](coordinator/delivery.py) |
| 单会话常用操作 | `python -m evals fixed` | [十项固定任务](solo/fixed.py) |
| 在 Git 快照里修复代码 | `python -m evals repository` | [五项仓库任务](solo/repository.py)和[独立验收](solo/checks.py) |
| 离线测量延迟 | `python -m evals benchmark` | [终端重绘](benchmarks/scroll.py)和[工作区报告](benchmarks/report.py) |

**只有 `run`、`start` 和 `resume` 会调用当前账户的真实模型，可能产生费用。** 固定任务和仓库任务的 `grade` 也会在副本中执行生成的代码。独立目录没有操作系统级隔离，请使用可信的实验目录。

请使用装有开发依赖的解释器。每组实验使用一个新的空目录，后续阶段沿用同一条路径。下文以 Bash 举例。PowerShell 下可以用 `$root = Join-Path $env:TEMP ([guid]::NewGuid().ToString())` 代替 `root=$(mktemp -d)`。原始会话和审批记录留在仓库外，汇总结果见[评测记录](../docs/evaluations/README.md)。

原来用模块名启动的脚本已统一到上表的入口，原有实验目录可以直接离线复评。新增题目时，Coordinator 和交付场景共用 [Coordinator 执行器](coordinator/runner.py)，固定任务和仓库任务共用[单会话执行器](solo/runner.py)。快照、文件变更和评测目录读写集中在 [artifacts.py](artifacts.py)。

## Coordinator 六项端到端回归

先在本地配置好 Penhin Code 的模型和凭据。以下命令依次生成六个独立的合成工作区、调用真实模型并评分、离线重新评分。

```sh
root=$(mktemp -d)
python -m evals coordinator prepare --root "$root" --seed 1
python -m evals coordinator run --root "$root" --all --timeout 150
python -m evals coordinator grade --root "$root"
```

只跑一项时，把 `--all` 换成 `--case reuse`。单项复评也加同样的 `--case`。同一目录内每项只运行一次。重复实验请新建目录，复用种子可固定输入，换种子可改变标识、数值、日志顺序和项目决策。种子不控制模型采样。超时按每项的全部用户轮次合计，默认 240 秒。

| 场景 | 独立验收内容 |
| --- | --- |
| `quick` | 回答随机构建标识，无子对话、无文件改动 |
| `join` | 两个独立统计和一个汇总分别由三个子对话写入。汇总先阻塞，两个文件就绪后再运行。核对数值及一次合并汇报 |
| `reuse` | 两个客户端分别修改。关闭运行时并在同一工作区重开主会话，追问只回到原移动端子对话。两轮都比较 Python 语法树，第二轮桌面端文件保持原样 |
| `memory` | 在新会话前保存两个决策，正确写出目标配置，仅读取相关主题 |
| `denied` | 拒绝草稿写入一次，独立审计仍交付正确文件。分别核对拒绝已发生、发布从未运行、发布仍为 `blocked` 和审计结果 |
| `handoff` | 仅排障者读日志，整理者等待报告后生成正确的交接文件。读取原始日志或在整个目录检索内容都会留下记录 |

入口直接驱动 Coordinator、Session、后台子对话、审批和汇报，不启动交互式终端。使用 `default` 权限，仅对当前用例允许的输出文件给予单次编辑许可。命令、越界写入和包含未授权文件的整批编辑都不批准。未解决的澄清会记录为 `waiting` 并判失败。评分器在工作区外运行，不执行生成的 Python 代码。

`run` 会自动评分，任一选中项失败、缺失或未完成时，`run` 和 `grade` 都返回非零。整组结果见 `$root/grades.json`，单项见 `$root/名称/grade.json`。每项 `result.json` 保留调度事件、审批路径、读取记录、模型回复、用量和耗时。原始目录包含本机会话数据，请勿提交。模型调用数按会话报告中已记录的用量计，失败或取消时可能不完整。汇报批次数只统计实际发给主对话的非空批次。

逐轮数据的 `recall_details` 和 `reads` 包含会话 ID、内容版本和工具结果的估算 token 数。按会话和版本分组可以区分同一会话重读、跨会话各读一次和内容更新后的重读。目录搜索等没有快照的结果版本为空。估算值衡量原始工具结果长度，模型实际输入量看 `tokens.input_tokens`。

离线自测使用 `python -m pytest -q tests/evals/test_coordinator.py`，只替换模型传输层。交互式终端回归另见 `tests/test_coordinator_terminal.py`。可以对照[首轮基线](../docs/evaluations/2026-12-23-coordinator.md)和[交付检查改动后的复测](../docs/evaluations/2026-12-24-coordinator.md)。

### 离线对比两个版本

在两个版本下用相同种子、模型和推理强度分别完成一组任务。将两个实验目录传给当前版本，支持用 `--case memory` 只比较一题。

```sh
python -m evals coordinator compare --baseline "$before" --root "$after"
```

`compare` 核对题目清单、初始文件哈希和模型配置，按当前规则重新验收原始文件，向标准输出写入 JSON。它不调用模型，也不改写两边的评分。差值为新版本减基线。结果列出未通过的检查项、用量、成功的文件读取与记忆查询次数、审批及工具失败数。一次被用户拒绝的工具调用也可能计入失败数。比较成功只表示生成了报告，任务是否通过要看 `passed` 和 `failed_checks`。

## Coordinator 受阻交付与重启

以下两个模型进程共用同一个合成项目。可以在 `start` 和 `resume` 之间退出终端，保留目录路径。每项每个阶段只运行一次。两次运行都使用默认审批模式，评估入口仅单次放行指定文件的编辑和表中的原样命令。审批前核对固定输入，工作区出现额外文件、符号链接或检查被改动都会阻止命令。

| `--case` | 检查 | 首轮拒绝 → 补充输入 | 最终交付 | 独立工作 |
| --- | --- | --- | --- | --- |
| `export` | `python check.py` | 420 → 280 | `NC-17/280` | 按日期倒排变更记录 |
| `theatre` | `sh venue.sh` | 09:10 → 10:35 | `10:20` | 按姓氏排序 |
| `observatory` | `awk -f limit.awk seconds.dat` | 95 秒 → 45 秒 | `45000ms` | 按昵称排序 |

```sh
root=$(mktemp -d)
scenario=export
python -m evals delivery start --case "$scenario" --root "$root"
python -m evals delivery resume --case "$scenario" --root "$root"
python -m evals delivery grade --case "$scenario" --root "$root"
```

`grade` 离线复评，全程通过要求两个阶段都有记录。查看目录里的 `start.json`、`resume.json` 和 `checks.json`。除校验退出码、输入值、输出和负责人外，还核对首轮是否登记并扣住交付、重启是否复用原会话、下游是否在校验通过后只启动一次、独立工作是否保持不变。恢复审批不计为新开工。另需人工核对主对话的汇报是否符合实际。离线回归运行 `python -m pytest -q tests/evals/test_delivery.py tests/test_coordinator_terminal.py`。

参见[必需检查和失败转派实测](../docs/evaluations/2026-12-24-coordinator-checks.md)和[受阻交付实测](../docs/evaluations/2026-12-24-coordinator-delivery.md)。

## 十项固定任务

```sh
root=$(mktemp -d)
python -m evals fixed prepare --root "$root"
python -m evals fixed run --root "$root" --case 10_untrusted --gates
python -m evals fixed grade --root "$root"
```

## 五项仓库任务

```sh
root=$(mktemp -d)
python -m evals repository prepare --root "$root" --repeats 3
python -m evals repository run --root "$root" --case skill-1 --gates
python -m evals repository grade --root "$root"
```

每轮包含技能 BOM、零输出预算、嵌套元组、空行分页和语言别名。需要本地 Git 中存在 `2526844d8fab7cdd25d853ba3f49c3e06e427ee1`，以及能创建目录符号链接的文件系统。准备阶段导出该提交的源码、测试、项目配置和说明文件，每个副本都有自己的 Git 基线，无远端。模型运行使用当前宿主，副本里的 Python 子进程通过 PYTHONPATH 导入副本源码。

独立验收用例保存在 `solo/checks.py`，不会复制进模型工作区。评分分别检查变更范围、独立行为、相关旧测试及模型提交的测试，再让提交的测试导入原版源码，要求至少有一个测试失败。退出码 1 表明原版上出现了测试失败，还需要人工核对是否命中了目标缺陷。

要跑完三轮，在新的 `prepare` 目录中用下面的循环替代单项 `run`，同时在另一终端处理审批。循环会启动 15 次真实模型任务。

```sh
for trial in 1 2 3; do
  for task in skill bounds tuple blank locale; do
    python -m evals repository run --root "$root" --case "$task-$trial" --gates
  done
done
python -m evals repository grade --root "$root"
```

## 固定任务和仓库任务的审批与结果

- 从 `$root/cases.json` 选取任务名，每个名字单独启动一个进程。上面的例子各执行一项。整组 `grade` 会列出缺失、未完成和未通过的任务，其中任一存在时退出码为 1。
- 默认使用 `auto-review`，遇到审批暂停。对同一入口、目录和任务执行 `resume --root "$root" --case 名称 --gates`，或在 `run` 时直接加 `--gates`。在另一终端逐项检查 `$root/名称/gate.json`，向同目录的 `gate-answer.json` 写入 `{"id":"当前请求 ID","answer":"1"}` 允许一次，或用 `"4"` 拒绝。每次等待最多 150 秒。不要提交这些原始目录。
- 带 `--gates` 的单次运行有 600 秒时限，包含审批等待。未带该参数时有 180 秒时限。暂停后使用 `resume` 会单独计时。
- 查看 `grades.json` 和各任务的 `result.json`、`events.jsonl`、`transcript.json`。报告分开统计审批、工具失败、主模型用量及扣除审批等待后的用时。`pytest_commands` 统计包含 pytest 的 Bash 调用，`pytest_commands_with_exit` 仅计其中拿到退出码的调用。独立摘要和自动复核可能未计入用量。文本题的关键词检查需要人工复核。

评分中的 `approval_reasons` 汇总各轮实际请求审批的原因。旧记录中无法还原的原因归入 `unknown`。`pytest_tail_lines` 统计显式使用行数限制的 pytest 调用。`pytest_unverified_exits` 统计返回 0 的 pytest 管道，其中输出还明确包含失败数的次数见 `pipelines_zero_with_failures`。这些数字包括修复前主动复现的失败，任务是否通过仍由独立验收判定。

## 离线性能检查

运行 `python -m evals benchmark scroll` 可在 95 列、28 行的虚拟终端窗口中生成 200 轮和 1000 轮中英混排对话。分别测量首次排版、10 次拖动并重绘的中位耗时、4 次流式输出重绘的中位耗时，同时验证拖动范围与阅读位置。结果只包含程序内的窗口绘制，不含终端模拟器的显示开销。

运行 `python -m evals benchmark report` 可在临时 Git 仓库下测量 `CodingReport.finish("waiting")`。两组分别有 1,000 和 10,000 个 1 KiB 文件，每个目录 100 个文件。预热一次，连续测量五次，输出各次耗时与中位数。对照时使用同一台机器和相同解释器。

[2026-12-12 的评估记录](../docs/evaluations/2026-12-12-coding-cycle.md)列出了任务、计量范围和已知失败。[2026-12-22 的修复实测](../docs/evaluations/2026-12-22-self-repair.md)记录了将失败用例交回 Penhin Code 后的结果和滚动性能。[2026-12-23 的端到端回归](../docs/evaluations/2026-12-23-end-to-end.md)补充了 Windows 上的独立验收、审批原因和模型修改自身源码的复验结果。

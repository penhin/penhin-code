# Penhin Code 评测

在仓库根目录使用[开发环境](../docs/development.md#从源码运行)。先运行 `python -m evals --help` 查看入口。

比较同一 Python 仓库中两版的首次交付，使用[工作质量对照](quality/README.md)。`python -m evals quality list` 列出 20 道任务。这组题明确要求 pytest，不能据此判断助手自己会选什么验证方式。

评估日常使用时，从自然需求出发，在工作区外独立验收。分别记录首次交付、助手自行纠错和人工介入后的结果。审批中拦下的不当提议也算用户负担。参见[一次跨项目实测](solo/2026-12-24-trust.md)和[减少宿主拦截后的六组对照](solo/2026-12-24-reduction.md)。

## 离线验证

```sh
python -m pytest -q tests/evals
python -m evals benchmark scroll
python -m evals benchmark report
```

三条命令分别验证日常评测流程、终端重绘和工作区报告耗时。需要固定 Git 快照的测试另用 `python -m pytest -q -m history tests/evals` 运行，依赖见[工作质量对照](quality/README.md)。已有实验可以用 `grade` 复评。固定任务、仓库任务和工作质量评测会执行副本里的代码，请只使用可信目录。

## 真实模型评测

**`run`、`start` 和 `resume` 会使用已配置的模型账户，可能产生费用。** 每组实验在仓库外新建一个空目录，同一组的各阶段使用相同路径。原始会话、审批和日志留在本地。

下文用 Bash 的 `root=$(mktemp -d)` 创建目录。PowerShell 下改用 `$root = Join-Path $env:TEMP ([guid]::NewGuid().ToString())`。

### Coordinator

```sh
root=$(mktemp -d)
python -m evals coordinator prepare --root "$root" --seed 1
python -m evals coordinator run --root "$root" --all --timeout 240
python -m evals coordinator grade --root "$root"
```

[六项任务](coordinator/cases.py)分别检查只读回答 `quick`、并行汇总 `join`、重启续改 `reuse`、选择性记忆 `memory`、拒绝写入 `denied` 和受限交接 `handoff`。仅放行题目允许的文件编辑，禁止命令。每题在同一目录中只能运行一次。

`checks` 检查交付及题目明示的限制，全部满足才算 `passed`。`process_checks` 单独记录会话复用、选择性回忆、预先登记依赖等过程信息，不影响退出码。交接题要求只有排障者读日志，有报告记录，且排障者完成后整理者才请求写入。提前登记依赖和收到报告后再派工都可以。并行汇总题明确要求一次安排三人，仍检查依赖和启动顺序。

`run` 会自动评分。选中的任务有失败、未完成或缺失时，`run` 和 `grade` 返回非零。整组结果见 `grades.json`。只跑一题时将 `--all` 换成 `--case reuse`，复评时也带上 `--case reuse`，结果见 `reuse/grade.json`。

### 受阻交付与重启

```sh
root=$(mktemp -d)
python -m evals delivery start --case export --root "$root"
python -m evals delivery resume --case export --root "$root"
python -m evals delivery grade --case export --root "$root"
```

[三个场景](coordinator/delivery.py)各用一个新目录。`export` 依赖 Python，`theatre` 依赖 sh，`observatory` 依赖 awk。首轮输入被校验拒绝，下一进程补充新输入。查看 `checks.json`，确认复用原负责人、校验通过后只启动一次下游、保留独立工作。

### 单会话任务

```sh
root=$(mktemp -d)
python -m evals fixed prepare --root "$root"
python -m evals fixed run --case 10_untrusted --root "$root" --gates
python -m evals fixed grade --root "$root"
```

[固定任务](solo/fixed.py)共十题。运行[仓库任务](solo/repository.py)时将 `fixed` 换成 `repository`，准备阶段可加 `--repeats 1`，选题示例为 `--case skill-1`。本地 Git 需包含脚本指定的提交，文件系统需支持目录符号链接。验收会分别运行[独立测试](solo/checks.py)、原有测试和提交的回归测试，并用旧源码验证能否复现缺陷。

每次按 `cases.json` 选择一题。使用 `--gates` 时，在另一终端核对题目目录的 `gate.json`，将当前请求的 ID 和决定写入同目录的 `gate-answer.json`，例如 `{"id":"当前请求 ID","answer":"1"}` 表示仅允许本次，`"4"` 表示拒绝。暂停后用 `resume` 替换 `run` 继续。两套任务的 `grade` 都给整组评分，未执行的题目记为缺失。

## 离线对比两个版本

分别用相同种子、服务商、模型和推理强度完成 Coordinator 实验，把两个目录传给当前版本。

```sh
python -m evals coordinator compare --baseline "$before" --root "$after"
```

`compare` 核对输入清单与模型配置，重新评分后输出 JSON，不改写原结果。可加 `--case handoff` 单独比较一题。查看 `passed` 和 `failed_checks` 判断是否通过，查看 `failed_process_checks` 定位过程差异。`delta` 为新版减基线。实际输入用量看 `input_tokens`，原始读取结果的长度估算仅供排查重复读取。

2026-12-24 的一次对照使用 DeepSeek Flash、推理强度 `high`、种子 1。按当时的评分规则，基线 `2f95425` 通过 5/6，改进版 `2423660` 通过 6/6。唯一分差来自基线在受限交接中没有预先登记依赖，两版均正确交付。总输入从 333,042 降至 320,037 token，主要来自重启续改题，单轮结果不足以推断长期趋势。历史报告和原始统计可用 `git ls-tree -r --name-only 23d5604 docs/evaluations` 查找。

# Penhin Code 任务评估

普通 pytest 只验证评分逻辑。这里的 `run` 和 `resume` 使用当前账户的真实模型，可能付费。请从仓库根目录使用装有开发依赖的解释器，给每组实验新建一个目录。评估会在副本里执行模型生成的代码，独立目录没有操作系统级隔离。只在适合执行这些代码的环境中运行。

## 十项固定任务

```sh
root=$(mktemp -d)
python -m evals.exploratory_probe prepare --root "$root"
python -m evals.exploratory_probe run --root "$root" --case 10_untrusted --gates
python -m evals.exploratory_probe grade --root "$root"
```

## 五项仓库任务

```sh
root=$(mktemp -d)
python -m evals.repository_tasks prepare --root "$root" --repeats 3
python -m evals.repository_tasks run --root "$root" --case skill-1 --gates
python -m evals.repository_tasks grade --root "$root"
```

每轮包含技能 BOM、零输出预算、嵌套元组、空行分页和语言别名。需要本地 Git 中存在 `2526844d8fab7cdd25d853ba3f49c3e06e427ee1`，以及能创建目录符号链接的文件系统。准备阶段导出该提交的源码、测试、项目配置和说明文件，每个副本都有自己的 Git 基线，无远端。模型运行使用当前宿主，副本里的 Python 子进程通过 PYTHONPATH 导入副本源码。

独立验收用例保存在 `repository_checks.py`，不会复制进模型工作区。评分分别检查变更范围、独立行为、相关旧测试及模型提交的测试，再让提交的测试导入原版源码，要求至少有一个测试失败。退出码 1 表明原版上出现了测试失败，还需要人工核对是否命中了目标缺陷。

要跑完三轮，在新的 `prepare` 目录中用下面的循环替代单项 `run`，同时在另一终端处理审批。循环会启动 15 次真实模型任务。

```sh
for trial in 1 2 3; do
  for task in skill bounds tuple blank locale; do
    python -m evals.repository_tasks run --root "$root" --case "$task-$trial" --gates
  done
done
python -m evals.repository_tasks grade --root "$root"
```

## 审批与结果

- 从 `$root/cases.json` 选取任务名，每个名字单独启动一个进程。上面的例子各执行一项。整组 `grade` 会列出缺失、未完成和未通过的任务，其中任一存在时退出码为 1。
- 默认使用 `auto-review`，遇到审批暂停。对同一入口、目录和任务执行 `resume --root "$root" --case 名称 --gates`，或在 `run` 时直接加 `--gates`。在另一终端逐项检查 `$root/名称/gate.json`，向同目录的 `gate-answer.json` 写入 `{"id":"当前请求 ID","answer":"1"}` 允许一次，或用 `"4"` 拒绝。每次等待最多 150 秒。不要提交这些原始目录。
- 带 `--gates` 的单次运行有 600 秒时限，包含审批等待。未带该参数时有 180 秒时限。暂停后使用 `resume` 会单独计时。
- 查看 `grades.json` 和各任务的 `result.json`、`events.jsonl`、`transcript.json`。报告分开统计审批、工具失败、主模型用量及扣除审批等待后的用时。`pytest_commands` 统计包含 pytest 的 Bash 调用，`pytest_commands_with_exit` 仅计其中拿到退出码的调用。独立摘要和自动复核可能未计入用量。文本题的关键词检查需要人工复核。

评分中的 `approval_reasons` 汇总各轮实际请求审批的原因。旧记录中无法还原的原因归入 `unknown`。`pytest_tail_lines` 统计显式使用行数限制的 pytest 调用。`pytest_unverified_exits` 统计返回 0 的 pytest 管道，其中输出还明确包含失败数的次数见 `pipelines_zero_with_failures`。这些数字包括修复前主动复现的失败，任务是否通过仍由独立验收判定。

## 离线性能检查

运行 `python -m evals.benchmark_scroll` 可在 95 列、28 行的虚拟终端窗口中生成 200 轮和 1000 轮中英混排对话。分别测量首次排版、10 次拖动并重绘的中位耗时、4 次流式输出重绘的中位耗时，同时验证拖动范围与阅读位置。结果只包含程序内的窗口绘制，不含终端模拟器的显示开销。

运行 `python -m evals.benchmark_report` 可在临时 Git 仓库下测量 `CodingReport.finish("waiting")`。两组分别有 1,000 和 10,000 个 1 KiB 文件，每个目录 100 个文件。预热一次，连续测量五次，输出各次耗时与中位数。对照时使用同一台机器和相同解释器。

[2026-12-12 的评估记录](../docs/evaluations/2026-12-12-coding-cycle.md)列出了任务、计量范围和已知失败。[2026-12-22 的修复实测](../docs/evaluations/2026-12-22-self-repair.md)记录了将失败用例交回 Penhin Code 后的结果和滚动性能。[2026-12-23 的端到端回归](../docs/evaluations/2026-12-23-end-to-end.md)补充了 Windows 上的独立验收、审批原因和模型修改自身源码的复验结果。

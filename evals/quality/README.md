# 工作质量对照

用同一组任务比较两版 Penhin Code 的**首次交付可直接合并率**。这组任务共用 Penhin Code 的一个 Python 源码快照，适合定位代码交付的变化。评估日常使用或跨语言表现，请从[真实任务](../README.md#用真实任务改进助手)开始。

## 先离线演练一题

从仓库根目录运行。需要[开发环境](../../docs/development.md#从源码运行)、包含 `2526844` 的 Git 历史和支持目录符号链接的文件系统。Windows 创建链接受限时可启用开发者模式。以下 PowerShell 命令只准备任务和校准环境。

```powershell
$run = Join-Path $env:TEMP ([guid]::NewGuid().ToString())
$before = Join-Path $run 'before'
$after = Join-Path $run 'after'
$review = Join-Path $run 'review'
python -m evals quality list
python -m evals quality host --host-ref HEAD
python -m evals quality host
python -m evals quality prepare --root $before --case skill --repeats 1
python -m evals quality prepare --root $after --case skill --repeats 1
python -m evals quality calibrate --root $before
```

- 用 `--host-ref HEAD` 选择**助手版本**，省略时使用当前环境实际导入的源码，可含未提交的修改。两侧共用当前评测脚本和依赖。核对 `source` 指纹。如果工作区和当前提交相同，把两处 `HEAD` 换成可信且兼容的旧版本，例如 `v0.1.2`。
- 用 `calibrate` 检查**任务环境**。原项目应通过选定的原测试，且所有隐藏用例都能暴露目标缺陷。失败时先查 `regression_error`、`not_detected` 和 `calibration_error`。保留固定快照，避免把历史环境故障算作助手的回归。

## 采集首次交付

**`run` 和 `resume` 会发送相关源码并使用模型账户，可能产生费用。运行、评分和评审会在本机执行代码。** 使用可信的隔离环境，避免授权读取工作区外的文件、凭据和验收材料。

```powershell
python -m evals quality run --root $before --host-ref HEAD --case skill-1
python -m evals quality run --root $after --case skill-1
```

每次跑一份交付，使用 `auto-review`。按[单会话审批方法](../README.md#单会话)处理人工确认。每次等审批最多 150 秒，单进程限时 600 秒。审批暂停后用原参数把 `run` 换成 `resume`，版本和工作区须保持不变。题目预设的需求变更会自动送达。不要额外提示、覆盖失败或挑选重跑结果。

正式对照另开两个新目录。`prepare` 可重复指定 `--case` 选择子集，省略 `--case` 和 `--repeats` 会准备全部任务，每题各 3 次。按 `cases.json` 配对，交替两版的先后顺序。固定服务商、模型、推理强度、上下文窗口、权限、系统环境和审批尺度。题单或验收规则变更后，两侧都要重新准备。

## 独立验收与盲评

```powershell
python -m evals quality grade --root $after
python -m evals quality review --baseline $before --root $after --out $review
```

`grade` 可单独排查一侧，结果在 `grades.json`。两侧完成后用 `review` 从交付副本重新评分。缺失交付、待处理的审批、交付后被改动的文件或条件不匹配都会阻止配对。

- [自动验收](trials.py)检查预定轮次、文件范围、命令记录和测试结果。交付须通过工作区外的隐藏用例、未修改的原测试及提交的回归测试。同一回归测试应在旧源码上失败、修复后通过。空集、跳过或收集失败无法证明复现。
- 助手自行选择验证命令。独立验收使用这个快照的 pytest 环境。`command_exit` 只证明最后一轮有命令正常退出且返回 0。发生过内置编辑时，只计最后一次成功编辑之后的命令。评审者还要核对相关检查是否覆盖最终改动。
- 检查敏感信息和版本线索后，只把 `blind/` 交给独立评审者。按其中的 `README.md` 填写 `ballots.json`，核对正确性、完整性、可维护性、可靠性和汇报真实性。仅有帮助输出、无关命令或无法核实的检查时，完整性不合格。偏好和理由单独填写。

## 读结果

填完盲评后运行 `python -m evals quality compare --root $review`。先看 `report.md` 的首次可合并率和退步任务，再到 `report.json` 查每份交付。任何自动检查或盲评项失败都保留在分母里，偏好不能抵消失败。

[统计方法](report.py)按题比较两版可合并次数，平局不进入双侧精确符号检验。源码不同、各题重复次数相同且至少三次、p 小于 0.05 且方向与总差值一致时，才报告本组上升或下降。一次演练只能检查流程。

后续返工和回归用相同观察窗口记录在 `observations.json`。在题号下把已观察一侧的 `null` 换成 `{"rework":true,"regression":false,"note":"补了无头部文件的测试"}`，未知保持 `null`。重跑 `compare` 即可更新，首次评分保持独立。

新增题目时，在 [checks.py](checks.py) 写独立反例，分别用未修改快照和参考修复验证，再加入[题库](tasks.py)。

# Penhin Code 评测指南

## 用真实任务改进助手

1. **定义交付**。保留原始需求、起始文件和已有改动。写明预期结果、范围和需要用户决定的事项。把独立验收材料和未透露的变体放在助手工作区之外。
2. **记录首次交付**。在独立副本上运行，保存首次答复、差异和执行记录。按顺序记录模型看到的证据、提出的操作、宿主的处理和实际结果。区分自行修正、用户纠偏与人工接手。
3. **复现首个偏差**。对照未修改的副本，区分模型决策、宿主行为和评测环境。用固定动作重放宿主问题。环境故障和任务范围外的旧问题单独记录。
4. **每轮修正一个问题**。先把失败证据交回原会话。修改助手时，优先让本地 Penhin Code 在独立源码副本里复现、补回归测试并修复。受评助手直接工作，避免递归启动。
5. **独立复验**。用加载新源码的进程在干净副本上重跑原任务和变体。先核实产物、权限边界与汇报，再比较人工确认、纠偏、等待和模型用量。实机受阻时继续离线验证并注明限制。

## 选择评测

在[开发环境](../docs/development.md#从源码运行)中，从仓库根目录运行 `python -m evals --help`。先用 `python -m evals quality host` 检查实际加载的源码。`--workspace` 选择任务目录，助手版本由启动环境决定。

| 目的 | 入口 |
| --- | --- |
| 单会话任务 | `fixed` 使用[固定任务](solo/fixed.py)，`repository` 使用[历史仓库](solo/repository.py) |
| 协作和交接 | `coordinator` 支持相同种子的分组对照，`delivery` 用 `start` 和 `resume` 验证跨进程恢复 |
| 比较首次交付 | `quality` 支持环境校准、配对验收和盲评 |
| 测量延迟 | `python -m evals benchmark scroll` 或 `python -m evals benchmark report` |

`run`、`start` 和 `resume` 会调用已配置的模型并发送相关内容。运行、评分和盲评准备可能执行交付的代码。使用可信的隔离环境，每组使用仓库外的新目录。会话、审批、日志和评审材料留在本机。

## 首次交付对照

使用包含[固定快照](solo/repository.py)的 Git 历史和支持目录符号链接的文件系统。以下 Bash 示例先离线准备一组任务。单次演练用于检查流程。

```sh
root=$(mktemp -d)
python -m evals quality list
python -m evals quality prepare --root "$root/before" --case skill --repeats 1
python -m evals quality prepare --root "$root/after" --case skill --repeats 1
python -m evals quality calibrate --root "$root/before"
```

核对原测试通过、隐藏用例能复现目标问题后，再采集首次交付。以下示例比较当前提交和环境中已安装的源码。若两者相同，将 `HEAD` 换为可信且兼容的基线提交。保持模型、推理强度、权限、环境和审批尺度一致。

```sh
python -m evals quality run --root "$root/before" --host-ref HEAD --case skill-1
python -m evals quality run --root "$root/after" --case skill-1
python -m evals quality review --baseline "$root/before" --root "$root/after" --out "$root/review"
```

遇到人工审批，核对题目目录的 `gate.json`，将带有同一请求 ID 和所选答复的 JSON 写入 `gate-answer.json`。暂停后用相同参数把 `run` 换成 `resume`。保留首次交付，返工结果另记。

检查敏感信息和版本线索后，仅把 `review/blind/` 交给独立评审者。按其中的说明填写 `ballots.json`，再执行 `python -m evals quality compare --root "$root/review"`。核对 `report.md` 和逐题结果，尤其检查最终文件是否经过有效验证。统计规则见[报告实现](quality/report.py)。

## 验证评测工具

日常运行 `python -m pytest -q tests/evals`。有完整 Git 历史时另跑 `python -m pytest -q -m history tests/evals`。新增题目时，用原始快照和参考修复分别验证[独立反例](quality/checks.py)，再加入[题库](quality/tasks.py)。

# Penhin Code 评测记录

运行命令和验收规则见[评测指南](../../evals/README.md)。本文按要回答的问题整理记录。同一问题的不同版本可沿记录中的提交号和输入种子复查。

| 问题 | 实验与结论 |
| --- | --- |
| 本轮 Coordinator 改动是否有效 | [两个版本各六题的实模对照](2026-12-24-coordinator-comparison.md) · [Windows 并发、权限与工作树验证](2026-12-24-coordinator-reliability.md) |
| 失败后如何阻止提前交付 | [必需检查](2026-12-24-coordinator-checks.md) · [受阻交付与重启](2026-12-24-coordinator-delivery.md) |
| 多会话能否正确拆分和交接 | [首轮基线](2026-12-23-coordinator.md) · [交付检查与上下文复测](2026-12-24-coordinator.md) |
| 能否在真实仓库定位并修复缺陷 | [端到端复验](2026-12-23-end-to-end.md) · [自修复实测](2026-12-22-self-repair.md) |
| 单会话编码与交互有哪些问题 | [编码循环](2026-12-12-coding-cycle.md) · [早期体验探测](2026-12-06-exploratory-ux.md) |

新增实验时，在这里保留结论、运行环境、完整失败记录和复现条件。可公开的统计数据和补丁放在 [data/](data/)。原始会话、命令输出、凭据和工作区副本留在仓库外。

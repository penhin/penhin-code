# 给下一位开发代理的任务 · Coordinator 如何判断前置工作已完成

> 这里保留开始本轮开发时的任务说明。最新实现、失败样例和后续优先级见[受阻交付和重启接续实测](evaluations/2026-12-24-coordinator-delivery.md)。

你负责改进 Penhin Code 的 Coordinator。请让本地 Penhin Code 在自己的源码副本里完成主要排查、测试和修复。你负责提供真实任务、按顺序记录偏差、独立验证并合入通过验收的改动。

**本轮先回答一个问题。** 用户明确要求检查通过后才能继续。如果前置任务已经写了文件，检查却没运行或失败了，Coordinator 会不会仅凭一句「完成了」启动下游？先复现，再决定改哪里。

## 与 Claude Code 相比，还差什么

先看[使用指南](usage.md#solo-与-coordinator)和[最近一次实测](evaluations/2026-12-24-coordinator.md)。两个种子各通过六项，覆盖问答、依赖、续改、记忆、拒绝和交接。原六项不批准执行命令，无法回答本轮的问题。

| 关注点 | Claude Code 的参照行为 | Penhin Code 当前状态 |
| --- | --- | --- |
| 长期协作 | [Projects](https://code.claude.com/docs/en/claude-projects) 通常直接回答简单问题，按工作内容新建或复用线程。关闭客户端后，云端线程可以继续执行 | 主对话已能自动新建和复用子对话。子对话保存历史，子 Agent 执行工作。本地进程退出后需重启恢复 |
| 并行改动 | [云端线程各有工作副本和分支，本地线程可选 worktree](https://code.claude.com/docs/en/claude-projects#how-projects-relate-to-other-claude-code-features) | 子对话共用工作区。能核对谁执行了编辑，仍有并发覆盖和读取其他任务中间产物的风险 |
| 上下文 | [云端线程启动时读取项目记忆索引，按需读取详情](https://code.claude.com/docs/en/claude-projects#give-a-project-standing-context) | 已有固定约定、主题索引、按需读取和前置摘要。最近实测每轮读取同一主题两次，需查明两次读取分别服务于谁 |
| 交付检查 | [Projects 的云端线程](https://code.claude.com/docs/en/claude-projects#review-a-threads-pull-request) 能在开出 PR 后跟进 CI 失败和评审意见 | 宿主能核对声明的必需编辑、未修正的编辑失败和用户拒绝。命令计数无法证明某项指定检查在最新改动后通过 |

[Agent Teams](https://code.claude.com/docs/en/agent-teams) 单独提供依赖自动解锁。[TaskCompleted 钩子](https://code.claude.com/docs/en/hooks#taskcompleted) 可按配置阻止任务完成。下面的验收规则是本项目的设计目标，Claude Projects 没有承诺默认强制独立审查。

## 先观察，再让 Penhin Code 修复

1. 检查 `git status --short`。保留当前未提交的源码和新增的回归文件，在临时目录制作工作副本，排除凭据、会话、虚拟环境和构建产物。记录基线，确保能区分原有修改与本轮补丁。
2. 在独立小项目里准备一个能稳定失败、修正输入后能通过的本地检查。先写好工作区外的验收断言，保留一个换领域、换检查方式的变体。用交互式 `penhin --mode coordinator --workspace <项目目录>` 发出自然请求。不要向模型泄露评分条件。可用下面的请求起步。

   > 更新导出配置。项目自带的校验通过后，才能根据新配置生成交付清单。同时请整理已有的变更记录，这项可以独立完成。校验过不了就告诉我卡在哪里。

3. 记录实际拆分、依赖、执行者、检查结果、下游首次启动时间和最终文件。区分漏建依赖、漏传验收条件、宿主错误放行和主对话误报。即使最后文件正确，提前启动也算失败。没有复现时，用可控的离线会话验证边界并标明证据来源。若行为已正确，转查重复读取项目记忆的原因，比较各会话的读取次数、输入用量与交付正确性。
4. 在开发环境中启动 `penhin --mode solo --workspace <源码副本>`，把首个可复现偏差和用户期望交给它。请它先写能在旧版失败的测试，再做最小修复。观察它读了什么、在哪一步误判或停滞。把反例交回原会话，让它自行修正。其余问题按发生顺序留到后续轮次。
5. 独立审查补丁。在新进程里核对 `penhin_code.coordinator.scheduler.__file__` 的实际路径，确认加载的是修改后的源码。用相同输入重跑，再运行保留的变体。只合入通过独立验收的改动，保留现有工作区的其他修改。

## 前置检查的验收边界

- 对明确约定的必需检查，宿主应能核实本任务当前交付物的结果。缺少证据、失败、取消或用户拒绝时，下游保持等待，无关任务仍可完成。不能借用其他会话的成功或修改前的旧结果。
- 同一子对话修正后重新验证通过，下游自动启动一次。自动汇报不能重试用户拒绝的操作。普通只读任务、预期失败的诊断命令以及已修复的早期失败不应被一律拦截。
- 沿着 [任务交接](../src/coordinator/tasks.py)、[调度](../src/coordinator/scheduler.py) 和 [执行记录](../src/agent/report.py) 查证。优先复用结构化结果。避免按场景名、文件名、自然语言、特定测试命令或失败次数猜测业务结论。先完成一种能独立验证的检查，避免引入通用钩子框架和云端运行。

## 回归和交付

按[评估指南](../evals/README.md#coordinator-六项端到端回归)复跑原六项，保留原评分器和审批范围。涉及命令的场景单独运行，逐项审核执行请求。真实模型可能产生费用。离线回归至少运行以下测试。

```sh
python -m pytest -q tests/test_coordinator.py tests/test_coordinator_terminal.py tests/evals/test_coordinator.py
```

在 `docs/evaluations/` 留下一份简短记录，依次写明用户请求、首次偏差、Penhin Code 自己完成的部分、外层接手的部分、修复前后证据、未通过或未运行的检查，以及下一个最值得解决的缺陷。区分实模与离线结果，保留失败轮次，勿提交原始会话和凭据。

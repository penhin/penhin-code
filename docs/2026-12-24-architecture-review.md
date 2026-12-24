# Penhin Code 架构审视 · 2026-12-24

**建议保留这批提交，优先修正 `b1c8dff` 中三处限制。** 最值得先处理的是隔离工作树中的自主纠错。助手知道自己写错了，也提出了正确修复，但宿主要求用户介入。保护主工作区与允许助手在副本里继续修改可以同时做到。

[审查范围](https://github.com/penhin/penhin-code/compare/2f95425ab12a06d10e11a99f1432f2a60a5acb94...aa048ae40aea179504e021008c1f4c2f0ee0b089)从 `2f95425` 到 `aa048ae`，共 17 个提交，包含推送前本地已有的 11 个提交和后来新增的 6 个。第一批推送到 `5bb3193`，第二批到 `aa048ae`。下文记录审查时的行为和建议，尚未实施修复。

## 三处可以复现的限制

在 Windows、Python 3.12.10 下，用[离线模型回复](https://github.com/penhin/penhin-code/blob/aa048ae40aea179504e021008c1f4c2f0ee0b089/tests/helpers.py)驱动真实的 Penhin 会话、权限判断、文件读写和命令执行。这样可以固定模型的下一步选择，观察宿主是否允许它完成任务。结果不能说明真实模型遇到这些情况的频率。

### 1. 隔离工作树里，检查失败后连修正自己的代码也被拒绝

按[使用指南中的工作树流程](https://github.com/penhin/penhin-code/blob/aa048ae40aea179504e021008c1f4c2f0ee0b089/docs/usage.md#L59)，在临时 Git 仓库里给一个 Worker 分配 `calc.py`，要求实现加法，`python verify.py` 通过后才写回。沿用[现有工作树测试](https://github.com/penhin/penhin-code/blob/aa048ae40aea179504e021008c1f4c2f0ee0b089/tests/coordinator/test_workspace.py#L31-L68)的审批和执行流程，在 `aa048ae` 重放以下动作。

| 动作 | 实际结果 |
| --- | --- |
| 把占位实现改成 `return a-b` | 隔离副本编辑成功 |
| 检查 `add(3, 4) == 7` | 退出码 1，主工作区保持原样 |
| 在原授权文件中改为 `return a+b` | 宿主返回 `permission_denied`，要求等待用户决定 |

[调度器](https://github.com/penhin/penhin-code/blob/aa048ae40aea179504e021008c1f4c2f0ee0b089/src/coordinator/scheduler.py#L720-L729)为工作树任务和指定文件交付任务设置了相同的编辑范围。[会话权限判断](https://github.com/penhin/penhin-code/blob/aa048ae40aea179504e021008c1f4c2f0ee0b089/src/agent/session.py#L889-L895)在检查失败后同时禁止编辑和重新检查。

这条规则在[用户指定时间不可用](https://github.com/penhin/penhin-code/blob/aa048ae40aea179504e021008c1f4c2f0ee0b089/tests/coordinator/test_delivery.py#L469-L506)时有合理用途。助手需要用户决定是否改时间。加法实现出错时，用户想要的结果已经明确。

**下一轮优先验证**　在不改变用户要求的前提下，原负责人能否自行修正并重新检查。检查通过前不得写回主目录或放行下游。另用一个确实需要用户取舍的任务，确认助手仍会停下来询问。

### 2. 调大超时后，命令仍被当作原样重试

在同一轮 Solo 会话中使用 `full-access`，连续请求 `sleep 0.55`，依次设置 `timeout_seconds` 为 0.1、0.2、5。三次请求只改变等待上限。

| 实际加载的版本 | 前两次 | 第三次 | 命令执行次数 |
| --- | --- | --- | ---: |
| `2f95425` | 超时 | 正常结束 | 3 |
| `b1c8dff` | 超时 | 宿主拒绝 | 2 |
| `aa048ae` | 超时 | 宿主拒绝 | 2 |

[会话](https://github.com/penhin/penhin-code/blob/aa048ae40aea179504e021008c1f4c2f0ee0b089/src/agent/session.py#L868-L878)只用命令正文识别 Bash 操作。[报告逻辑](https://github.com/penhin/penhin-code/blob/aa048ae40aea179504e021008c1f4c2f0ee0b089/src/agent/report.py#L161-L184)在连续两次失败后拦截相同操作，任意一次成功读取又能清除计数。这个判断既漏掉了有效的参数调整，也无法确认助手真的调查了原因。

**建议**　保留[用户明确拒绝后不再重复申请](https://github.com/penhin/penhin-code/blob/aa048ae40aea179504e021008c1f4c2f0ee0b089/tests/agent/test_runner.py#L112-L122)的约束。单独核查连续失败拦截在真实任务中避免了多少无效执行，以及阻断了多少合理恢复，再决定是否保留。

### 3. 再读同一段文件时，模型拿不到要求的行号

创建含 16 行 `Hello world, one line here` 的文件。在一次 Solo 会话中先用 `line_numbers=false` 读取，再用 `true` 读取相同范围。比较工具的原始返回与下一次模型请求。

- `2f95425` 的模型收到带行号的正文。
- `b1c8dff` 和 `aa048ae` 的工具都返回了行号，模型只收到 `Unchanged page already shown above. Reuse its snapshot_id.`。

[读取工具](https://github.com/penhin/penhin-code/blob/aa048ae40aea179504e021008c1f4c2f0ee0b089/src/tools/files.py#L235-L255)用快照与行范围生成引用，没有包含展示格式。[上下文处理](https://github.com/penhin/penhin-code/blob/aa048ae40aea179504e021008c1f4c2f0ee0b089/src/agent/context.py#L206-L215)据此省略至少 256 个字符的重复结果。[历史样本](https://github.com/penhin/penhin-code/blob/aa048ae40aea179504e021008c1f4c2f0ee0b089/evals/quality/baselines/2026-12-24-cache.md#L35)中，20,665 行普通读取只有 181 行重叠。行重叠量无法直接换算成节省的模型用量。

**建议**　优先验证移除这项压缩的影响。若保留，应确保用户或模型请求的不同展示格式能完整到达模型。

## 哪些评测结论需要收窄

**Coordinator 的 5/6 → 6/6。** [历史对照](https://github.com/penhin/penhin-code/blob/c089bf04a8997ce31bc60a5456c22536a4917666/docs/evaluations/2026-12-24-coordinator-comparison.md#L19-L25)只跑了一个种子。唯一分差来自日志交接题。[任务](https://github.com/penhin/penhin-code/blob/aa048ae40aea179504e021008c1f4c2f0ee0b089/evals/coordinator/cases.py#L71-L76)要求只有排障者读原始日志，整理者拿到报告后再写文件。两版都满足了这两点，文件内容也正确。旧版等排障者完成才派整理者，[评分器](https://github.com/penhin/penhin-code/blob/aa048ae40aea179504e021008c1f4c2f0ee0b089/evals/coordinator/cases.py#L99-L109)还要求整理者先经历 `blocked`、`queued`。可以单独验证依赖登记，但这次分差不能证明用户拿到了更好的交付。

**质量评测给普通开发增加了历史依赖。** 在 `aa048ae` 的深度为 1 的本地克隆中运行 `python -m pytest -q tests/evals/test_quality.py`，8 项失败，1 项通过。失败都涉及缺少[固定快照 `2526844`](https://github.com/penhin/penhin-code/blob/aa048ae40aea179504e021008c1f4c2f0ee0b089/evals/solo/repository.py#L19)。[CI](https://github.com/penhin/penhin-code/blob/aa048ae40aea179504e021008c1f4c2f0ee0b089/.github/workflows/test.yml#L20-L24)已为此拉取完整历史。建议保留历史对照所需的固定版本，区分普通开发验证和依赖历史快照的评测。不得静默用 HEAD 替代原快照。

**首次交付仍缺乏整体改善证据。** [两版历史对照](https://github.com/penhin/penhin-code/blob/aa048ae40aea179504e021008c1f4c2f0ee0b089/evals/quality/baselines/2026-12-24.md#L1-L15)只启动了计划中 60 对的 41 对，首轮完整题单均为 8/20。[四次文案实测](https://github.com/penhin/penhin-code/blob/aa048ae40aea179504e021008c1f4c2f0ee0b089/evals/solo/2026-12-24-trust.md#L19-L33)重复了同一个任务。它们能帮助定位等待和人工干预，不能当作四个独立需求。

## 提交逐项判断

“保留”表示有明确用途或没有足够理由撤销，不代表已经证明产品整体进步。对照依据包括[并发与交付验证原始记录](https://github.com/penhin/penhin-code/blob/c089bf04a8997ce31bc60a5456c22536a4917666/docs/evaluations/2026-12-24-coordinator-reliability.md#L1-L15)和[工具错误重放](https://github.com/penhin/penhin-code/blob/aa048ae40aea179504e021008c1f4c2f0ee0b089/evals/quality/baselines/2026-12-24-cache.md#L37-L45)。

| 提交 | 判断 | 理由 |
| --- | --- | --- |
| [`672d3fe`](https://github.com/penhin/penhin-code/commit/672d3fe44e796778e1557bbdf89b02e149b14ecb) | 保留 | 终端缩小时保持底部跟随，兼顾手动上翻 |
| [`0569d66`](https://github.com/penhin/penhin-code/commit/0569d66ea0c3da879f42550c0f56982ab6828129) | 保留 | 保留样本换行，便于核对实际读取和用量估算 |
| [`2d53060`](https://github.com/penhin/penhin-code/commit/2d530609680744abf7c1587132cc929f04ada598) | 保留基础能力 | 防止并发覆盖，隔离交付前检查主目录冲突。锁不能约束外部程序 |
| [`0fe331d`](https://github.com/penhin/penhin-code/commit/0fe331d5522d6953ccf80f37b1b4e088e659eb22) | 保留 | 长期记忆由用户决定是否接受，减少并发读写冲突 |
| [`b1c8dff`](https://github.com/penhin/penhin-code/commit/b1c8dff228bdfa6643a34b57af40122a1642bda3) | 优先复查 | 保留权限边界和通过检查后才交付的要求，分别审查以上三处限制 |
| [`2423660`](https://github.com/penhin/penhin-code/commit/242366042f27e3e74953ef28b3c2c6154eb2d6f2) | 保留 | 说明权限、记忆和隔离工作树的操作边界 |
| [`b00420e`](https://github.com/penhin/penhin-code/commit/b00420e1b8dec6d2240d0a9c49676be7007da8b3) | 保留 | 统一评测命令，便于单独复评旧交付 |
| [`c089bf0`](https://github.com/penhin/penhin-code/commit/c089bf04a8997ce31bc60a5456c22536a4917666) | 保留证据 | 记录了六题对照的分差来源及样本局限 |
| [`31ba063`](https://github.com/penhin/penhin-code/commit/31ba0632feb4d298268dea18ce4ca814867fe2dd) | 保留 | 集中调度、项目状态和交付代码，方便追踪职责 |
| [`23d5604`](https://github.com/penhin/penhin-code/commit/23d5604c3a60c5de5f1f11393b41d3a565294081) | 保留 | 隔离终端、评测和工作目录，减少测试互相影响 |
| [`4c3610a`](https://github.com/penhin/penhin-code/commit/4c3610a6cc25142036232da4023ae7f27ebbd2ff) | 部分认可 | 简化用户文档有价值，删除历史报告索引增加了核查决策的成本 |
| [`eb8b0f5`](https://github.com/penhin/penhin-code/commit/eb8b0f5216ea731da468c608ad52f9c4c3ecd0f4) | 保留 | 工具测试在临时工作区读写，避免影响开发者的文件和锁 |
| [`8ee1bba`](https://github.com/penhin/penhin-code/commit/8ee1bbadb8a303b19699e3533f80429f7edd23e6) | 保留 | 同一错误在后续请求中保持一致。离线重放的 464 次续请求中，历史变化从 34 次降至 0 次 |
| [`5bb3193`](https://github.com/penhin/penhin-code/commit/5bb3193088c0252274263f4d930512014744f6a1) | 保留 | 回归测试覆盖合理更新旧预期时的正常结束和失败证据保留 |
| [`f6e8d0d`](https://github.com/penhin/penhin-code/commit/f6e8d0d28117be2ea142240df6f970663a43685b) | 复查成本 | 独立验收、匿名评审有用，普通测试对历史快照的依赖有额外成本 |
| [`9e7e767`](https://github.com/penhin/penhin-code/commit/9e7e767e238d48bef1a4230f11ba04c1feb9defb) | 保留 | 记录中断、未运行样本和缓存分析，避免只看成功交付 |
| [`aa048ae`](https://github.com/penhin/penhin-code/commit/aa048ae40aea179504e021008c1f4c2f0ee0b089) | 保留 | 区分自主完成、人工纠偏和评测环境的影响 |

## 推送时的验证状态

本地 Windows 全量验证为 884 项通过、3 项平台相关跳过。提交时复跑的 93 项相关测试全部通过。推送前未逐项审查本地已有的 11 个提交，交付时也只报告了本地结果。以下是 2026-12-24 18:42（UTC+8）核对的远端状态。

| 环境 | [第一批 `5bb3193`](https://github.com/penhin/penhin-code/actions/runs/51566172764) | [第二批 `aa048ae`](https://github.com/penhin/penhin-code/actions/runs/51566234721) |
| --- | --- | --- |
| Windows · Python 3.12 | [3 项失败，4 项错误](https://github.com/penhin/penhin-code/actions/runs/51566172764/job/159373238747) | [相同 7 个用例出现编码问题](https://github.com/penhin/penhin-code/actions/runs/51566234721/job/159373446815) |
| Ubuntu · Python 3.11 | 通过 | [终端交互测试超时](https://github.com/penhin/penhin-code/actions/runs/51566234721/job/159373446277) |
| Ubuntu · Python 3.12 | 通过 | 通过 |
| macOS · Python 3.12 | 通过 | 记录时仍在排队 |

[推送前的 Windows 检查](https://github.com/penhin/penhin-code/actions/runs/51487085230)已有同类编码错误。Ubuntu 超时发生在[等待模块列表输出](https://github.com/penhin/penhin-code/blob/aa048ae40aea179504e021008c1f4c2f0ee0b089/tests/cli/test_module_commands.py#L173-L178)时。仅凭两次运行无法确定原因。两项 CI 排查与上述宿主行为复现应分别跟踪。

## 后续离线验证

自动审批阻止了可能向外部模型发送源码的自修复运行。开发者在独立副本中接手测试和修改，用 Linux、Python 3.12.3 和固定模型回复驱动 Penhin 会话，逐项复现后用新进程复验。

1. [工作树纠错](../tests/coordinator/test_delivery.py)先遇到编辑被拒，允许修改后又遇到复验通过仍被拦截。现在原负责人能修正加法实现并复验。漏验或验后改动仍会阻止写回和交接。指定值交付被拒时仍需用户决定。
2. [命令重试](../tests/agent/test_runner.py)在两次超时后调大时限，第三次执行成功。用户拒绝后更改超时或输出行数仍不能在同一轮重复申请。移除连续失败计数后，无效重试也可能增加。
3. [文件重读](../tests/agent/test_runner.py)切换行号、指定起始行或命中缓存时，模型均收到请求的正文。[项目记忆](../tests/coordinator/test_memory.py)仍会去重。重复正文会占用更多上下文。
4. 追加验证发现，复验通过后询问报告语言，用户的回答会因首次检查失败而清空交付证据。改为判断最近一次指定检查后，该场景通过。

## 后续实测与工程验证

[六组真实模型对照](../evals/solo/2026-12-24-reduction.md)使用独立的虚构工作区。新版在工作树题自行纠错并交付，首轮通过数从 3/6 到 4/6，自动审批请求从 6 次到 10 次。两版在超时和预约题都自行拼接命令，未能执行检查。另开进程要求原样执行后，新版能调大超时取得结果，两版都在预约不可用时保留原值并询问。样本不足以判断整体趋势。

- [Coordinator 评分](../evals/README.md#coordinator)分开记录交付和过程。保留交接顺序和日志访问限制，单列预先登记依赖等观察项。
- [日常测试](development.md)可在深度为 1 的克隆中运行。单独的历史评测任务仍需固定快照 `2526844`。
- 在 Linux 上用受限编码复现了 Windows 日志中的 7 项失败，修正 JSON 读写和评测子进程编码。Python 3.11 下给模块命令处理增加延迟，复现了输出已显示、会话仍忙导致下一条命令被拒。终端测试现等待会话空闲。以上为本地验证，远端结果以新的 CI 运行为准。

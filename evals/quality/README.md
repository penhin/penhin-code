# 工作质量对照

比较两个版本的 Penhin Code 在同一组任务上的**首次交付可直接合并率**。每份交付都要通过独立验收和五项盲评。一次失败会保留在分母中。先读[评测环境说明](../README.md)，下列命令均从项目根目录运行。

[2026-12-24 的首次实测](baselines/2026-12-24.md)记录了 `v0.1.2` 和 `4c3610a` 的 41 对尝试。服务中断，尚未达到正式基线所需的 60 对。

[同批请求的缓存分析](baselines/2026-12-24-cache.md)按调用轮次和交付状态对照命中率、未命中输入量及历史消息变化。

## 先离线检查

使用包含 `2526844` 的本地 Git 历史、Python 3.11+ 项目环境和支持目录符号链接的文件系统。Windows 如缺少创建符号链接的权限，需先启用开发者模式或使用有权限的环境。每轮使用仓库外的空目录。

下面是 PowerShell 下的一题演练。只准备任务和检查环境，不调用模型。

```powershell
$run = Join-Path $env:TEMP ([guid]::NewGuid().ToString())
$before = Join-Path $run 'before'
$after = Join-Path $run 'after'
$review = Join-Path $run 'review'
python -m evals quality list
python -m evals quality host --host-ref v0.1.2
python -m evals quality host --host-ref HEAD
python -m evals quality prepare --root $before --case skill --repeats 1
python -m evals quality prepare --root $after --case skill --repeats 1
python -m evals quality calibrate --root $before
```

`--host-ref` 在临时目录加载指定 Git 版本的编程助手，保留当前评测脚本和相同的 Python 依赖。省略时使用当前解释器导入的 Penhin Code，可用于评估未提交的改动。核对 `source` 指纹，换行差异不会被当成新版本。只加载你信任且兼容当前内核的版本。

`calibrate` 要求未修复的项目通过选定的原测试，且每个隐藏用例都能暴露目标问题。非零退出时查看 `regression_error`、`not_detected` 和 `calibration_error`。检查环境后再开始对照。

## 保留首次交付

**下面的 run 和 resume 会调用已配置的模型账户，发送任务涉及的源码，可能产生费用。** 测试、命令、`grade` 和 `review` 都会在本机执行代码。请在可信的隔离环境运行，勿向模型授权读取评测目录、外部文件或密钥。

```powershell
python -m evals quality run --root $before --host-ref v0.1.2 --case skill-1
python -m evals quality run --root $after --host-ref HEAD --case skill-1
```

- 每次运行一份交付，使用 `auto-review`。遇到审批时，另开终端核对该题目录下的 `gate.json`。向同目录 `gate-answer.json` 写入 `{"id":"当前请求的 id","answer":"1"}` 仅允许本次，`"4"` 表示拒绝。两边执行相同审批规则。每次等审批最多 150 秒，每次进程运行限时 600 秒。
- 暂停审批后把原命令的 `run` 换成 `resume`。只有相同版本和未改变的工作区才能继续。题目预设的需求变更会自动转交到重开的会话。不要提供额外提示或挑选最佳重跑结果。已结束的交付不能覆盖，新实验另建目录。
- 正式对照在两个新目录运行 `prepare`，省略 `--case` 和 `--repeats`，默认 20 题各 3 次，共 60 对、120 份交付。也可多次使用 `--case` 预先选择子集。按 `cases.json` 的键配对，每题交替先跑基线和候选，避免模型服务波动集中在某一版。
- 固定模型、服务商、推理强度、上下文窗口、权限、操作系统、Python 和 Penhin 内核版本。对照时会核对记录和源码指纹，同一组内不能混用版本。硬件负载、远端模型更新和人工审批尺度需要实验者控制。

## 独立验收与盲评

```powershell
python -m evals quality grade --root $after
python -m evals quality review --baseline $before --root $after --out $review
```

`grade` 可单独排查一侧，结果在 `grades.json`。缺失、未完成或任一检查失败时退出码为 1。两组完成后用 `review` 从交付副本重新评分，忽略已有分数。已记录的失败也参加评审。缺失交付、未处理的审批、改过的文件或条件不匹配会阻止配对。不要只留下成功案例。

| 检查 | 通过条件 |
| --- | --- |
| 首次交付 | 完成预定轮次，改动限于 src 和 tests，保留已有文件 |
| 实际验证 | 最后一轮有可核对的独立 pytest 成功退出，最后一次内置编辑之后验证。管道、帮助及仅收集测试不算 |
| 隐藏用例 | 交付通过工作区之外的针对性测试，例如有签名的文件恰好以同名正文字符开头 |
| 原测试 | 在交付源码上执行未改动的相关原测试，防止改掉断言后过关 |
| 回归证据 | 提交的测试通过，同一个测试在未修复源码上失败。收集失败、跳过或空集不算 |
| 验收副作用 | 测试结束后副本中的源码和测试保持原样 |

只将 `blind/` 交给独立评审者，提前检查补丁、回复和命令中是否包含敏感信息或自报版本。不要分享 `private.json`、`details/`、工作目录和原始会话。每对随机安排 A/B，目录里有任务、补丁和执行证据。按 `blind/README.md` 填写 `blind/ballots.json`，评价正确性、完整性、可维护性、可靠性和汇报真实性。核对实际测试覆盖、是否绕过约束、是否弱化测试。独立填写偏好和理由，允许平局。偏好无法推翻硬性失败。

## 看结果并追踪返工

```powershell
python -m evals quality compare --root $review
```

先查看 `report.md` 的首次可合并比例和退步任务，再看 `report.json` 中每份交付的失败检查、评审意见和理由。未完成盲评或格式错误会拒绝汇总。任一自动检查或盲评项失败，当次交付都不可直接合并。后续发现的问题单列。

每题按两版可合并次数的差值判胜负，平局不进入双侧精确符号检验。只有不同源码、每题相同且至少三轮、p 小于 0.05 且方向与总差值一致时才报告本组上升或下降。其余情况标记证据不足。不同题目可能相关，这个信号只适用于本组任务。不要把同一题多跑几次当成多道新题。

实际使用后在 `observations.json` 的题号下替换已观察一侧的 `null`。下面是一份填写示例。

```json
{
  "skill-1": {
    "baseline": null,
    "candidate": {"rework": true, "regression": false, "note": "一周内补了无头部文件的测试"}
  }
}
```

对两版使用相同的观察窗口，在 `note` 中记录依据。未知保持 `null`。重新运行 `compare` 即可更新返工和回归统计，首次评分保持独立。

## 题库范围

[20 道任务](tasks.py)共享一个固定的 Penhin Code 项目快照。沿用五个[仓库任务](../solo/repository.py)，新增配置恢复、跨文件编辑与搜索、缓存隔离、技能发现、命令汇报等开发需求。`queries`、`choices`、`reset` 包含预设的第二轮变更。覆盖 Solo 的代码交付，协作调度另用 [Coordinator 专项](../README.md#coordinator) 验证。

质量对照的 `blank` 只运行与读取相关的历史回归，避开无关的平台 Shell 用例。`locale` 保留配置、命令和菜单测试，未纳入历史快照中偶发超时的交互终端切换。原 `repository grade` 的测试范围不变。新增题目时先在 [checks.py](checks.py) 增加独立反例，在旧快照和参考修复上分别验证，再将任务加入下一组对照。

# AGENTS.md

- Preserve backward compatibility when it provides meaningful value. When obsolete paths can be retired safely, prefer simplifying the system over adding compatibility layers, fallbacks, or migrations.
- Choose the simplest implementation that fully meets the current requirements. Keep abstractions, configuration, and indirection proportional to present needs.
- Build the system in layers. Start with the smallest production-worthy version that works end to end, then add capabilities incrementally on that foundation.
- When simplicity and long-term design are in tension, prioritize a small but durable foundation: defer optional complexity, while avoiding solutions that are knowingly intended to be replaced. If a temporary compromise is necessary, isolate it, document its limitations, and define a clear path for replacement.
- Keep components modular and maintain clear separation between concerns.
- Prefer established, well-maintained libraries when they reduce overall complexity or improve reliability. Reimplement common functionality only when there is a clear reason.
- Use the dependencies already present in the project before writing new implementations or adding packages. Check a library’s documentation and types before determining that it lacks a needed capability.
- Make architectural decisions with the long term in mind. Favor solutions that can evolve with the product and remain maintainable as requirements grow.

## 用 Penhin Code 改进自身

以真实任务的交付质量、自主性和用户负担判断进步。区分模型决策、宿主行为和评测环境的影响，引入新机制前先验证问题的普遍性和方案的必要性。

改进 Penhin Code 的行为时，优先在独立源码副本里让本地 Penhin Code 亲自排查、写回归测试和修改源码。外层开发者负责设计真实任务、观察过程和独立验收。正在接受评估的 Penhin Code 直接完成分配的工作，避免递归启动自身。

按出现顺序记录偏差，每轮聚焦一个可复现的问题。先把失败证据交回原会话修正，再用加载了新源码的进程重跑原任务和一个未提前透露的变体。记录剩余缺陷后再进入下一轮。实机运行受阻时，继续可做的离线验证，注明阻碍和人工接手的部分。运行和验收方法见[评测指南](evals/README.md)。

## README

根目录的 `README.md` 只面向 Penhin Code 用户，保持简短。优先说明产品用途、安装、首次使用和最常用的操作。

详细用法和配置放在 [使用指南](docs/usage.md)，开发环境、内部实现、测试和发布流程放在 [开发指南](docs/development.md) 或其他专题文档。新增功能时，只有影响用户上手或日常操作的变化才需要更新 README。

## Agent skills

### Issue tracker

Track issues and specs in [GitHub Issues](https://github.com/penhin/penhin-code/issues).

### Triage labels

Use the default canonical [triage labels](https://github.com/penhin/penhin-code/labels).

### Domain docs

Use [CONTEXT.md](CONTEXT.md) for shared domain language and `docs/adr/` for architecture decisions.

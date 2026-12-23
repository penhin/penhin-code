# AGENTS.md

- Preserve backward compatibility when it provides meaningful value. When obsolete paths can be retired safely, prefer simplifying the system over adding compatibility layers, fallbacks, or migrations.
- Choose the simplest implementation that fully meets the current requirements. Keep abstractions, configuration, and indirection proportional to present needs.
- Build the system in layers. Start with the smallest production-worthy version that works end to end, then add capabilities incrementally on that foundation.
- When simplicity and long-term design are in tension, prioritize a small but durable foundation: defer optional complexity, while avoiding solutions that are knowingly intended to be replaced. If a temporary compromise is necessary, isolate it, document its limitations, and define a clear path for replacement.
- Keep components modular and maintain clear separation between concerns.
- Prefer established, well-maintained libraries when they reduce overall complexity or improve reliability. Reimplement common functionality only when there is a clear reason.
- Use the dependencies already present in the project before writing new implementations or adding packages. Check a library’s documentation and types before determining that it lacks a needed capability.
- Make architectural decisions with the long term in mind. Favor solutions that can evolve with the product and remain maintainable as requirements grow.

## README

根目录的 `README.md` 只面向 Penhin Code 用户，保持简短。优先说明产品用途、安装、首次使用和最常用的操作。

详细用法和配置放在 [使用指南](docs/usage.md)，开发环境、内部实现、测试和发布流程放在 [开发指南](docs/development.md) 或其他专题文档。新增功能时，只有影响用户上手或日常操作的变化才需要更新 README。

## Agent skills

### Issue tracker

Issues and specs are tracked in this repository's GitHub Issues. See `docs/agents/issue-tracker.md`.

### Triage labels

Uses the default canonical labels. See `docs/agents/triage-labels.md`.

### Domain docs

Uses a single-context layout: root `CONTEXT.md` and `docs/adr/`. See `docs/agents/domain.md`.

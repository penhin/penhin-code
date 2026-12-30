# Penhin Code 开发指南

[使用指南](usage.md) · [术语](../CONTEXT.md) · [架构决策](adr/0001-client-boundaries.md) · [评测指南](../evals/README.md) · [桌面打包](../clients/desktop/packaging/README.md)

## 从源码运行

需要 Git 和 Python 3.11 以上版本。在仓库根目录创建开发环境。以下命令包含可选的英文词典。

```sh
uv sync --extra dev --extra spell
uv run --no-sync penhin --help
```

已有虚拟环境时，可运行 `python -m pip install --config-settings editable_mode=strict -e ".[dev,spell]"`。下文的 `python` 指项目环境的解释器。使用 uv 时可在命令前加 `uv run --no-sync`。

[包配置](../pyproject.toml)将 `src/` 映射为 `penhin_code`。新增、移动或删除 Python 模块后，重新安装可编辑包，或在上述 `uv sync` 命令后加 `--reinstall-package penhin-code`。检查实际导入位置可运行 `python -c "import penhin_code; print(penhin_code.__file__)"`。

## 运行桌面客户端

[桌面端](../clients/desktop/)使用 Rust、Tauri 和系统 WebView。Windows 需要 MSVC 工具链和 WebView2。Ubuntu 的系统开发包见 [Desktop 工作流](../.github/workflows/desktop.yml)的 Linux 构建步骤。

```sh
uv run --no-sync cargo run --locked --manifest-path clients/desktop/Cargo.toml -- .
```

末尾的 `-- .` 让客户端打开当前目录，省略它可在窗口中选择工作区。源码构建需要已安装当前 Penhin Code 的 Python 环境。用 `PENHIN_PYTHON` 指向解释器的绝对路径可明确选择环境。修改界面资源或嵌入脚本后需重新构建原生程序。

### 桌面界面

- 复用[基础样式](../clients/desktop/ui/desktop.css)和已有控件。操作名称说明对象和结果。审批前展示命令、文件差异和授权范围，窄窗中也应能核对完整内容。
- 切换会话时，草稿、附件、待发消息和审批留在原会话。异步返回时重查所属工作区和会话。输入法组字期间保留原按键行为。
- 流式更新保留用户正在阅读的位置和键盘焦点。菜单关闭后焦点回到触发控件。图标按钮提供可访问名称，状态变化同时提供文字或图标。
- 验收覆盖明暗主题、窄窗、缩放、键盘操作和减少动画。涉及系统窗口、输入法、安装或升级的改动，还需在目标系统上验证。

### 桌面协议

新增操作时，同步检查 [Rust 请求](../clients/desktop/src/lib.rs)、[常驻请求](../clients/desktop/src/live.rs)、[Python 适配器](../clients/desktop/host.py)和界面。对照[对话事件](../clients/desktop/tests/chat-protocol.json)、[会话操作](../clients/desktop/tests/session-actions.json)和[常驻协议](../clients/desktop/tests/live.json)补充成功及拒绝用例。宿主没有声明某项能力时，界面应保留草稿，避免把本地命令发给模型。

## 按改动选择验证

先运行相关测试，再按影响面扩大范围。修改凭据或设置时使用临时用户目录和工作区。验证完整流程时使用项目自己的验收标准。

| 修改范围 | 建议从这里开始 |
| --- | --- |
| 会话、历史、报告和恢复 | `python -m pytest -q tests/agent tests/test_core_host.py tests/test_session_actions.py` |
| 文件、命令和权限 | `python -m pytest -q tests/tools tests/test_permissions.py` |
| 终端和输入交互 | `python -m pytest -q tests/cli tests/test_editor.py tests/test_suggestions.py` |
| 任务协作 | `python -m pytest -q tests/coordinator` |
| 包边界和入口依赖 | `python -m pytest -q tests/test_package_boundaries.py` |
| 评测工具 | `python -m pytest -q tests/evals`，固定历史快照另见[评测指南](../evals/README.md) |

桌面适配器、Rust 库和前端单元测试可以分别运行。打包测试所需的系统工具见 [CI](../.github/workflows/test.yml)。

```sh
python -m pytest -q clients/desktop/tests
cargo test --locked --manifest-path clients/desktop/Cargo.toml --no-default-features --lib
node --test clients/desktop/tests/*.test.cjs
```

使用 Playwright 和 Chromium 验证界面时，确保 Node 能加载 `playwright`，并设置 `PENHIN_PYTHON`。例如在 Bash 中运行以下命令。部分用例会启动真实的 Python 宿主，模型和原生窗口由测试替代。

```sh
export PENHIN_PYTHON="$(python -c 'import sys; print(sys.executable)')"
node clients/desktop/tests/design.browser.cjs
node clients/desktop/tests/features.browser.cjs
node clients/desktop/tests/runtime.browser.cjs
```

更多用例见[桌面测试目录](../clients/desktop/tests/)。验证嵌入式宿主时，在上述 `cargo test` 命令末尾加 `-- --include-ignored`。

## 升级 Penhin 内核

在 [pyproject.toml](../pyproject.toml) 核对依赖范围。联调本地内核可在独立环境中运行 `python -m pip install -e "../penhin[providers,keyring]" -e ".[dev,spell]"`。用 `python -c "from importlib.metadata import version; print(version('penhin'))"` 确认实际版本。

分别用最低支持版本和候选版本验证跨入口恢复、工具授权、模型连接及插件生命周期。升级桌面运行时还需同步[两份平台锁文件](../clients/desktop/packaging/README.md#更新依赖)，确认两端使用同一个内核 wheel。

## 验证与发布

```sh
python -m pytest -q
python -m compileall -q src evals
uv build
```

发布前更新 [Python 包版本](../pyproject.toml)和 [CHANGELOG](../CHANGELOG.md)。在分支上手动运行[发布工作流](../.github/workflows/publish.yml)可检查测试和制品。推送与包版本一致的 `vX.Y.Z` 标签会发布到 PyPI 并创建 GitHub Release。

桌面版使用独立的 `desktop-vX.Y.Z` 标签。签名、安装验证和发布步骤见[桌面打包指南](../clients/desktop/packaging/README.md#发布桌面版)。

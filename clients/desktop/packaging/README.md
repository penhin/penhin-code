# 桌面端打包与发布

[Desktop 工作流](../../../.github/workflows/desktop.yml)记录构建环境、工具版本和制品名称。手动运行只生成预览包。正式发布使用独立于 Python 包的 `desktop-vX.Y.Z` 标签。

## 本地构建

从仓库根目录运行。使用 [Rust 和系统 WebView 开发环境](../../../docs/development.md#运行桌面客户端)、Python 和 uv。打包脚本会读取当前工作树构建 Python wheel，发布前确认工作树与目标提交一致。

### Windows x64

以下命令与 CI 的 Linux 交叉构建方式一致。需要对应的 Rust 目标、MinGW-w64、NSIS 和 7-Zip。Windows 本机构建可用 `--release DIR` 指定包含 `penhin-desktop.exe` 和 `WebView2Loader.dll` 的目录。

```sh
cargo build --manifest-path clients/desktop/Cargo.toml --locked --release --target x86_64-pc-windows-gnu
python3 clients/desktop/packaging/build_windows.py
python3 clients/desktop/packaging/check_windows.py
```

安装程序和便携 ZIP 位于 `clients/desktop/target/windows-x64/`。检查脚本解包比对文件。在 Windows 或支持互操作的 WSL 上，对可信构建加 `--run-host` 验证内置解释器。离线构建可用 `--python-zip PATH` 提供与[版本及校验值](build_windows.py)匹配的官方嵌入包。

### Linux x64

需要 GNU tar、binutils 和 dpkg-dev。用 uv 安装 [linux_runtime.py](linux_runtime.py) 中 `PYTHON` 指定的独立 CPython 版本。

```sh
cargo build --manifest-path clients/desktop/Cargo.toml --locked --release
python3 clients/desktop/packaging/build_linux.py
python3 clients/desktop/packaging/check_linux.py
```

DEB 和便携 tar.gz 位于 `clients/desktop/target/linux-x64/`。检查脚本比对内容与权限，并运行包内 Python。两个平台的构建脚本都接受 `--output DIR`，自定义输出时将同一目录作为位置参数传给检查脚本。

## 发布桌面版

1. 在 [Cargo.toml](../Cargo.toml) 递增三段版本号，运行 `cargo check --manifest-path clients/desktop/Cargo.toml`，一并提交锁文件。先用预览包验证新装、启动和会话恢复。
2. 确认仓库变量 `PENHIN_UPDATE_PUBKEY` 保存完整 minisign 公钥文件的 Base64。将 GitHub 环境 `desktop-release` 限定为发布标签，在其中设置 `PENHIN_UPDATE_SECRET_KEY`（完整加密私钥文件的 Base64）和 `PENHIN_UPDATE_PASSWORD`（口令）。私钥和口令在仓库外分别备份。更换更新公钥会影响已安装客户端的验签。
3. 在已核对的提交上创建并推送与 Cargo 版本匹配的 `desktop-vX.Y.Z` 标签。两端打包和验证通过后，工作流签名并发布版本制品，再更新 `desktop-latest` 的附件与 `desktop.json`。
4. 从上一安装版检查更新，验证验签、系统授权、重启和恢复会话。便携版手动升级。若只有稳定频道同步失败，可重跑相同工作流，由[发布脚本](publish_release.py)核对并复用已发布制品。

### 本地签名验证

验证更新链路时使用独立的测试密钥。在 Cargo 构建前设置 `PENHIN_UPDATE_PUBKEY`。完成两个平台的打包和检查后，使用对应私钥运行以下命令。需要 minisign。脚本生成并验证签名和清单，不上传制品。

```sh
uv run --script clients/desktop/packaging/update_manifest.py \
  clients/desktop/target/windows-x64/Penhin-Code-Setup-x64.exe \
  --linux-deb clients/desktop/target/linux-x64/Penhin-Code-Linux-x64.deb \
  --secret-key /path/to/test.key
```

## 更新依赖

修改运行时依赖时分别生成两个平台的 wheel 锁文件，保留 `spell` 扩展。下面的 Python 次版本和目标平台须与[构建脚本](build_host.py)及各平台的运行时一致。

```sh
uv pip compile pyproject.toml --extra spell --python-version 3.14 --python-platform x86_64-pc-windows-msvc \
  --only-binary=:all: --no-header --no-annotate -o clients/desktop/packaging/pylock.toml
uv pip compile pyproject.toml --extra spell --python-version 3.14 --python-platform x86_64-manylinux_2_39 \
  --only-binary=:all: --no-header --no-annotate -o clients/desktop/packaging/pylock.linux.toml
```

两份锁文件必须选用同一个 Penhin 内核 wheel。升级解释器时同步核对嵌入包哈希、模块路径和构建目标。构建依赖单独锁定在 [build-constraints.txt](build-constraints.txt)。重新运行两端的[宿主检查](check_host.py)，验证模型、词典、凭据后端和本机统计。

# 桌面端打包

## Windows x64

以下命令从仓库根目录运行。构建机需要 Python 3.11 以上、uv、uv 可找到的 CPython 3.14、NSIS 3 和 Windows x64 Rust 编译环境。Linux 交叉编译使用 MinGW-w64。已验证的打包工具版本为 uv 0.11.14、NSIS 3.09 和 7-Zip 23.01。

```sh
cargo build --manifest-path clients/desktop/Cargo.toml --locked --release --target x86_64-pc-windows-gnu
python3 clients/desktop/packaging/build_windows.py
python3 clients/desktop/packaging/check_windows.py
```

`--release` 可指定已有的构建目录，其中须包含 x64 的 `penhin-desktop.exe` 和 `WebView2Loader.dll`。默认输出在 `clients/desktop/target/windows-x64/`。改用 `--output DIR` 时，验证命令也要传入该目录作为位置参数。构建只写入本地文件，签名和发布各自独立。

| 文件 | 使用方式 |
| --- | --- |
| `Penhin-Code-Portable-x64.zip` | 解压到单独目录，双击 `penhin-desktop.exe`。升级时解压到新目录。 |
| `Penhin-Code-Setup-x64.exe` | 按当前用户安装到 `%LOCALAPPDATA%\Programs\Penhin Code`，写入开始菜单和卸载信息。支持 `/S` 静默安装。 |

两种包均需要系统已有 Microsoft Edge WebView2 Runtime，自带隔离的 Python 解释器、当前工作树构建的 Python wheel、模型 SDK 和 Windows 凭据后端。用户无需安装 Python。便携版仍使用用户主目录的配置和项目内的会话。只有安装版写入 `installed.flag`，并且客户端编译时须配置更新公钥才可启用自动更新。

## Linux x64

以 Ubuntu 24.04 x86_64 为构建基线。准备[桌面开发环境](../../../docs/development.md#运行桌面客户端)、Python 3.12、uv 0.11.14、binutils、GNU tar 和 dpkg-dev。在仓库根目录运行以下命令。构建过程不需要 root 权限。

```sh
uv python install 3.14.5
cargo build --manifest-path clients/desktop/Cargo.toml --locked --release
python3 clients/desktop/packaging/build_linux.py
python3 clients/desktop/packaging/check_linux.py
```

默认输出在 `clients/desktop/target/linux-x64/`。构建脚本接受 `--release DIR` 和 `--output DIR`，验证脚本接受输出目录作为位置参数。运行时使用 uv 管理的独立 CPython 3.14.5 和 `pylock.linux.toml` 锁定的依赖。包内的 `runtime/bin/python3` 随客户端移动，不要求用户另装 Python。桌面组件使用系统提供的 GTK 3 和 WebKitGTK 4.1。便携版也要求 glibc 2.39 或更新版本。

| 文件 | 使用方式 |
| --- | --- |
| `Penhin-Code-Linux-x64.deb` | 用 apt 安装，桌面程序位于 `/usr/lib/penhin-code/`。从应用菜单或执行 `penhin-desktop` 启动。 |
| `Penhin-Code-Linux-x64.tar.gz` | 在新目录解压后执行 `./penhin-code/penhin-desktop`，手动升级。 |

安装版使用 Tauri 的签名校验和更新缓存。原生 dpkg-deb 构建没有 Tauri 的安装包类型标记，因此客户端在验签后交由系统的 `pkexec` 和 `dpkg` 安装。只有标准安装路径和内置公钥同时满足时才启用。安装需要桌面会话中的 polkit 授权代理，成功后以普通用户身份重启客户端。

## 发布桌面版

[Desktop 工作流](../../../.github/workflows/desktop.yml)区分手动试打包和正式发布。手动运行只生成预览包，不使用发布密钥。正式发布在 GitHub Actions 上并行构建两种系统的安装包和便携包。两个系统分别解包对比并运行自带的 Python，全部通过后才签名、验签和发布。桌面版本独立于 Python 包。

1. 在 `clients/desktop/Cargo.toml` 中设置递增的三段版本号。在该目录运行 `cargo check` 同步 `Cargo.lock`。确认这两个文件、工作流、客户端源码和打包脚本都在准备发布的提交中。
2. 在仓库根目录给该提交打标签并推送。例如下方命令发布桌面版 `0.1.1`。标签须与 Cargo 版本完全匹配，普通 `v*` 标签只用于终端版。

   ```sh
   git tag desktop-v0.1.1
   git push origin desktop-v0.1.1
   ```

3. 在 [Actions](https://github.com/penhin/penhin-code/actions/workflows/desktop.yml) 中确认发布完成。用已安装的上一版检查更新，验证重启后的版本、项目和会话。尚未内置公钥的预览版需要先手动安装一次。

每个正式版保留单独的 `desktop-vX.Y.Z` 发布记录。首次发布会创建 `desktop-latest`，以后依次替换其中的 [Windows 安装包](https://github.com/penhin/penhin-code/releases/download/desktop-latest/Penhin-Code-Setup-x64.exe)、[Windows 便携包](https://github.com/penhin/penhin-code/releases/download/desktop-latest/Penhin-Code-Portable-x64.zip)、[Linux 安装包](https://github.com/penhin/penhin-code/releases/download/desktop-latest/Penhin-Code-Linux-x64.deb)、[Linux 便携包](https://github.com/penhin/penhin-code/releases/download/desktop-latest/Penhin-Code-Linux-x64.tar.gz)、校验和与[更新清单](https://github.com/penhin/penhin-code/releases/download/desktop-latest/desktop.json)。清单始终指向具体版本的安装包。该方式需要允许修改稳定频道的发布附件。若发布记录已创建但稳定频道更新失败，可重跑原工作流，脚本会验证并复用已发布附件。

### 首次配置和密钥备份

仓库变量 `PENHIN_UPDATE_PUBKEY` 保存整个 minisign 公钥文件的 Base64。GitHub [环境](https://docs.github.com/en/rest/deployments/environments) `desktop-release` 的[部署规则](https://docs.github.com/en/rest/deployments/branch-policies)只允许 `desktop-v*` 标签。在此环境的 [Secrets](https://cli.github.com/manual/gh_secret_set) 中配置 `PENHIN_UPDATE_SECRET_KEY`（整个加密私钥文件的 Base64）和 `PENHIN_UPDATE_PASSWORD`（口令原文）。只把公钥嵌入桌面程序。私钥和口令应在仓库外分别安全备份。丢失密钥后，已有客户端将无法验证用新密钥签发的更新。

### 本地签名验证

使用 [Tauri 更新器](https://v2.tauri.app/plugin/updater/) 的静态清单，为最终的 NSIS 和 DEB 安装包分别签名，签名同时绑定桌面版本号。以下示例使用 Linux 或 WSL 和 minisign 0.11。在仓库外准备长期保存的发布密钥对。首次生成可以使用 `minisign -G -p /secure/penhin.pub -s /secure/penhin.key`，私钥加密保管，后续版本沿用同一公钥。

先更新 `clients/desktop/Cargo.toml` 的桌面版本和锁文件。**在运行上述 Cargo 构建前**将整个公钥文件的 Base64 编码传给构建进程。

```sh
export PENHIN_UPDATE_PUBKEY="$(base64 -w0 /secure/penhin.pub)"
```

完成构建、打包和校验后，在同一环境运行以下命令。它检查两个安装包的版本和 Linux 包的架构，生成签名并用公钥验证，最后在 Windows 安装包旁写入包含两个平台的 `desktop.json`。此步骤不会上传文件，也不会创建 Windows Authenticode 签名。

```sh
uv run --script clients/desktop/packaging/update_manifest.py \
  clients/desktop/target/windows-x64/Penhin-Code-Setup-x64.exe \
  --linux-deb clients/desktop/target/linux-x64/Penhin-Code-Linux-x64.deb \
  --secret-key /secure/penhin.key
```

安装版使用 [Tauri 更新器](https://v2.tauri.app/plugin/updater/) 验证下载的安装包和签名中的版本号，将两者保存在应用缓存中。用户点击更新图标后会再次验签，随后由 Windows 的 NSIS 或 Linux 的系统包管理器安装并重启。便携版只检查桌面版本，不会启动安装器。

在 Windows 上测试会话写入时，建议使用本地 NTFS 工作区。通过 `\\wsl.localhost` 打开的 Linux 目录可能不支持 Windows 会话存储所需的独占文件锁，表现为 `WinError 1`。

## 离线验证

`check_linux.py` 解开 DEB 和 tar.gz，比较文件内容和权限，检查菜单、程序入口、动态库和更新公钥。它在临时目录执行包内 Python，使用模拟账号验证模型、余额、用量存储、SDK 和密钥环模块。仅用于可信的本地构建。依赖已缓存时可设置 `UV_OFFLINE=1`。

`check_windows.py` 调用 7-Zip 解开安装器，逐一比较便携包的文件，整个过程不执行安装器。用 `--seven-zip PATH` 指定 7-Zip。在 Windows 或启用互操作的 WSL 上，给自己构建的包加 `--run-host`，可以在临时用户目录运行包内解释器，验证宿主读取空工作区、模型列表及 SDK 导入。

构建依赖已缓存时，设置 `UV_OFFLINE=1`，并传入 `--python-zip PATH` 指向 [Python 3.14.11 的 Windows embeddable package (64-bit)](https://www.python.org/downloads/release/python-31411/)。本地副本和在线下载均须通过固定的 SHA-256 校验。

## 更新依赖

修改项目运行时依赖后，分别生成并审查两个平台的 wheel 锁文件，核对重合依赖的版本和平台差异。

```sh
uv pip compile pyproject.toml --extra spell --python-version 3.14 --python-platform x86_64-pc-windows-msvc \
  --only-binary=:all: --no-header --no-annotate -o clients/desktop/packaging/pylock.toml
uv pip compile pyproject.toml --extra spell --python-version 3.14 --python-platform x86_64-manylinux_2_39 \
  --only-binary=:all: --no-header --no-annotate -o clients/desktop/packaging/pylock.linux.toml
```

更新 Python 时同步检查官方哈希、`._pth` 文件名及模块路径。构建工具版本和哈希单独保存在 `build-constraints.txt`。Windows 版的 OpenAI 与 Anthropic SDK 目前使用 zipimport，升级这两个包后应运行 `--run-host` 并确认它们仍支持从 ZIP 导入。

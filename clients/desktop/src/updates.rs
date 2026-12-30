use crate::{can_update, update_cache, Host};
use serde::Deserialize;
use serde_json::{json, Value};
use std::sync::atomic::{AtomicBool, Ordering};
use std::{fs, path::Path, sync::Arc, time::Duration};
use tauri::{ipc::Channel, AppHandle, Manager};
use tauri_plugin_updater::{Update, Updater, UpdaterExt};

#[derive(Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Action {
    Cached,
    Prepare,
    Install,
}

// Only installation blocks window closure. Download and signature checks
// outside this phase may be interrupted without losing the running version.
#[derive(Default)]
pub struct Installation(AtomicBool);

impl Installation {
    pub fn active(&self) -> bool {
        self.0.load(Ordering::Acquire)
    }

    fn begin(&self) -> Result<Installing<'_>, String> {
        self.0
            .compare_exchange(false, true, Ordering::AcqRel, Ordering::Acquire)
            .map(|_| Installing(&self.0))
            .map_err(|_| "正在安装更新。".to_string())
    }
}

struct Installing<'a>(&'a AtomicBool);

impl Drop for Installing<'_> {
    fn drop(&mut self) {
        self.0.store(false, Ordering::Release);
    }
}

#[cfg(windows)]
const INSTALLER: &str = "Penhin-Code-Setup-x64.exe";
#[cfg(target_os = "linux")]
const INSTALLER: &str = "Penhin-Code-Linux-x64.deb";

fn expected_url(update: &Update) -> bool {
    update.download_url.as_str()
        == format!(
            "https://github.com/penhin/penhin-code/releases/download/desktop-v{}/{INSTALLER}",
            update.version
        )
}

// We build the deb directly with dpkg-deb. Tauri would treat this unmarked
// executable as an AppImage. Leave authentication entirely to the system agent.
#[cfg(target_os = "linux")]
fn install_deb(bytes: &[u8]) -> Result<(), String> {
    use std::io::Write;
    use std::process::Command;

    if !bytes.starts_with(b"!<arch>\ndebian-binary") {
        return Err("invalid-package".into());
    }
    let mut package = tempfile::Builder::new()
        .prefix("penhin-")
        .suffix(".deb")
        .tempfile_in("/tmp")
        .map_err(|e| e.to_string())?;
    package.write_all(bytes).map_err(|e| e.to_string())?;
    let status = Command::new("/usr/bin/pkexec")
        .args(["--disable-internal-agent", "/usr/bin/dpkg", "--install"])
        .arg(package.path())
        .status()
        .map_err(|e| e.to_string())?;
    match status.code() {
        Some(0) => Ok(()),
        Some(126) => Err("cancelled".into()),
        _ => Err("install-failed".into()),
    }
}

// Restoring also checks that the version is still newer than the running client.
fn restore(updater: &Updater, path: &Path) -> Option<(Update, Vec<u8>)> {
    let (metadata, bytes) = update_cache::read(path).ok()?;
    let update = updater.restore_update(metadata).ok()??;
    expected_url(&update).then_some((update, bytes))
}

#[tauri::command]
pub async fn desktop_update(
    app: AppHandle,
    action: Action,
    version: Option<String>,
    events: Channel<Value>,
) -> Result<Option<String>, String> {
    if !can_update() {
        return Err("当前安装未配置签名更新。".into());
    }
    let path = app
        .path()
        .app_cache_dir()
        .map_err(|e| e.to_string())?
        .join("pending.update");
    let updater = app
        .updater_builder()
        .timeout(Duration::from_secs(30))
        .build()
        .map_err(|e| e.to_string())?;
    match action {
        Action::Cached => {
            if let Some((update, bytes)) = restore(&updater, &path) {
                if update.verify(&bytes).is_ok() {
                    return Ok(Some(update.version));
                }
            }
            let _ = fs::remove_file(path);
            Ok(None)
        }
        Action::Prepare => {
            let Some(mut update) = updater.check().await.map_err(|e| e.to_string())? else {
                return Ok(None);
            };
            if !expected_url(&update) {
                return Err("更新地址不匹配。".into());
            }
            if let Some((cached, bytes)) = restore(&updater, &path) {
                if cached.version == update.version && update.verify(&bytes).is_ok() {
                    return Ok(Some(update.version));
                }
            }
            update.timeout = Some(Duration::from_secs(600));
            let mut received = 0_u64;
            let mut last = None;
            let bytes = update
                .download(
                    |chunk, total| {
                        received += chunk as u64;
                        let percent = total
                            .filter(|&n| n > 0)
                            .map(|n| (received * 100 / n).min(100));
                        if last != Some(percent) {
                            let _ = events.send(json!({"percent":percent}));
                            last = Some(percent);
                        }
                    },
                    || {
                        let _ = events.send(json!({"verifying":true}));
                    },
                )
                .await
                .map_err(|e| e.to_string())?;
            // download() verifies the installer signature and its signed version first.
            update_cache::store(&path, &update.raw_json, &bytes).map_err(|e| e.to_string())?;
            Ok(Some(update.version))
        }
        Action::Install => {
            let installation = app.state::<Installation>();
            let _guard = installation.begin()?;
            let (update, bytes) = restore(&updater, &path).ok_or("invalid-cache")?;
            if version.as_ref() != Some(&update.version) {
                return Err("invalid-cache".into());
            }
            if app.state::<Arc<Host>>().busy() {
                return Err("请先等待任务结束。".into());
            }
            #[cfg(windows)]
            {
                // install() verifies the exact bytes again before starting NSIS and exiting.
                update.install(bytes).map_err(|e| e.to_string())?;
                Ok(Some(update.version))
            }
            #[cfg(target_os = "linux")]
            {
                update.verify(&bytes).map_err(|e| e.to_string())?;
                tauri::async_runtime::spawn_blocking(move || install_deb(&bytes))
                    .await
                    .map_err(|e| e.to_string())??;
                let _ = fs::remove_file(path);
                app.restart()
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn installation_blocks_close_until_an_error_or_cancellation_returns() {
        let installation = Installation::default();
        let attempt = || -> Result<(), String> {
            let _guard = installation.begin()?;
            assert!(installation.active());
            assert!(installation.begin().is_err());
            assert!(installation.active());
            Err("cancelled".into())
        };
        assert_eq!(attempt().unwrap_err(), "cancelled");
        assert!(!installation.active());
        drop(installation.begin().unwrap());
        assert!(!installation.active());
    }
}

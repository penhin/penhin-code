#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

#[cfg(any(windows, target_os = "linux", test))]
mod update_cache;
#[cfg(any(windows, target_os = "linux"))]
mod updates;

use penhin_desktop::{workspace, Host, Preferences, Request, Review, SteeringControl};
use serde_json::{json, Value};
use std::{
    env,
    path::PathBuf,
    sync::{Arc, Mutex},
};
use tauri::{ipc::Channel, DragDropEvent, Emitter, Manager, State, WindowEvent};
use tauri_plugin_notification::NotificationExt;

#[derive(Default)]
struct Dropped(Mutex<Vec<PathBuf>>);

fn can_update() -> bool {
    cfg!(target_arch = "x86_64")
        && option_env!("PENHIN_UPDATE_PUBKEY").is_some_and(|key| !key.trim().is_empty())
        && env::current_exe().is_ok_and(|exe| {
            (cfg!(windows) && exe.with_file_name("installed.flag").is_file())
                || (cfg!(target_os = "linux")
                    && exe == std::path::Path::new("/usr/lib/penhin-code/penhin-desktop"))
        })
}

#[tauri::command]
fn startup() -> Value {
    let initial = env::args_os().nth(1).map(PathBuf::from);
    let user = env::var("USER")
        .or_else(|_| env::var("USERNAME"))
        .unwrap_or_else(|_| "本机".into());
    json!({"workspace":initial,"user":user,"version":env!("CARGO_PKG_VERSION"), "updater":can_update(),"gtkPaste":cfg!(target_os="linux"),"runtime":true})
}

// WebKitGTK may omit image-only clipboard entries when pasting into a textarea.
#[cfg(target_os = "linux")]
#[tauri::command]
fn clipboard_image() -> Result<Option<String>, String> {
    use base64::{engine::general_purpose::STANDARD, Engine};
    use gtk::gdk::{Atom, SELECTION_CLIPBOARD};
    let clipboard = gtk::Clipboard::get(&SELECTION_CLIPBOARD);
    for mime in ["image/png", "image/jpeg", "image/webp"] {
        let target = Atom::intern(mime);
        if !clipboard.wait_is_target_available(&target) {
            continue;
        }
        if let Some(data) = clipboard.wait_for_contents(&target) {
            if data.length() > 5 * 1024 * 1024 {
                return Err("单张图片不能超过 5 MiB。".into());
            }
            if data.length() > 0 {
                return Ok(Some(format!(
                    "data:{mime};base64,{}",
                    STANDARD.encode(data.data())
                )));
            }
        }
    }
    Ok(None)
}

#[tauri::command]
async fn select_workspace() -> Option<PathBuf> {
    rfd::AsyncFileDialog::new()
        .set_title("打开工作区")
        .pick_folder()
        .await
        .and_then(|dir| dunce::canonicalize(dir.path()).ok())
}

#[tauri::command]
fn zoom(window: tauri::WebviewWindow, percent: u8) -> Result<(), String> {
    if !(80..=130).contains(&percent) {
        return Err("无效缩放比例".into());
    }
    window
        .set_zoom(f64::from(percent) / 100.0)
        .map_err(|e| e.to_string())
}

#[tauri::command]
fn open_project_page(page: &str) -> Result<(), String> {
    let url = match page {
        "repo" => "https://github.com/penhin/penhin-code",
        "issues" => "https://github.com/penhin/penhin-code/issues",
        "releases" => "https://github.com/penhin/penhin-code/releases",
        "usage-openai-codex" => "https://chatgpt.com/codex/settings/usage",
        "usage-openai" => "https://platform.openai.com/settings/organization/billing/overview",
        "usage-claude" => "https://claude.ai/settings/usage",
        "usage-anthropic" => "https://platform.claude.com/spending/billing",
        "usage-deepseek" => "https://platform.deepseek.com/usage",
        "usage-gemini" => "https://aistudio.google.com/billing",
        _ => return Err("未知页面".into()),
    };
    #[cfg(target_os = "macos")]
    let mut command = std::process::Command::new("open");
    #[cfg(windows)]
    let mut command = {
        let mut cmd = std::process::Command::new("rundll32.exe");
        cmd.arg("url.dll,FileProtocolHandler");
        cmd
    };
    #[cfg(not(any(target_os = "macos", windows)))]
    let mut command = std::process::Command::new("xdg-open");
    let mut child = command.arg(url).spawn().map_err(|e| e.to_string())?;
    std::thread::spawn(move || {
        let _ = child.wait();
    });
    Ok(())
}

#[tauri::command]
fn licenses() -> String {
    format!("Penhin Code\n{}\nLobe Icons · @lobehub/icons-static-svg 1.107.0\nhttps://github.com/lobehub/lobe-icons\n{}\n{}",
        include_str!("../../../LICENSE"),include_str!("../ui/providers/LICENSE.txt"),include_str!("../ui/vendor/LICENSE.txt"))
}

#[tauri::command]
async fn usage_history(path: Option<PathBuf>) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || Host::usage_history(path.as_deref()))
        .await
        .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn account_usage(path: Option<PathBuf>, provider: Option<String>) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || Host::usage(path.as_deref(), provider))
        .await
        .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn preferences(
    state: State<'_, Arc<Host>>,
    id: u32,
    request: Preferences,
    events: Channel<Value>,
) -> Result<Value, String> {
    let host = Arc::clone(state.inner());
    tauri::async_runtime::spawn_blocking(move || {
        host.preferences(id, request, |event| {
            events.send(event).map_err(|e| e.to_string())
        })
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn auth_code(state: State<'_, Arc<Host>>, id: u32, text: String) -> Result<(), String> {
    let host = Arc::clone(state.inner());
    tauri::async_runtime::spawn_blocking(move || host.auth_code(id, text))
        .await
        .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn select_files(path: PathBuf) -> Result<Value, String> {
    let root = workspace::root(&path)?;
    let files = rfd::AsyncFileDialog::new()
        .set_title("引用文件或添加图片")
        .set_directory(&root)
        .pick_files()
        .await
        .unwrap_or_default()
        .into_iter()
        .map(|f| f.path().to_owned())
        .collect();
    workspace::attachments(&root, files)
}

#[tauri::command]
async fn consume_drop(path: PathBuf, state: State<'_, Dropped>) -> Result<Value, String> {
    let paths = std::mem::take(&mut *state.0.lock().unwrap());
    workspace::attachments(&path, paths)
}

#[tauri::command]
async fn suggest_files(path: PathBuf, query: String) -> Result<Vec<String>, String> {
    tauri::async_runtime::spawn_blocking(move || workspace::suggestions(&path, &query))
        .await
        .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn open_file(path: PathBuf, name: String) -> Result<(), String> {
    workspace::open_file(&path, &name)
}

#[tauri::command]
async fn review(path: PathBuf, request: Review) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || Host::review(&path, request))
        .await
        .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn git_state(path: PathBuf, details: bool) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || workspace::git_state(&path, details))
        .await
        .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn switch_branch(
    state: State<'_, Arc<Host>>,
    id: u32,
    path: PathBuf,
    name: String,
) -> Result<Value, String> {
    let host = Arc::clone(state.inner());
    tauri::async_runtime::spawn_blocking(move || host.switch_branch(id, &path, &name))
        .await
        .map_err(|e| e.to_string())?
}

#[tauri::command]
fn notify_task(app: tauri::AppHandle, message: String) -> Result<(), String> {
    app.notification()
        .builder()
        .title("Penhin Code")
        .body(message.chars().take(100).collect::<String>())
        .show()
        .map_err(|e| e.to_string())
}

#[tauri::command]
fn minimize_window(window: tauri::Window) -> Result<(), String> {
    window.minimize().map_err(|e| e.to_string())
}

#[tauri::command]
fn close_idle(window: tauri::Window, state: State<'_, Arc<Host>>) -> Result<(), String> {
    #[cfg(any(windows, target_os = "linux"))]
    if window.state::<updates::Installation>().active() {
        return Err("正在安装更新。".into());
    }
    if !state.begin_close(true) {
        return Err("请等待任务停止。".into());
    }
    window.destroy().map_err(|e| {
        state.abort_close();
        e.to_string()
    })
}

#[tauri::command]
async fn exchange(
    state: State<'_, Arc<Host>>,
    id: u32,
    path: PathBuf,
    request: Request,
    events: Channel<Value>,
) -> Result<Value, String> {
    let host = Arc::clone(state.inner());
    tauri::async_runtime::spawn_blocking(move || {
        host.execute(id, &path, request, |event| {
            events.send(event).map_err(|e| e.to_string())
        })
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn steer(
    state: State<'_, Arc<Host>>,
    id: u32,
    session: String,
    update: SteeringControl,
) -> Result<(), String> {
    let host = Arc::clone(state.inner());
    tauri::async_runtime::spawn_blocking(move || host.steer(id, &session, &update))
        .await
        .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn cancel(state: State<'_, Arc<Host>>, id: u32) -> Result<bool, String> {
    let host = Arc::clone(state.inner());
    tauri::async_runtime::spawn_blocking(move || host.cancel(Some(id)))
        .await
        .map_err(|e| e.to_string())
}

fn main() {
    let builder = tauri::Builder::default()
        .plugin(tauri_plugin_notification::init())
        .manage(Dropped::default());
    #[cfg(any(windows, target_os = "linux"))]
    let builder = builder.manage(updates::Installation::default()).plugin(
        tauri_plugin_updater::Builder::new()
            .pubkey(option_env!("PENHIN_UPDATE_PUBKEY").unwrap_or_default())
            .build(),
    );
    builder
        .manage(Arc::new(Host::default()))
        // Expose the in-app loading view, without flashing a blank WebView first.
        .on_page_load(|webview, page| {
            if matches!(page.event(), tauri::webview::PageLoadEvent::Finished) {
                if let Err(error) = webview.window().show() {
                    eprintln!("无法显示窗口：{error}");
                }
            }
        })
        .invoke_handler(tauri::generate_handler![
            startup,
            #[cfg(target_os = "linux")]
            clipboard_image,
            consume_drop,
            suggest_files,
            open_file,
            git_state,
            review,
            switch_branch,
            notify_task,
            minimize_window,
            close_idle,
            #[cfg(any(windows, target_os = "linux"))]
            updates::desktop_update,
            zoom,
            open_project_page,
            licenses,
            account_usage,
            usage_history,
            preferences,
            auth_code,
            select_workspace,
            select_files,
            exchange,
            steer,
            cancel
        ])
        .on_window_event(|window, event| {
            let host = window.state::<Arc<Host>>();
            match event {
                #[cfg(any(windows, target_os = "linux"))]
                WindowEvent::CloseRequested { api, .. }
                    if window.state::<updates::Installation>().active() =>
                {
                    api.prevent_close();
                }
                WindowEvent::CloseRequested { api, .. } if !host.begin_close(false) => {
                    api.prevent_close();
                    let _ = window.emit("penhin-close", ());
                }
                WindowEvent::Destroyed => {
                    host.shutdown();
                }
                WindowEvent::DragDrop(DragDropEvent::Drop { paths, .. }) => {
                    *window.state::<Dropped>().0.lock().unwrap() = paths.clone();
                    let _ = window.emit("penhin-drop", ());
                }
                WindowEvent::DragDrop(DragDropEvent::Enter { .. }) => {
                    let _ = window.emit("penhin-hover", true);
                }
                WindowEvent::DragDrop(DragDropEvent::Leave) => {
                    let _ = window.emit("penhin-hover", false);
                }
                _ => (),
            }
        })
        .build(tauri::generate_context!())
        .expect("无法启动 Penhin Code")
        .run(|app, event| match event {
            #[cfg(any(windows, target_os = "linux"))]
            tauri::RunEvent::ExitRequested {
                code: None, api, ..
            } if app.state::<updates::Installation>().active() => {
                api.prevent_exit();
            }
            tauri::RunEvent::ExitRequested {
                code: None, api, ..
            } if app.get_webview_window("main").is_some()
                && !app.state::<Arc<Host>>().begin_close(false) =>
            {
                api.prevent_exit();
                let _ = app.emit("penhin-close", ());
            }
            // Tauri may exit without a user-initiated WindowEvent, e.g. restart.
            tauri::RunEvent::Exit => app.state::<Arc<Host>>().shutdown(),
            _ => (),
        });
}

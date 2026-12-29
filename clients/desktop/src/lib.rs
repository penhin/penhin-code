//! Independent workspaces may run concurrently. Each owns its child and control pipe.
pub mod workspace;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::HashMap;
use std::env;
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{ChildStdin, Command, Stdio};
use std::sync::{Arc, Mutex};

#[derive(Debug, Deserialize, Serialize, PartialEq)]
#[serde(rename_all = "lowercase")]
pub enum Operation {
    List,
    Read,
    Rename,
    Archive,
    Restore,
    Delete,
    Run,
    Reply,
    Continue,
}

#[derive(Debug, Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Decision {
    Approve,
    Deny,
}

#[derive(Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct SteeringInput {
    id: String,
    text: String,
    urgent: bool,
}

#[derive(Deserialize, Serialize)]
#[serde(tag = "op", rename_all = "lowercase", deny_unknown_fields)]
pub enum SteeringControl {
    Steer(SteeringInput),
    Recall { id: String },
}

// A preview request cannot supply a revision, a diff command or a file digest.
#[derive(Deserialize, Serialize)]
#[serde(tag = "op", rename_all = "lowercase", deny_unknown_fields)]
pub enum Review {
    List,
    Staged {
        file: String,
    },
    Unstaged {
        file: String,
    },
    Task {
        session: String,
        report: String,
        file: String,
    },
}

// Configuration is separate from a chat request. In particular, a key is never
// part of a workspace command, process argument or debug representation.
#[derive(Deserialize, Serialize)]
#[serde(tag = "op", rename_all = "lowercase", deny_unknown_fields)]
pub enum Preferences {
    Settings,
    Release,
    Configure(Change),
}

#[derive(Deserialize, Serialize)]
#[serde(tag = "setting", rename_all = "snake_case", deny_unknown_fields)]
pub enum Change {
    Permission {
        permission: String,
    },
    Model {
        provider: String,
        model: String,
        #[serde(skip_serializing_if = "Option::is_none")]
        thinking: Option<String>,
    },
    BaseUrl {
        provider: String,
        base_url: String,
    },
    Login {
        provider: String,
        api_key: String,
        #[serde(skip_serializing_if = "Option::is_none")]
        backend: Option<String>,
    },
    Oauth {
        provider: String,
        #[serde(skip_serializing_if = "Option::is_none")]
        backend: Option<String>,
    },
    Logout {
        provider: String,
    },
}

#[derive(Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Request {
    pub op: Operation,
    #[serde(skip_serializing_if = "Option::is_none")]
    session: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    text: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    request: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    decision: Option<Decision>,
    #[serde(skip_serializing_if = "Option::is_none")]
    provider: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    model: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    thinking: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    images: Option<Vec<String>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    steering: Option<Vec<SteeringInput>>,
}

fn executable(name: impl AsRef<std::ffi::OsStr>) -> Command {
    let mut command = Command::new(name);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x08000000); // CREATE_NO_WINDOW
    }
    command.stdin(Stdio::piped()).stdout(Stdio::piped());
    command
}

fn packaged_python(exe: &Path) -> Option<PathBuf> {
    let relative = if cfg!(windows) {
        "runtime/python.exe"
    } else if cfg!(target_os = "linux") {
        "runtime/bin/python3"
    } else {
        return None;
    };
    let path = exe.parent()?.join(relative);
    path.is_file().then_some(path)
}

fn python() -> Result<Command, String> {
    let default = if cfg!(windows) {
        "python.exe"
    } else {
        "python3"
    };
    let selected = env::var_os("PENHIN_PYTHON")
        .map(PathBuf::from)
        .or_else(|| packaged_python(&env::current_exe().ok()?))
        .or_else(|| {
            env::var_os("VIRTUAL_ENV").map(|venv| {
                PathBuf::from(venv).join(if cfg!(windows) {
                    "Scripts/python.exe"
                } else {
                    "bin/python"
                })
            })
        });
    if let Some(path) = selected {
        if !path.is_absolute() {
            return Err("请用绝对路径指定 Python 解释器。".into());
        }
        // Don't resolve virtualenv symlinks: the interpreter needs its original path.
        return Ok(executable(path));
    }
    Ok(executable(default))
}

// Keep the adapter out of the Windows command line (32,767 UTF-16 code units).
// Read exactly its byte count before the first JSON request. Never execute request data.
const ADAPTER: &str = include_str!("../host.py");
const BOOTSTRAP: &str = r#"import sys
with open(0, "rb", closefd=False, buffering=0) as pipe:
    remaining = int(sys.argv[1])
    source = bytearray()
    while remaining:
        part = pipe.read(remaining)
        if not part: sys.exit(1)
        source.extend(part)
        remaining -= len(part)
exec(compile(source, "host.py", "exec"))"#;

#[derive(Default)]
struct Job {
    workspace: Option<PathBuf>,
    input: Option<Arc<Mutex<ChildStdin>>>,
    session: Option<String>,
}

#[derive(Default)]
pub struct Host {
    active: Mutex<HashMap<u32, Job>>,
}

struct Reservation<'a>(&'a Host, u32);
impl Drop for Reservation<'_> {
    fn drop(&mut self) {
        self.0.active.lock().unwrap().remove(&self.1);
    }
}

impl Host {
    pub fn review(path: &Path, request: Review) -> Result<Value, String> {
        let root = workspace::root(path)?;
        // A read must neither reserve a running chat's workspace nor share its cancellation pipe.
        Self::default().exchange(
            0,
            Some(&root),
            include_str!("../review.py"),
            &request,
            |_| Ok(()),
        )
    }

    pub fn usage_history(path: Option<&Path>) -> Result<Value, String> {
        let root = path.map(workspace::root).transpose()?;
        let query = serde_json::json!({"op":"usage_history","workspace":root.is_some()});
        Self::default().exchange(0, root.as_deref(), ADAPTER, &query, |_| Ok(()))
    }

    // A read-only quota lookup must never hold a chat, login or shutdown reservation.
    pub fn usage(path: Option<&Path>, provider: Option<String>) -> Result<Value, String> {
        let root = path.map(workspace::root).transpose()?;
        let query = serde_json::json!({
            "op": "usage", "provider": provider, "workspace": root.is_some()
        });
        Self::default().exchange(0, root.as_deref(), ADAPTER, &query, |_| Ok(()))
    }

    fn reserve(&self, id: u32, path: Option<&Path>) -> Result<Reservation<'_>, String> {
        let mut active = self.active.lock().unwrap();
        if active.contains_key(&id) || active.values().any(|job| job.workspace.as_deref() == path) {
            return Err("请等待这个工作区的当前操作结束。".into());
        }
        active.insert(
            id,
            Job {
                workspace: path.map(PathBuf::from),
                ..Job::default()
            },
        );
        Ok(Reservation(self, id))
    }

    pub fn busy(&self) -> bool {
        !self.active.lock().unwrap().is_empty()
    }

    pub fn cancel(&self, id: Option<u32>) -> bool {
        let pipes: Vec<_> = self
            .active
            .lock()
            .unwrap()
            .iter()
            .filter(|(number, _)| id.is_none() || id == Some(**number))
            .filter_map(|(_, job)| job.input.clone())
            .collect();
        let mut sent = false;
        for pipe in pipes {
            sent |= pipe
                .lock()
                .unwrap()
                .write_all(b"{\"op\":\"cancel\"}\n")
                .is_ok();
        }
        sent
    }

    pub fn steer(&self, id: u32, session: &str, update: &SteeringControl) -> Result<(), String> {
        let valid = match update {
            SteeringControl::Steer(item) => {
                valid_input_id(&item.id) && !item.text.trim().is_empty()
            }
            SteeringControl::Recall { id } => valid_input_id(id),
        };
        if !valid {
            return Err("无效的任务补充。".into());
        }
        // Do not hold the job registry across a potentially blocking pipe write.
        let pipe = self
            .active
            .lock()
            .unwrap()
            .get(&id)
            .filter(|job| job.workspace.is_some() && job.session.as_deref() == Some(session))
            .and_then(|job| job.input.clone())
            .ok_or("此任务已结束或无法接收补充。")?;
        let message = serde_json::to_string(update).map_err(|e| e.to_string())?;
        let mut input = pipe.lock().unwrap();
        writeln!(input, "{message}").map_err(|_| "无法发送任务补充。".into())
    }

    pub fn auth_code(&self, id: u32, text: String) -> Result<(), String> {
        if text.trim().is_empty() || text.len() > 8192 {
            return Err("请输入有效的授权码或回调地址。".into());
        }
        let pipe = self
            .active
            .lock()
            .unwrap()
            .get(&id)
            .filter(|job| job.workspace.is_none())
            .and_then(|job| job.input.clone())
            .ok_or("登录已结束。")?;
        let mut input = pipe.lock().unwrap();
        writeln!(
            input,
            "{}",
            serde_json::json!({"op":"auth_code", "text":text})
        )
        .map_err(|_| "登录已结束。".into())
    }

    pub fn preferences(
        &self,
        id: u32,
        request: Preferences,
        emit: impl FnMut(Value) -> Result<(), String>,
    ) -> Result<Value, String> {
        self.exchange(id, None, ADAPTER, &request, emit)
    }

    pub fn switch_branch(&self, id: u32, root: &Path, name: &str) -> Result<Value, String> {
        let path = workspace::root(root)?;
        let _job = self.reserve(id, Some(&path))?;
        workspace::switch(&path, name)
    }

    pub fn execute(
        &self,
        id: u32,
        path: &Path,
        request: Request,
        emit: impl FnMut(Value) -> Result<(), String>,
    ) -> Result<Value, String> {
        let workspace = workspace::root(path)?;
        let mut result = self.exchange(id, Some(&workspace), ADAPTER, &request, emit)?;
        if request.op == Operation::List {
            result["name"] = workspace
                .file_name()
                .unwrap_or(workspace.as_os_str())
                .to_string_lossy()
                .into_owned()
                .into();
            result["path"] = workspace
                .to_str()
                .ok_or("工作区路径不是有效的 Unicode")?
                .into();
        }
        Ok(result)
    }

    fn exchange(
        &self,
        id: u32,
        workspace: Option<&Path>,
        script: &str,
        request: &impl Serialize,
        mut emit: impl FnMut(Value) -> Result<(), String>,
    ) -> Result<Value, String> {
        let _job = self.reserve(id, workspace)?;
        let cwd = workspace
            .map(PathBuf::from)
            .or_else(env::home_dir)
            .ok_or("无法定位用户目录。")?;
        let mut line = serde_json::to_vec(request).map_err(|e| e.to_string())?;
        line.push(b'\n');
        let mut child = python()?
            .current_dir(cwd)
            .args([
                "-I",
                "-B",
                "-X",
                "utf8",
                "-u",
                "-c",
                BOOTSTRAP,
                &script.len().to_string(),
            ])
            .spawn()
            .map_err(|e| format!("无法启动 Python 宿主，请检查 PENHIN_PYTHON。{e}"))?;
        let mut pipe = child.stdin.take().unwrap();
        if pipe
            .write_all(script.as_bytes())
            .and_then(|()| pipe.write_all(&line))
            .is_err()
        {
            drop(pipe);
            let _ = child.wait();
            return Err("无法向宿主发送请求。".into());
        }
        self.active.lock().unwrap().get_mut(&id).unwrap().input = Some(Arc::new(Mutex::new(pipe)));
        let mut output = BufReader::new(child.stdout.take().unwrap());
        let response = read_response(&mut output, &mut |frame| {
            if frame["type"] == "session" && frame["can_steer"] == true {
                self.active.lock().unwrap().get_mut(&id).unwrap().session =
                    frame["session"].as_str().map(str::to_owned);
            }
            emit(frame)
        });
        // EOF asks the host to cancel if the webview closed or the stream broke.
        self.active
            .lock()
            .unwrap()
            .get_mut(&id)
            .unwrap()
            .input
            .take();
        // Close stdin before checking EOF. A result is provisional until the
        // child has finished writing and exited successfully.
        let response = response.and_then(|result| match output.fill_buf() {
            Ok([]) => Ok(result),
            Ok(_) => Err("宿主在返回结果后仍有输出，请核对会话状态。".into()),
            Err(error) => Err(error.to_string()),
        });
        drop(output);
        let status = child.wait().map_err(|e| e.to_string())?;
        let result = response?;
        if !status.success() {
            return Err(format!(
                "宿主异常退出（{status}），请重新打开会话核对执行状态。"
            ));
        }
        Ok(result)
    }
}

fn valid_input_id(id: &str) -> bool {
    id.len() == 32
        && id
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn read_response(
    reader: impl BufRead,
    emit: &mut impl FnMut(Value) -> Result<(), String>,
) -> Result<Value, String> {
    let mut session = None;
    let mut can_steer = false;
    for line in reader.lines() {
        let event: Value = serde_json::from_str(&line.map_err(|e| e.to_string())?)
            .map_err(|_| "无法解析宿主响应，请检查宿主版本。")?;
        match event["type"].as_str() {
            Some("result") => {
                if let Some(id) = session {
                    if event["session"] != id
                        || !event["status"].is_string()
                        || !event["turns"].is_array()
                    {
                        return Err("宿主返回的会话不匹配或不完整。".into());
                    }
                }
                return Ok(event);
            }
            Some("error") => {
                return Err(event["message"].as_str().unwrap_or("宿主执行失败").into())
            }
            Some("session") => {
                let id = event["session"].as_str().filter(|id| !id.trim().is_empty());
                if session.is_some() || id.is_none() {
                    return Err("宿主返回了重复或无效的会话编号。".into());
                }
                session = id.map(str::to_owned);
                can_steer = event["can_steer"] == true;
                emit(event)?;
            }
            Some("recalled") if can_steer && event["id"].as_str().is_some_and(valid_input_id) => {
                emit(event)?
            }
            Some("steering")
                if can_steer
                    && event["ids"].as_array().is_some_and(|ids| {
                        !ids.is_empty()
                            && ids.iter().all(|id| id.as_str().is_some_and(valid_input_id))
                    }) =>
            {
                emit(event)?
            }
            Some("delta" | "step" | "auth_url" | "subscription") => emit(event)?,
            _ => return Err("未知的宿主事件。".into()),
        }
    }
    Err("未收到宿主结果。请确认当前 Python 环境已安装 penhin-code，重试前请核对会话状态。".into())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[cfg(any(windows, target_os = "linux"))]
    #[test]
    fn bundled_python_is_relative_to_the_binary_after_relocation() {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path().join("Penhin 预览");
        let exe = root.join("penhin-desktop");
        assert_eq!(packaged_python(&exe), None);
        let python = root.join(if cfg!(windows) {
            "runtime/python.exe"
        } else {
            "runtime/bin/python3"
        });
        std::fs::create_dir_all(python.parent().unwrap()).unwrap();
        std::fs::write(&python, []).unwrap();
        assert_eq!(packaged_python(&exe), Some(python));
    }

    #[test]
    fn workspaces_reserve_independently_and_release_on_drop() {
        let host = Host::default();
        let a = Path::new("a");
        let b = Path::new("b");
        let first = host.reserve(1, Some(a)).unwrap();
        assert!(host.reserve(2, Some(a)).is_err());
        assert!(host.reserve(1, Some(b)).is_err());
        let _second = host.reserve(2, Some(b)).unwrap();
        assert!(host.reserve(3, None).is_ok());
        drop(first);
        assert!(host.reserve(4, Some(a)).is_ok());
        assert!(host.busy());
    }

    #[test]
    fn preferences_have_separate_typed_operations() {
        for value in [
            json!({"op":"settings"}),
            json!({"op":"configure","setting":"model","provider":"p","model":"m"}),
            json!({"op":"configure","setting":"base_url","provider":"p","base_url":""}),
            json!({"op":"configure","setting":"login","provider":"p","api_key":"example"}),
            json!({"op":"configure","setting":"oauth","provider":"p"}),
            json!({"op":"configure","setting":"permission","permission":"default"}),
        ] {
            let preference: Preferences = serde_json::from_value(value.clone()).unwrap();
            assert_eq!(serde_json::to_value(preference).unwrap(), value);
            assert!(serde_json::from_value::<Request>(value).is_err());
        }
        assert!(serde_json::from_value::<Preferences>(
            json!({"op":"configure","setting":"permission","permission":"default","api_key":"bad"})
        )
        .is_err());
    }

    #[test]
    fn forwards_effort_and_usage_without_replacing_the_chat_result() {
        let command = json!({
            "op":"run", "text":"test", "provider":"openai-codex",
            "model":"gpt-6.3-astra", "thinking":"high"
        });
        let request: Request = serde_json::from_value(command.clone()).unwrap();
        assert_eq!(serde_json::to_value(request).unwrap(), command);
        let stream = br#"{"type":"subscription","usage":{"credits":"0"}}
{"type":"result","status":"idle"}"#;
        let mut events = vec![];
        let result = read_response(&stream[..], &mut |e| {
            events.push(e);
            Ok(())
        })
        .unwrap();
        assert_eq!(events[0]["usage"]["credits"], "0");
        assert_eq!(result["status"], "idle");
    }

    #[test]
    fn review_requests_cannot_run_commands_or_supply_history() {
        for value in [
            json!({"op":"task","session":"s","report":"r","file":"x"}),
            json!({"op":"list"}),
            json!({"op":"staged","file":"x"}),
            json!({"op":"unstaged","file":"x"}),
        ] {
            let review: Review = serde_json::from_value(value.clone()).unwrap();
            assert_eq!(serde_json::to_value(review).unwrap(), value);
        }
        for value in [
            json!({"op":"run","text":"test"}),
            json!({"op":"task","file":"x"}),
            json!({"op":"staged","file":"x","revision":"HEAD~1"}),
        ] {
            assert!(serde_json::from_value::<Review>(value).is_err());
        }
    }

    #[test]
    fn only_known_operations_and_decisions_are_forwarded() {
        for request in [
            json!({"op": "run", "text": "hello", "command": "external"}),
            json!({"op": "reply", "decision": "always"}),
            json!({"op": "shell"}),
        ] {
            assert!(serde_json::from_value::<Request>(request).is_err());
        }
    }

    #[test]
    fn invalid_or_incomplete_output_is_never_a_success() {
        for output in [
            "invalid",
            r#"{"type":"other"}"#,
            r#"{"type":"delta","text":"ok"}"#,
        ] {
            assert!(read_response(output.as_bytes(), &mut |_| Ok(())).is_err());
        }
        let error = br#"{"type":"error","message":"operation failed"}"#;
        assert_eq!(
            read_response(&error[..], &mut |_| Ok(())).unwrap_err(),
            "operation failed"
        );
    }

    #[test]
    fn only_one_final_frame_followed_by_a_clean_exit_completes_an_exchange() {
        let cases: Value =
            serde_json::from_str(include_str!("../tests/chat-protocol.json")).unwrap();
        let host = Host::default();
        let script = r#"
import json, sys
case = json.loads(sys.stdin.readline())
for frame in case["frames"]:
    print(json.dumps(frame))
    if frame["type"] == "delta" and "control" in case:
        assert json.loads(sys.stdin.readline()) == case["control"]
sys.exit(case.get("exit", 0))
"#;
        let exchange = |case: &Value| {
            host.exchange(1, None, script, case, |event| {
                if event["type"] == "delta" {
                    if case["channelClosed"] == true {
                        return Err("channel closed".into());
                    }
                    if case.get("control").is_some() {
                        assert!(host.cancel(Some(1)));
                    }
                }
                Ok(())
            })
        };
        for case in [&cases["complete"], &cases["cancelled"]] {
            let request: Request = serde_json::from_value(case["request"].clone()).unwrap();
            assert_eq!(serde_json::to_value(request).unwrap(), case["request"]);
            assert_eq!(exchange(case).unwrap(), case["frames"][2]);
        }
        for case in cases["invalidStreams"].as_array().unwrap() {
            assert!(exchange(case).is_err(), "{}", case["name"]);
            assert!(!host.busy());
        }
    }

    #[test]
    fn two_children_can_stream_and_stop_independently() {
        let host = Host::default();
        let first = env::current_dir().unwrap();
        let second = first.parent().unwrap();
        let script = r#"
import json, sys
name = json.loads(sys.stdin.readline())["name"]
print(json.dumps({"type":"delta", "text":name}))
if name == "first":
    assert json.loads(sys.stdin.readline())["op"] == "cancel"
print(json.dumps({"type":"result", "name":name}))
"#;
        let result = host
            .exchange(
                10,
                Some(&first),
                script,
                &json!({"name":"first"}),
                |event| {
                    assert_eq!(event["text"], "first");
                    let second = host.exchange(
                        20,
                        Some(second),
                        script,
                        &json!({"name":"second"}),
                        |event| {
                            assert_eq!(event["text"], "second");
                            assert!(host.cancel(Some(10)));
                            Ok(())
                        },
                    )?;
                    assert_eq!(second["name"], "second");
                    Ok(())
                },
            )
            .unwrap();
        assert_eq!(result["name"], "first");
        assert!(!host.busy());
    }

    #[test]
    fn steering_requires_a_ready_chat_and_its_exact_job_and_session() {
        let cases: Value =
            serde_json::from_str(include_str!("../tests/chat-protocol.json")).unwrap();
        let case = &cases["steering"];
        let mut control = case["control"].clone();
        let update: SteeringControl = serde_json::from_value(control.clone()).unwrap();
        control["decision"] = json!("approve");
        assert!(serde_json::from_value::<SteeringControl>(control).is_err());
        let recall: SteeringControl = serde_json::from_value(json!({
            "op":"recall", "id":case["control"]["id"]
        }))
        .unwrap();
        let host = Host::default();
        let workspace = env::current_dir().unwrap();
        let script = r#"
import json, sys
case = json.loads(sys.stdin.readline())
for frame in case["frames"]:
    print(json.dumps(frame))
    if frame.get("text") == "reading":
        assert json.loads(sys.stdin.readline()) == case["control"]
        assert json.loads(sys.stdin.readline()) == {"op":"recall","id":case["control"]["id"]}
"#;
        let mut progress = Vec::new();
        let result = host
            .exchange(2, Some(&workspace), script, case, |frame| {
                if frame["text"] == "reading" {
                    assert!(host.steer(1, "solo", &update).is_err());
                    assert!(host.steer(2, "other", &update).is_err());
                    host.steer(2, "solo", &update)?;
                    host.steer(2, "solo", &recall)?;
                }
                progress.push(frame);
                Ok(())
            })
            .unwrap();
        assert!(host.steer(2, "solo", &update).is_err());
        progress.push(result);
        assert_eq!(json!(progress), case["frames"]);
    }

    #[test]
    fn cancel_targets_only_the_current_child_and_keeps_its_final_result() {
        let host = Host::default();
        let request: Request =
            serde_json::from_value(json!({"op":"run","text":"测试\n🐧"})).unwrap();
        let script = r#"
import json, sys
request = json.loads(sys.stdin.readline())
print(json.dumps({"type": "delta", "text": request["text"]}))
cancel = json.loads(sys.stdin.readline())
print(json.dumps({"type": "result", "cancelled": cancel == {"op": "cancel"}}))
"#;
        let result = host
            .exchange(7, None, script, &request, |event| {
                assert_eq!(event["text"], "测试\n🐧");
                assert!(!host.cancel(Some(6)));
                assert!(host
                    .exchange(8, None, script, &request, |_| Ok(()))
                    .is_err());
                assert!(host.cancel(Some(7)));
                Ok(())
            })
            .unwrap();
        assert_eq!(result["cancelled"], true);
        assert!(!host.cancel(None));
    }
}

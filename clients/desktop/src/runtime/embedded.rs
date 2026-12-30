//! Optional cross-layer tests. Run with the project's installed Python selected
//! by PENHIN_PYTHON and cargo test --no-default-features --lib embedded -- --ignored.
use super::{workspace_dir, Host, Request, Runtime};
use serde_json::{json, Value};
use std::{fs, path::Path, thread, time::Duration};

// Keep the real adapter, application, workspace store and worker pool. Replace
// only model access, deny networking and isolate the child's user directories.
const OFFLINE: &str = r#"
import os, sys, time
from pathlib import Path
home = Path.cwd() / ".runtime-home"
home.mkdir(exist_ok=True)
for key in list(os.environ):
    if key.upper() not in {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT"}:
        del os.environ[key]
for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP"):
    os.environ[key] = str(home)
os.environ.update(LLM_PROVIDER="openai", MODEL_ID="offline")
def deny_network(event, args):
    if event in ("socket.connect", "socket.getaddrinfo"):
        raise RuntimeError("This test must stay offline")
sys.addaudithook(deny_network)

from uuid import uuid4
from penhin import ModelClient
from penhin.cancellation import current_cancellation
from penhin.models import LLMResponse, LLMUsage
from penhin_code import models

def tool(name, arguments):
    return LLMResponse([dict(type="tool_use", id=uuid4().hex, name=name, input=arguments)],
                       "tool_use", LLMUsage())

class Offline:
    retry_errors = ()
    def stream_message(self, request, callback):
        last = request.messages[-1]["content"]
        if last == "coordinate":
            return tool("delegate", dict(task="ask", title="Reader", read_only=True))
        if last == "ask":
            # Keep the worker alive until Rust has checked the close guards.
            (home / "started").touch()
            deadline = time.monotonic() + 10
            while not (home / "release").exists():
                if current_cancellation().wait(0.02):
                    (home / "cancelled").touch()
                    break
                if time.monotonic() > deadline:
                    raise TimeoutError("Worker was not released")
            return tool("ask_user", dict(questions=[dict(question="Which file?", options=["notes.md", "code.py"])]))
        if last == "pause":
            callback("started")
            current_cancellation().wait(5)
        callback("Done")
        return LLMResponse([dict(type="text", text="Done")], "end_turn", LLMUsage())

models.auth_service = lambda: None
ModelClient.connect = staticmethod(lambda provider, model, **kw:
    ModelClient(Offline(), model, provider_id=provider))
"#;

fn start(host: &Host, root: &Path) -> u32 {
    let script = format!("{OFFLINE}\n{}", crate::ADAPTER);
    let runtime = Runtime::start(root, &script).unwrap();
    let pid = runtime.child.id();
    assert!(host
        .state
        .lock()
        .unwrap()
        .runtimes
        .insert(root.to_owned(), runtime)
        .is_none());
    pid
}

fn chat(mode: &str, action: Value) -> Value {
    json!({"op":"chat","mode":mode,"action":action})
}

fn run(text: &str) -> Value {
    json!({"op":"run","text":text,"provider":"openai","model":"offline"})
}

#[test]
#[ignore = "requires Python with Penhin Code and penhin_code.application"]
fn retained_coordinator_roundtrip() {
    let (_folder, root) = workspace_dir();
    let host = Host::default();
    let pid = start(&host, &root);
    let live = |id, command: Value| {
        assert_eq!(host.state.lock().unwrap().runtimes[&root].child.id(), pid);
        let request: Request =
            serde_json::from_value(json!({"op":"live", "command":command})).unwrap();
        host.execute(id, &root, request, |frame| {
            if frame["type"] == "delta" && frame["text"] == "started" {
                assert!(host.cancel(Some(id)));
            }
            Ok(())
        })
    };
    let team = live(1, json!({"op":"team"})).unwrap();
    assert!(team.get("owner").is_none());
    let owner = live(2, json!({"op":"open"})).unwrap()["session"].clone();
    assert!(owner.is_string());
    let solo = live(3, chat("solo", run("hello"))).unwrap();
    assert_ne!(solo["session"], owner);
    assert!(live(
        4,
        chat(
            "coordinator",
            json!({"op":"read","session":solo["session"]})
        )
    )
    .is_err());
    let mut again = run("again");
    again["session"] = solo["session"].clone();
    assert_eq!(
        live(5, chat("solo", again)).unwrap()["turns"]
            .as_array()
            .unwrap()
            .len(),
        2
    );

    let mut task = run("coordinate");
    task["session"] = owner.clone();
    let dispatched = live(6, chat("coordinator", task)).unwrap();
    assert_eq!(dispatched["active_workers"], 1);
    assert!(host.busy());
    assert!(!host.begin_close(false));
    assert!(host
        .execute(7, &root, Request::CloseRuntime {}, |_| Ok(()))
        .is_err());
    fs::write(root.join(".runtime-home/release"), []).unwrap();
    let poll = |first| {
        for id in first..first + 100 {
            let snapshot = live(id, json!({"op":"team"})).unwrap();
            assert_eq!(snapshot["owner"], owner);
            if snapshot["active_workers"] == 0 {
                return snapshot;
            }
            thread::sleep(Duration::from_millis(50));
        }
        panic!("Worker did not reach a checkpoint");
    };
    let waiting = poll(10);
    let worker = &waiting["workers"][0];
    assert_eq!(worker["status"], "waiting");
    let details = live(
        110,
        json!({"op":"member","session":owner,"member":worker["id"]}),
    )
    .unwrap();
    let request = &details["member_view"]["request"];
    assert_eq!(request["kind"], "question");
    let answer = |id: &Value| {
        json!({"op":"reply_member","session":owner,"member":worker["id"],
        "provider":"openai","model":"offline","request":id,"text":"1"})
    };
    assert!(live(111, answer(&json!("stale"))).is_err());
    live(112, answer(&request["id"])).unwrap();
    let done = poll(120);
    assert_eq!(done["workers"][0]["status"], "complete");
    assert_eq!(done["can_report"], true);
    let report = live(
        220,
        json!({"op":"report","session":owner,"provider":"openai","model":"offline"}),
    )
    .unwrap();
    assert_eq!(report["can_report"], false);
    assert_eq!(
        live(221, chat("solo", run("pause"))).unwrap()["cancelled"],
        true
    );

    host.execute(222, &root, Request::CloseRuntime {}, |_| Ok(()))
        .unwrap();
    start(&host, &root);
    let open: Request =
        serde_json::from_value(json!({"op":"live","command":{"op":"open"}})).unwrap();
    let reopened = host.execute(223, &root, open, |_| Ok(())).unwrap();
    assert_eq!(reopened["session"], owner);
    assert!(host.begin_close(false));
    host.shutdown();
}

#[test]
#[ignore = "requires Python with Penhin Code and penhin_code.application"]
fn confirmed_exit_interrupts_a_running_worker() {
    let (_folder, root) = workspace_dir();
    let host = Host::default();
    let pid = start(&host, &root);
    let live = |id, command: Value| {
        assert_eq!(host.state.lock().unwrap().runtimes[&root].child.id(), pid);
        let request: Request =
            serde_json::from_value(json!({"op":"live", "command":command})).unwrap();
        host.execute(id, &root, request, |_| Ok(())).unwrap()
    };
    let mut task = run("coordinate");
    task["session"] = live(1, json!({"op":"open"}))["session"].clone();
    let dispatched = live(2, chat("coordinator", task));
    assert_eq!(dispatched["active_workers"], 1);
    let started = root.join(".runtime-home/started");
    for _ in 0..100 {
        if started.is_file() {
            break;
        }
        thread::sleep(Duration::from_millis(50));
    }
    assert!(started.is_file());
    assert!(host.begin_close(true));
    host.shutdown();
    assert!(root.join(".runtime-home/cancelled").is_file());
}

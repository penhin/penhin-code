use super::*;
use crate::{workspace, Request, SteeringControl};
use std::{fs, path::PathBuf};
use tempfile::TempDir;

// A real Python child exercises pipe lifetime and EOF independently of any
// installed Code package, workspace configuration, provider or network access.
const SCRIPT: &str = r#"
import json, os, pathlib, sys
assert sys.argv[2:] == ["--workspace-runtime"]
def record(name, text):
    with pathlib.Path(name).open("a", encoding="utf8") as stream:
        print(text, file=stream)
def emit(kind, **fields):
    print(json.dumps(dict(job=job, event=dict(type=kind, **fields))))

for n, line in enumerate(sys.stdin, start=1):
    request = json.loads(line)
    assert set(request) == {"job", "command"}
    job = request["job"]
    command = request["command"]
    op = command["op"]
    record("jobs", job)
    if op == "eof":
        sys.exit(1)
    if op == "wrong_job":
        job += 1
    if op == "unframed":
        print('{"type":"result","active_workers":0}')
        continue
    if op == "partial":
        sys.stdout.write(json.dumps(dict(job=job, event=dict(type="result", active_workers=0))))
        sys.exit(0)
    if op == "invalid_session":
        emit("session", session="other", can_steer=True)
        continue
    if op == "chat":
        emit("result", session="other", status="idle", turns=[], active_workers=0)
        continue
    if op == "plugin":
        emit("recording", session="solo", active=True, seconds=5)
        if not command.get("record"):
            continue
        assert json.loads(sys.stdin.readline()) == {"job":job, "control":{"op":"finish_audio"}}
        emit("recording", session="solo", active=False, seconds=0)
        emit("result", session="solo", active_workers=0)
        continue
    if op == "mismatch":
        emit("session", session="solo", can_steer=True)
        emit("result", session="other", status="idle", turns=[], active_workers=0)
        continue
    if op == "rejected":
        emit("error", message="not allowed")
        continue
    if op == "controls":
        emit("session", session="solo", can_steer=True)
        emit("workers", workers=[])
        for control in command["controls"]:
            assert json.loads(sys.stdin.readline()) == {"job":job, "control":control}
        emit("result", session="solo", status="pending", turns=[], active_workers=0)
        continue
    if op == "wait_for_eof":
        emit("workers", workers=[])
        assert sys.stdin.readline() == ""
        break
    emit("result", pid=os.getpid(), count=n, active_workers=command.get("workers",0))
record("closed", os.getpid())
"#;

fn workspace_dir() -> (TempDir, PathBuf) {
    let folder = tempfile::tempdir().unwrap();
    let root = workspace::root(folder.path()).unwrap();
    (folder, root)
}

fn send(host: &Host, id: u32, root: &Path, command: Value) -> Result<Value, String> {
    host.live(id, root, SCRIPT, &command, |_| Ok(()))
}

fn recorded(root: &Path, name: &str) -> String {
    fs::read_to_string(root.join(name))
        .unwrap()
        .replace("\r\n", "\n")
}

#[test]
fn live_envelopes_cannot_bypass_typed_commands_or_controls() {
    for request in [
        json!({"op":"live","command":{"op":"team"}}),
        json!({"op":"close_runtime"}),
        json!({"op":"hints","before":"/","after":"","commands":["help"]}),
        json!({"op":"resolve_issue","repository":"org/repo","token":"#42"}),
    ] {
        let typed = serde_json::from_value::<Request>(request.clone()).unwrap();
        assert_eq!(serde_json::to_value(typed).unwrap(), request);
    }
    for request in [
        json!({"op":"live","command":{"op":"team"},"job":9}),
        json!({"op":"live","control":{"op":"cancel"}}),
        json!({"op":"live","command":{"op":"cancel"}}),
        json!({"op":"close_runtime","force":true}),
        json!({"op":"hints","before":"/","after":"","commands":[0]}),
        json!({"op":"hints","before":"/","after":"","commands":[],"session":"other"}),
        json!({"op":"resolve_issue","repository":"org/repo","token":"#42","draft":"extra"}),
    ] {
        assert!(serde_json::from_value::<Request>(request).is_err());
    }
    assert!(
        serde_json::from_value::<SteeringControl>(json!({"op":"withdraw","session":"other"}))
            .is_err()
    );
}

#[test]
fn lightweight_results_are_still_bound_to_the_requested_session() {
    let reply = b"{\"job\":7,\"event\":{\"type\":\"result\",\"session\":\"solo\"}}\n";
    let read = |op, session| {
        let command = json!({"op":op,"session":session});
        crate::read_response(&reply[..], Some((7, &command)), &mut |_| Ok(()))
    };
    for op in ["local", "editor", "capability", "plugin", "hints"] {
        assert!(read(op, "solo").is_ok());
        assert!(read(op, "other").is_err());
    }
    assert!(read("report", "solo").is_err());
}

#[test]
fn workspace_lifetime_survives_errors_and_releases_on_request_or_exit() {
    let (_a, a) = workspace_dir();
    let (_b, b) = workspace_dir();
    let host = Host::default();
    let open = json!({"op":"open"});
    let first = send(&host, 1, &a, open.clone()).unwrap();
    assert!(!host.busy());
    let other = send(&host, 2, &b, open.clone()).unwrap();
    assert_ne!(first["pid"], other["pid"]);
    assert_eq!(
        send(&host, 3, &a, json!({"op":"rejected"})).unwrap_err(),
        "not allowed"
    );
    let again = send(&host, 4, &a, open.clone()).unwrap();
    assert_eq!(first["pid"], again["pid"]);
    assert_eq!(again["count"], 3);
    let query = host.reserve_job(5, Some(&a), Slot::Query).unwrap();
    assert!(host.close_runtime(6, &a).is_err());
    drop(query);
    for id in [7, 8] {
        let result = host
            .execute(id, &a, Request::CloseRuntime {}, |_| Ok(()))
            .unwrap();
        assert_eq!(result, json!({"type":"result", "closed":true}));
    }
    assert_eq!(recorded(&a, "closed").trim(), first["pid"].to_string());
    assert!(!b.join("closed").exists());
    assert_eq!(send(&host, 9, &a, open).unwrap()["count"], 1);
    assert!(host.begin_close(false));
    assert!(send(&host, 10, &a, json!({"op":"team"})).is_err());
    host.shutdown();
    host.shutdown();
    assert_eq!(recorded(&a, "closed").lines().count(), 2);
    assert_eq!(recorded(&b, "closed").trim(), other["pid"].to_string());
}

#[test]
fn title_job_neither_competes_with_interactive_work_nor_delays_shutdown() {
    let (_folder, root) = workspace_dir();
    let host = Host::default();
    let slot = host.reserve_job(1, Some(&root), Slot::Title).unwrap();
    assert!(host.reserve_job(2, Some(&root), Slot::Title).is_err());
    assert!(host.reserve(1, Some(&root)).is_err());
    let script = r#"
import sys, time
sys.stdin.readline()
print('{"type":"subscription","usage":{}}', flush=True)
time.sleep(10)
print('{"type":"result"}')
"#;
    let mut ready = false;
    let result = host.transact(
        1,
        Some(&root),
        script,
        &json!({"op":"generate_title"}),
        |_| {
            ready = true;
            assert!(!host.busy());
            let query = host.reserve_job(2, Some(&root), Slot::Query).unwrap();
            assert!(send(&host, 3, &root, json!({"op":"team"})).is_ok());
            assert!(!host.begin_close(true));
            drop(query);
            host.close_runtime(4, &root)?;
            assert!(host.begin_close(false));
            host.shutdown();
            Ok(())
        },
    );
    assert!(ready && result.is_err());
    drop(slot);
    assert!(host.reserve_job(5, Some(&root), Slot::Title).is_err());
}

#[test]
fn worker_lifetime_blocks_implicit_exit_until_confirmation_or_poll() {
    let (_folder, root) = workspace_dir();
    let host = Host::default();
    let running = json!({"op":"team","workers":1});
    send(&host, 1, &root, running.clone()).unwrap();
    assert!(send(&host, 2, &root, json!({"op":"rejected"})).is_err());
    assert!(host.busy());
    assert!(!host.begin_close(false));
    assert!(host
        .switch_branch(3, &root, "feature")
        .unwrap_err()
        .contains("任务"));
    assert!(host.close_runtime(3, &root).is_err());
    let result = send(&host, 4, &root, json!({"op":"team"})).unwrap();
    assert_eq!(result["count"], 3);
    assert!(!host.busy());
    send(&host, 5, &root, running).unwrap();
    assert!(host.begin_close(true));
    host.shutdown();
    assert!(root.join("closed").is_file());
}

#[test]
fn controls_require_the_current_live_job_session_and_lease() {
    let (_folder, root) = workspace_dir();
    let host = Host::default();
    let id = "1459abd2cb214c42a9d138a747d35daa";
    let controls = [
        json!({"op":"steer","id":id,"text":"更新","urgent":true}),
        json!({"op":"recall","id":id}),
        json!({"op":"withdraw"}),
    ];
    let mut expected = controls.to_vec();
    expected.push(json!({"op":"cancel"}));
    let command = json!({"op":"controls","session":"solo","controls":expected});
    let mut old = None;
    host.live(42, &root, SCRIPT, &command, |event| {
        if event["type"] == "workers" {
            assert!(host.busy());
            assert!(!host.begin_close(true));
            assert!(host.close_runtime(43, &root).is_err());
            assert!(send(&host, 44, &root, json!({"op":"team"})).is_err());
            assert!(!host.cancel(Some(41)));
            for control in &controls {
                let typed: SteeringControl = serde_json::from_value(control.clone()).unwrap();
                assert!(host.steer(41, "solo", &typed).is_err());
                assert!(host.steer(42, "other", &typed).is_err());
                host.steer(42, "solo", &typed)?;
            }
            old = host.state.lock().unwrap().active[&42].input.clone();
            assert!(host.cancel(Some(42)));
        }
        Ok(())
    })
    .unwrap();
    assert!(old.unwrap().send(&json!({"op":"cancel"})).is_err());
    assert!(!host.cancel(Some(42)));
    assert!(host
        .steer(42, "solo", &SteeringControl::Withdraw {})
        .is_err());
    assert_eq!(
        send(&host, 42, &root, json!({"op":"team"})).unwrap()["count"],
        2
    );
    host.shutdown();
}

#[test]
fn audio_controls_require_a_permitted_plugin_and_an_active_recording() {
    let (_folder, root) = workspace_dir();
    let host = Host::default();
    let finish = SteeringControl::FinishAudio {};
    let mut command = json!({"op":"plugin","session":"solo"});
    assert!(send(&host, 1, &root, command.clone()).is_err());
    command["record"] = true.into();
    let mut seen = Vec::new();
    host.live(2, &root, SCRIPT, &command, |event| {
        let active = event["active"].as_bool().unwrap();
        seen.push(active);
        assert!(host.steer(2, "other", &finish).is_err());
        assert!(host.steer(3, "solo", &finish).is_err());
        assert!(host
            .steer(2, "solo", &SteeringControl::Withdraw {})
            .is_err());
        assert_eq!(host.steer(2, "solo", &finish).is_ok(), active);
        Ok(())
    })
    .unwrap();
    assert_eq!(seen, [true, false]);
    assert!(host.steer(2, "solo", &finish).is_err());
}

#[test]
fn corrupt_or_disconnected_streams_are_not_replayed() {
    let (_folder, root) = workspace_dir();
    let host = Host::default();
    let mut sent = String::new();
    for (i, command) in [
        json!({"op":"wrong_job"}),
        json!({"op":"unframed"}),
        json!({"op":"partial"}),
        json!({"op":"invalid_session","session":"solo"}),
        json!({"op":"chat","action":{"op":"read","session":"solo"}}),
        json!({"op":"mismatch"}),
        json!({"op":"eof"}),
    ]
    .iter()
    .enumerate()
    {
        let id = i as u32 + 1;
        let mut announced = false;
        let result = host.live(id, &root, SCRIPT, command, |_| {
            announced = true;
            Ok(())
        });
        assert!(result.is_err(), "{command}");
        assert_eq!(announced, command["op"] == "mismatch");
        sent.push_str(&format!("{id}\n"));
        assert_eq!(recorded(&root, "jobs"), sent);
        assert!(!host.busy());
    }
    let result = send(&host, 100, &root, json!({"op":"team"})).unwrap();
    assert_eq!(result["count"], 1);
    drop(host);
    assert_eq!(recorded(&root, "jobs"), format!("{sent}100\n"));
}

#[test]
fn forced_window_shutdown_sends_eof_even_during_a_live_request() {
    let (_folder, root) = workspace_dir();
    let host = Host::default();
    let result = host.live(1, &root, SCRIPT, &json!({"op":"wait_for_eof"}), |_| {
        host.shutdown();
        Ok(())
    });
    assert!(result.is_err());
    assert!(root.join("closed").is_file());
    assert!(!host.busy());
}

#[path = "embedded.rs"]
mod embedded;

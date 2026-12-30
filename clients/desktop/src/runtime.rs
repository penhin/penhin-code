//! One Python workspace runtime between live requests. The registry only owns
//! idle children. A request borrows the child for the full response and returns
//! it only after a valid terminal frame. Transport errors are never retried.
use super::{start_adapter, Host, Slot};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    io::{BufReader, Write},
    path::Path,
    process::{Child, ChildStdout},
};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Envelope {
    job: u32,
    event: Value,
}

pub(super) fn decode(line: &str, id: u32) -> Result<Value, String> {
    let frame: Envelope = serde_json::from_str(line).map_err(|_| "无法解析工作区宿主响应。")?;
    if frame.job != id || !line.ends_with('\n') {
        return Err("工作区宿主响应不完整或任务编号不匹配，请核对会话。".into());
    }
    Ok(frame.event)
}

pub(super) struct Runtime {
    child: Child,
    output: Option<BufReader<ChildStdout>>,
    workers: u64,
}

impl Runtime {
    fn start(workspace: &Path, script: &str) -> Result<Self, String> {
        let mut child = start_adapter(workspace, script, true)?;
        let output = Some(BufReader::new(child.stdout.take().unwrap()));
        Ok(Self {
            child,
            output,
            workers: 0,
        })
    }

    pub(super) fn busy(&self) -> bool {
        self.workers > 0
    }

    fn stop(&mut self) -> Result<(), String> {
        // EOF allows the scheduler to stop workers and release its leases.
        drop(self.child.stdin.take());
        drop(self.output.take());
        let status = self.child.wait().map_err(|e| e.to_string())?;
        if !status.success() {
            return Err(format!(
                "工作区宿主异常退出（{status}），请重新打开会话核对状态。"
            ));
        }
        Ok(())
    }
}

impl Drop for Runtime {
    fn drop(&mut self) {
        if self.output.is_some() {
            let _ = self.stop();
        }
    }
}

impl Host {
    pub(super) fn live(
        &self,
        id: u32,
        workspace: &Path,
        script: &str,
        command: &impl Serialize,
        mut emit: impl FnMut(Value) -> Result<(), String>,
    ) -> Result<Value, String> {
        let _job = self.reserve(id, Some(workspace))?;
        let request = json!({"job": id, "command": command});
        let mut line = serde_json::to_vec(&request).map_err(|e| e.to_string())?;
        line.push(b'\n');
        let idle = self.state.lock().unwrap().runtimes.remove(workspace);
        let mut runtime = match idle {
            Some(runtime) => runtime,
            None => Runtime::start(workspace, script)?,
        };
        runtime
            .child
            .stdin
            .as_mut()
            .unwrap()
            .write_all(&line)
            .map_err(|_| "工作区宿主连接中断，请核对会话。")?;
        let output = runtime.output.as_mut().unwrap();
        let event = self.receive(
            id,
            &mut runtime.child,
            output,
            Some(&request["command"]),
            &mut emit,
        )?;
        if !output.buffer().is_empty() {
            return Err("工作区宿主在返回结果后仍有输出，请核对会话。".into());
        }
        let result = if event["type"] == "error" {
            Err(event["message"].as_str().unwrap_or("宿主执行失败").into())
        } else {
            runtime.workers = event["active_workers"]
                .as_u64()
                .ok_or("无效的后台任务数量。")?;
            Ok(event)
        };
        let mut state = self.state.lock().unwrap();
        if !state.closing {
            state.runtimes.insert(workspace.to_owned(), runtime);
        }
        result
    }

    pub(super) fn close_runtime(&self, id: u32, workspace: &Path) -> Result<Value, String> {
        let _job = self.reserve(id, Some(workspace))?;
        let idle = {
            let mut state = self.state.lock().unwrap();
            let querying = state
                .active
                .values()
                .any(|job| job.slot == Slot::Query && job.workspace.as_deref() == Some(workspace));
            if querying || state.runtimes.get(workspace).is_some_and(Runtime::busy) {
                return Err("请先等待工作区任务结束。".into());
            }
            state.active.get_mut(&id).unwrap().exclusive = true;
            state.runtimes.remove(workspace)
        };
        if let Some(mut runtime) = idle {
            runtime.stop()?;
        }
        Ok(json!({"type":"result", "closed":true}))
    }

    // An explicit stop-and-exit may stop idle schedulers with active workers.
    // Interactive requests must have finished in either case.
    pub fn begin_close(&self, stop_workers: bool) -> bool {
        let mut state = self.state.lock().unwrap();
        if state.has_interactive_jobs()
            || (!stop_workers && state.runtimes.values().any(Runtime::busy))
        {
            return false;
        }
        state.closing = true;
        true
    }

    pub fn abort_close(&self) {
        self.state.lock().unwrap().closing = false;
    }

    pub fn shutdown(&self) {
        let (mut runtimes, inputs, mut titles) = {
            let mut state = self.state.lock().unwrap();
            state.closing = true;
            let inputs: Vec<_> = state
                .active
                .values_mut()
                .filter_map(|job| job.input.take())
                .collect();
            let titles: Vec<_> = state
                .active
                .values_mut()
                .filter_map(|job| job.title_child.take())
                .collect();
            (std::mem::take(&mut state.runtimes), inputs, titles)
        };
        // Signal all workspaces before waiting for any one to exit. Never wait
        // on a pipe or child while holding the registry lock.
        for runtime in runtimes.values_mut() {
            drop(runtime.child.stdin.take());
        }
        for input in inputs {
            drop(input.pipe.lock().unwrap().take());
        }
        for title in &mut titles {
            let _ = title.kill();
        }
        for title in &mut titles {
            let _ = title.wait();
        }
        drop(runtimes);
    }
}

#[cfg(test)]
mod tests;

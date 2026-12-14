use std::{
    path::Path,
    process::Stdio,
    sync::Mutex,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use tokio::{
    io::{AsyncBufRead, AsyncBufReadExt, AsyncWrite, AsyncWriteExt, BufReader},
    process::Command,
    sync::watch,
    time::timeout,
};

const START_ERROR: &str = "无法启动 Python，请先在 app 目录运行 uv sync --locked。";
const IO_ERROR: &str = "与 Python 服务的通信中断，请刷新历史记录。";
const FORMAT_ERROR: &str = "Python 服务返回的数据格式有误。";

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Signal {
    Running,
    Cancel,
    Close,
}

#[derive(Default)]
pub struct Queries(Mutex<Option<watch::Sender<Signal>>>);

impl Queries {
    fn begin(&self) -> Result<watch::Receiver<Signal>, String> {
        let mut active = self.0.lock().map_err(|_| IO_ERROR)?;
        if active.as_ref().is_some_and(|sender| !sender.is_closed()) {
            return Err("已有查询正在运行，请先取消或等待查询结束。".into());
        }
        let (sender, receiver) = watch::channel(Signal::Running);
        *active = Some(sender);
        Ok(receiver)
    }

    pub fn signal(&self, signal: Signal) -> Result<(), String> {
        if let Some(sender) = self.0.lock().map_err(|_| IO_ERROR)?.as_ref() {
            let _ = sender.send(signal);
        }
        Ok(())
    }
}

#[derive(Serialize, Deserialize)]
pub struct Progress {
    task_id: String,
    kind: String,
}

#[derive(Deserialize)]
#[serde(tag = "type", rename_all = "lowercase")]
enum Message {
    Progress(Progress),
    Result { data: Value },
    Error { message: String },
}

fn python() -> Command {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../app/.venv");
    let path = if cfg!(windows) {
        "Scripts/python.exe"
    } else {
        "bin/python"
    };
    let mut command = Command::new(root.join(path));
    #[cfg(windows)]
    command.creation_flags(windows_sys::Win32::System::Threading::CREATE_NO_WINDOW);
    command
        .args(["-I", "-X", "utf8"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .kill_on_drop(true);
    command
}

async fn receive(
    output: impl AsyncBufRead + Unpin,
    progress: impl Fn(Progress) -> Result<(), &'static str>,
) -> Result<Value, String> {
    let mut lines = output.lines();
    loop {
        let line = lines
            .next_line()
            .await
            .map_err(|_| IO_ERROR)?
            .ok_or(IO_ERROR)?;
        match serde_json::from_str(&line).map_err(|_| FORMAT_ERROR)? {
            Message::Progress(event) => progress(event)?,
            Message::Result { data } => return Ok(data),
            Message::Error { message } => return Err(message),
        }
    }
}

async fn control(mut stdin: impl AsyncWrite + Unpin, signals: &mut watch::Receiver<Signal>) {
    // Keep stdin open after cancel so Python can finish recording that state.
    // EOF without a cancellation tells Python the desktop disconnected.
    while signals.changed().await.is_ok() {
        if *signals.borrow() == Signal::Close
            || stdin.write_all(b"{\"action\":\"cancel\"}\n").await.is_err()
            || stdin.flush().await.is_err()
        {
            break;
        }
    }
}

pub async fn request(
    request: Value,
    query: Option<(&Queries, Instant)>,
    progress: impl Fn(Progress) -> Result<(), &'static str>,
) -> Result<Value, String> {
    exchange(
        python().args(["-m", "traceable_agent.desktop"]),
        request,
        query,
        progress,
    )
    .await
}

async fn exchange(
    command: &mut Command,
    mut request: Value,
    query: Option<(&Queries, Instant)>,
    progress: impl Fn(Progress) -> Result<(), &'static str>,
) -> Result<Value, String> {
    // The receiver reserves the query slot, including startup and shutdown.
    let mut signals = query.map(|(queries, _)| queries.begin()).transpose()?;
    let mut child = command.spawn().map_err(|_| START_ERROR)?;
    #[cfg(windows)]
    let _job = crate::windows::supervise(&child)?;
    let mut stdin = child.stdin.take().ok_or(IO_ERROR)?;
    let stdout = child.stdout.take().ok_or(IO_ERROR)?;
    if let Some((_, start)) = query {
        let elapsed = start.elapsed();
        request["elapsed_ms"] = json!(elapsed.as_millis());
        if let Ok(now) = SystemTime::now().duration_since(UNIX_EPOCH) {
            request["submitted_ms"] = json!(now.saturating_sub(elapsed).as_millis());
        }
    }

    // Python records the 60 s terminal state itself. Allow a short additional
    // window for flushing SQLite and closing MCP, then reap any stuck process.
    let limit = if query.is_some() { 65 } else { 15 };
    timeout(Duration::from_secs(limit), async {
        stdin
            .write_all(format!("{request}\n").as_bytes())
            .await
            .map_err(|_| IO_ERROR)?;
        stdin.flush().await.map_err(|_| IO_ERROR)?;
        let reply = receive(BufReader::new(stdout), progress);
        tokio::pin!(reply);
        let result = if let Some(signals) = &mut signals {
            tokio::select! {
                result = &mut reply => result,
                () = control(stdin, signals) => reply.await,
            }
        } else {
            drop(stdin);
            reply.await
        };
        let status = child.wait().await.map_err(|_| IO_ERROR)?;
        if !status.success() && result.is_ok() {
            return Err(IO_ERROR.into());
        }
        result
    })
    .await
    .map_err(|_| "Python 服务未及时退出，请刷新历史记录。".to_string())?
}

pub async fn chat(prompt: String) -> Result<Value, String> {
    let mut child = python()
        .args(["-m", "traceable_agent.llm_chat"])
        .spawn()
        .map_err(|_| START_ERROR)?;
    #[cfg(windows)]
    let _job = crate::windows::supervise(&child)?;
    let request = json!({"prompt": prompt}).to_string();
    timeout(Duration::from_secs(60), async {
        let mut stdin = child.stdin.take().ok_or(IO_ERROR)?;
        stdin
            .write_all(request.as_bytes())
            .await
            .map_err(|_| IO_ERROR)?;
        drop(stdin);
        let output = child.wait_with_output().await.map_err(|_| IO_ERROR)?;
        if !output.status.success() {
            return Err("模型请求失败，请检查模型配置和网络连接。".into());
        }
        serde_json::from_slice(&output.stdout).map_err(|_| FORMAT_ERROR.into())
    })
    .await
    .map_err(|_| "模型请求超时。".to_string())?
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::RefCell;
    use tokio::io::AsyncReadExt;

    #[tokio::test]
    #[ignore = "requires uv sync --locked in app"]
    async fn cancels_and_disconnects_real_python_queries() {
        let script = r#"
import asyncio
from pathlib import Path
from traceable_agent import desktop, agent
async def wait(run, question):
    await asyncio.Event().wait()
agent._query = wait
desktop.main(Path(":memory:"))
"#;
        let queries = Queries::default();
        for (signal, expected) in [
            (Signal::Cancel, "cancelled"),
            (Signal::Close, "interrupted"),
        ] {
            let task = exchange(
                python().args(["-c", script]),
                json!({"action":"query","repository":"foo/bar","question":"PR #1 改动？"}),
                Some((&queries, Instant::now())),
                |progress| {
                    if progress.kind == "started" {
                        queries.signal(signal).unwrap();
                    }
                    Ok(())
                },
            )
            .await
            .unwrap();
            assert_eq!(task["status"], expected);
        }
    }

    #[tokio::test]
    async fn separates_progress_from_task_data() {
        let output = r#"{"type":"progress","task_id":"abc","kind":"started"}
{"type":"progress","task_id":"abc","kind":"validated"}
{"type":"result","data":{"status":"succeeded","detail":"已完成"}}
"#;
        let sent = RefCell::new(vec![]);
        let data = receive(output.as_bytes(), |progress| {
            sent.borrow_mut().push(json!(progress));
            Ok(())
        })
        .await
        .unwrap();
        assert_eq!(
            sent.into_inner(),
            vec![
                json!({"task_id":"abc","kind":"started"}),
                json!({"task_id":"abc","kind":"validated"}),
            ]
        );
        assert_eq!(data, json!({"status":"succeeded","detail":"已完成"}));
        let history = br#"{"type":"result","data":[]}"#;
        assert_eq!(
            receive(&history[..], |_| panic!()).await.unwrap(),
            json!([])
        );
    }

    #[tokio::test]
    async fn reports_safe_errors_and_hides_malformed_output() {
        let error = r#"{"type":"error","message":"找不到该任务。"}"#;
        assert_eq!(
            receive(error.as_bytes(), |_| panic!()).await.unwrap_err(),
            "找不到该任务。"
        );
        for output in ["private details", ""] {
            let error = receive(output.as_bytes(), |_| panic!()).await.unwrap_err();
            assert!(error == FORMAT_ERROR || error == IO_ERROR);
        }
    }

    #[tokio::test]
    async fn cancellation_does_not_release_the_active_slot_early() {
        let queries = Queries::default();
        let mut signals = queries.begin().unwrap();
        queries.signal(Signal::Cancel).unwrap();
        assert!(queries.begin().is_err());
        let (stdin, mut reader) = tokio::io::duplex(128);
        let send = async {
            let mut bytes = [0; 20];
            reader.read_exact(&mut bytes).await.unwrap();
            assert_eq!(&bytes, b"{\"action\":\"cancel\"}\n");
            queries.signal(Signal::Close).unwrap();
            assert_eq!(reader.read(&mut bytes).await.unwrap(), 0);
        };
        tokio::join!(control(stdin, &mut signals), send);
        drop(signals);
        assert!(queries.begin().is_ok());
    }
}

// 每次请求单独启动 Python。PR 查询使用双向管道，普通对话只交换一次 JSON。
use crate::models::Snapshot;
use std::{
    path::{Path, PathBuf},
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

const START_ERROR: &str = if tauri::is_dev() {
    "无法启动 Python，请先在 app 目录运行 uv sync --locked。"
} else {
    "无法启动本地 Agent，请检查安装文件是否完整。"
};
const IO_ERROR: &str = "与 Python 服务的通信中断，请刷新历史记录。";
const FORMAT_ERROR: &str = "Python 服务返回的数据格式有误。";

#[derive(Clone, PartialEq, Eq, Debug)]
pub enum Signal {
    Running,
    Decide {
        ticket: u64,
        approve: bool,
        number: Option<u64>,
        edit: Option<String>,
    },
    Cancel,
    Close,
}

#[derive(Default)]
pub struct Queries(Mutex<Option<watch::Sender<Signal>>>);

impl Queries {
    // 只在检查和替换发送端时加锁。接收端随查询任务释放，取消期间仍占用查询名额。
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
            if matches!(signal, Signal::Decide { .. })
                && matches!(*sender.borrow(), Signal::Cancel | Signal::Close)
            {
                return Err("任务已停止。".into());
            }
            let _ = sender.send(signal);
        }
        Ok(())
    }
}

#[derive(Serialize, Deserialize)]
pub struct Progress {
    task_id: String,
    kind: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    budget: Option<Box<Budget>>,
}

#[derive(Serialize, Deserialize)]
struct Budget {
    step: u32,
    remaining: u32,
    limit: u32,
    milliseconds: u64,
    tool: Option<String>,
    ticket: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    write: Option<WritePreview>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    choices: Option<Vec<Value>>,
}

#[derive(Serialize, Deserialize)]
struct WritePreview {
    reason: String,
    target: String,
    content: String,
    impact: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    editable: Option<bool>,
}

#[derive(Deserialize)]
#[serde(tag = "type", rename_all = "lowercase")]
enum Message {
    Progress(Progress),
    Result { data: Value },
    Error { message: String },
}

pub enum Agent {
    Development { data: PathBuf },
    Installed { resources: PathBuf, data: PathBuf },
}

enum Entry {
    Desktop,
    Chat,
}

pub(crate) fn workspace() -> &'static Path {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .ancestors()
        .nth(2)
        .expect("桌面工程应位于仓库的 crates/desktop 目录")
}

fn python_path() -> PathBuf {
    let root = workspace().join("app/.venv");
    let path = if cfg!(windows) {
        "Scripts/python.exe"
    } else {
        "bin/python"
    };
    root.join(path)
}

fn python() -> Command {
    let mut command = runtime_command(python_path());
    command.args(["-I", "-X", "utf8"]);
    command
}

fn piped(mut command: Command) -> Command {
    #[cfg(windows)]
    command.creation_flags(windows_sys::Win32::System::Threading::CREATE_NO_WINDOW);
    // 只向界面转发协议里的错误消息，避免把 Python 异常堆栈和请求上下文暴露给用户。
    command
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .kill_on_drop(true);
    command
}

fn runtime_command(executable: impl AsRef<std::ffi::OsStr>) -> Command {
    let mut command = Command::new(executable);
    // 只继承启动运行时所需的系统变量。任何入口均不向子进程环境传递服务凭据。
    command.env_clear();
    for name in [
        "SystemRoot",
        "SystemDrive",
        "WINDIR",
        "COMSPEC",
        "PATH",
        "PATHEXT",
        "TEMP",
        "TMP",
        "TMPDIR",
        "USERPROFILE",
        "HOME",
        "APPDATA",
        "LOCALAPPDATA",
        "ProgramData",
        "ProgramFiles",
        "LANG",
        "LC_ALL",
        "NO_PROXY",
    ] {
        if let Some(value) = std::env::var_os(name) {
            command.env(name, value);
        }
    }
    command
}

impl Agent {
    pub fn data_dir(&self) -> &Path {
        match self {
            Self::Development { data } | Self::Installed { data, .. } => data,
        }
    }

    // 关于页只检查程序文件是否存在，不启动 Agent 或读取环境变量中的凭据。
    pub(crate) fn runtime_files(&self) -> (PathBuf, PathBuf) {
        match self {
            Self::Development { .. } => (
                python_path(),
                workspace().join(format!(
                    "target/debug/traceable-mcp-server{}",
                    std::env::consts::EXE_SUFFIX
                )),
            ),
            Self::Installed { resources, .. } => (
                resources.join("runtime/agent/traceable-agent.exe"),
                resources.join("runtime/traceable-mcp-server.exe"),
            ),
        }
    }

    fn command(&self, entry: Entry) -> Command {
        let mut command = match self {
            Self::Development { .. } => {
                let mut command = python();
                let module = match entry {
                    Entry::Desktop => "traceable_agent.desktop",
                    Entry::Chat => "traceable_agent.llm_chat",
                };
                command.args(["-m", module]);
                command
            }
            Self::Installed { resources, .. } => {
                // 安装资源只读，SQLite 和本机记录保存在当前用户的应用数据目录。
                let (executable, mcp) = self.runtime_files();
                let mut command = runtime_command(executable);
                command
                    .current_dir(resources.join("runtime"))
                    .env("TRACEABLE_MCP_SERVER", mcp);
                if matches!(entry, Entry::Chat) {
                    command.arg("chat");
                }
                command
            }
        };
        command.env("TRACEABLE_AGENT_DATA_DIR", self.data_dir());
        piped(command)
    }

    // 提醒执行器独立于查询作业。仅读取已经审批的持久队列，不接收模型或 GitHub 凭据。
    pub fn start_reminders(&self) -> std::io::Result<()> {
        if !self
            .data_dir()
            .join("history.sqlite3.notifications")
            .is_file()
        {
            return Ok(());
        }
        let mut command = match self {
            Self::Development { .. } => {
                let mut cmd = python();
                cmd.args(["-m", "traceable_agent.notifications"]);
                cmd
            }
            Self::Installed { .. } => runtime_command(self.runtime_files().0),
        };
        #[cfg(windows)]
        command.creation_flags(windows_sys::Win32::System::Threading::CREATE_NO_WINDOW);
        command
            .arg("reminders")
            .arg(self.data_dir().join("history.sqlite3"))
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null());
        // 只让这个独立进程在主窗口退出后继续运行。
        let mut worker = command.into_std().spawn()?;
        std::thread::spawn(move || {
            let _ = worker.wait();
        });
        Ok(())
    }

    pub async fn read(&self, request: Value) -> Result<Value, String> {
        let seconds = match request["action"].as_str() {
            Some("local_data") => 120,
            // 完整清单会依次加载客户端 SDK 和独立通知进程，保留冷启动及退出时间。
            Some("tool_catalog" | "pr_tools") => 45,
            _ => 15,
        };
        exchange(
            &mut self.command(Entry::Desktop),
            request,
            None,
            Duration::from_secs(seconds),
            |_| Ok(()),
        )
        .await
    }

    pub async fn check_model(&self, config: Snapshot) -> Result<Value, String> {
        let limit = Duration::from_secs(2 * config.timeout_seconds() + 15);
        let request = json!({"action":"check_model","model_config":config.into_agent_request()});
        exchange(
            &mut self.command(Entry::Desktop),
            request,
            None,
            limit,
            |_| Ok(()),
        )
        .await
    }

    pub async fn query(
        &self,
        mut request: Value,
        config: Snapshot,
        queries: &Queries,
        started: Instant,
        progress: impl Fn(Progress) -> Result<(), &'static str>,
    ) -> Result<Value, String> {
        config.check_tools()?;
        // 外层防挂起上限覆盖 CI 的额外 120 秒和 5 秒清理时间。各任务的实际预算由 Agent 执行。
        let limit = Duration::from_secs(60.max(config.timeout_seconds() + 15) + 125);
        request["model_config"] = config.into_agent_request();
        let mut task = exchange(
            &mut self.command(Entry::Desktop),
            request,
            Some((queries, started)),
            limit,
            progress,
        )
        .await?;
        if task["status"] == "succeeded"
            && task["events"].as_array().is_some_and(|events| {
                events
                    .iter()
                    .any(|e| e["kind"] == "evidence" && e["payload"]["delivery"] == "pending")
            })
            && self.start_reminders().is_err()
        {
            task["detail"] = json!(format!(
                "{}\n提醒已保存，但后台启动失败，请重启应用。",
                task["detail"].as_str().unwrap_or_default()
            ));
        }
        Ok(task)
    }
}

async fn receive(
    output: impl AsyncBufRead + Unpin,
    progress: impl Fn(Progress) -> Result<(), &'static str>,
) -> Result<Value, String> {
    // 每行一条消息。进度走 Tauri Channel，结果或错误用于结束本次命令。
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
    // 主动取消时写入控制消息，保持管道打开，等待 Python 保存并返回终态。
    // 关闭窗口时直接释放写端，Python 通过 EOF 识别连接中断。
    while signals.changed().await.is_ok() {
        let signal = signals.borrow_and_update().clone();
        let message = match signal {
            Signal::Running => continue,
            Signal::Close => break,
            Signal::Cancel => json!({"action":"cancel"}),
            Signal::Decide {
                ticket,
                approve,
                number,
                edit,
            } => {
                json!({"action":"decide", "ticket":ticket, "approve":approve, "number":number,"edit":edit})
            }
        };
        if stdin
            .write_all(format!("{message}\n").as_bytes())
            .await
            .is_err()
            || stdin.flush().await.is_err()
        {
            break;
        }
    }
}

async fn exchange(
    command: &mut Command,
    mut request: Value,
    query: Option<(&Queries, Instant)>,
    limit: Duration,
    progress: impl Fn(Progress) -> Result<(), &'static str>,
) -> Result<Value, String> {
    // 历史、会话和工具清单请求可与查询并行，只有 PR 查询需要注册取消通道。
    let mut signals = query.map(|(queries, _)| queries.begin()).transpose()?;
    let mut child = command.spawn().map_err(|_| START_ERROR)?;
    #[cfg(windows)]
    let _job = crate::windows::supervise(&child)?;
    let mut stdin = child.stdin.take().ok_or(IO_ERROR)?;
    let stdout = child.stdout.take().ok_or(IO_ERROR)?;
    if let Some((_, start)) = query {
        // 两个进程无法直接交换 Instant。提交时间让 Python 把解释器启动也计入预算，
        // 已耗时则提供一个不受系统时钟回拨影响的下限。
        let elapsed = start.elapsed();
        request["elapsed_ms"] = json!(elapsed.as_millis());
        if let Ok(now) = SystemTime::now().duration_since(UNIX_EPOCH) {
            request["submitted_ms"] = json!(now.saturating_sub(elapsed).as_millis());
        }
    }

    timeout(limit, async {
        stdin
            .write_all(format!("{request}\n").as_bytes())
            .await
            .map_err(|_| IO_ERROR)?;
        stdin.flush().await.map_err(|_| IO_ERROR)?;
        let reply = receive(BufReader::new(stdout), progress);
        tokio::pin!(reply);
        let result = if let Some(signals) = &mut signals {
            // 控制通道先关闭时，继续读取同一个响应，保留已经读到的进度和最后一条消息。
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

fn chat_error(stdout: &[u8]) -> String {
    // 只接受 Python 从安全异常转换出的单字段消息，不将原始输出或堆栈发给 WebView。
    #[derive(Deserialize)]
    #[serde(deny_unknown_fields)]
    struct ChatError {
        error: String,
    }
    match serde_json::from_slice::<ChatError>(stdout) {
        Ok(reply) if !reply.error.trim().is_empty() => reply.error,
        _ => "模型请求失败，请检查模型配置和网络连接。".into(),
    }
}

impl Agent {
    pub async fn chat(
        &self,
        prompt: String,
        thread_id: String,
        config: Snapshot,
    ) -> Result<Value, String> {
        self.chat_with_target(prompt, thread_id, config, None).await
    }

    pub async fn chat_with_target(
        &self,
        prompt: String,
        thread_id: String,
        config: Snapshot,
        target: Option<Value>,
    ) -> Result<Value, String> {
        let mut child = self.command(Entry::Chat).spawn().map_err(|_| START_ERROR)?;
        #[cfg(windows)]
        let _job = crate::windows::supervise(&child)?;
        let limit = Duration::from_secs(config.timeout_seconds() + 15);
        let request = json!({
            "prompt": prompt, "thread_id": thread_id, "target":target,
            "model_config": config.into_agent_request(),
        })
        .to_string();
        timeout(limit, async {
            let mut stdin = child.stdin.take().ok_or(IO_ERROR)?;
            stdin
                .write_all(request.as_bytes())
                .await
                .map_err(|_| IO_ERROR)?;
            drop(stdin);
            let output = child.wait_with_output().await.map_err(|_| IO_ERROR)?;
            if !output.status.success() {
                return Err(chat_error(&output.stdout));
            }
            serde_json::from_slice(&output.stdout).map_err(|_| FORMAT_ERROR.into())
        })
        .await
        .map_err(|_| "模型请求超时。".to_string())?
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::RefCell;
    use tokio::io::AsyncReadExt;

    #[tokio::test]
    #[ignore = "requires uv sync --locked in app"]
    async fn agent_environment_excludes_service_credentials() {
        let script = r#"
import os, sys
names = ('LLM_', 'OPENAI_', 'GITHUB_', 'GH_', 'NOTIFICATION_', 'VECTOR_')
assert not any(name.startswith(names) for name in os.environ)
assert 'synthetic-check' not in str(sys.argv) + str(os.environ)
"#;
        let output = piped(python()).args(["-c", script]).output().await.unwrap();
        assert!(output.status.success());
    }

    #[test]
    fn switches_both_entry_points_to_the_bundled_agent() {
        let resources = PathBuf::from("应用安装目录");
        let agent = Agent::Installed {
            resources: resources.clone(),
            data: "用户数据".into(),
        };
        for (entry, args) in [(Entry::Desktop, vec![]), (Entry::Chat, vec!["chat"])] {
            let command = agent.command(entry);
            let command = command.as_std();
            assert_eq!(
                command.get_program(),
                resources.join("runtime/agent/traceable-agent.exe")
            );
            assert_eq!(command.get_args().collect::<Vec<_>>(), args);
        }
    }

    #[cfg(all(windows, feature = "custom-protocol"))]
    #[tokio::test]
    #[ignore = "requires TRACEABLE_TEST_RESOURCE_DIR pointing to a built Windows app"]
    async fn installed_agent() {
        let resources = PathBuf::from(std::env::var_os("TRACEABLE_TEST_RESOURCE_DIR").unwrap());
        assert!(resources.is_absolute());
        let data = std::env::temp_dir().join(format!("traceable 安装测试-{}", std::process::id()));
        std::fs::create_dir(&data).unwrap();
        let agent = Agent::Installed {
            resources,
            data: data.clone(),
        };
        let tools = agent.read(json!({"action":"pr_tools"})).await.unwrap();
        assert_eq!(tools.as_array().unwrap().len(), 7);

        // 本机端口保持监听但不回复，确保取消与中断发生在 MCP 就绪之后，且不会访问外网。
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let queries = Queries::default();
        for (signal, expected) in [
            (Signal::Cancel, "cancelled"),
            (Signal::Close, "interrupted"),
        ] {
            let task = agent
                .query(
                    json!({"action":"query","repository":"foo/bar","question":"PR #1 改动？"}),
                    Snapshot::from_parts(
                        &format!("http://{}/v1", listener.local_addr().unwrap()),
                        "test",
                        "fake-test-key",
                    )
                    .unwrap(),
                    &queries,
                    Instant::now(),
                    |progress| {
                        if progress.kind == "model_request" {
                            queries.signal(signal.clone()).unwrap();
                        }
                        Ok(())
                    },
                )
                .await
                .unwrap();
            assert_eq!(task["status"], expected, "{task}");
            let saved = agent
                .read(json!({"action":"show","id":task["id"]}))
                .await
                .unwrap();
            assert_eq!(saved, task);
        }
        std::fs::remove_file(data.join("history.sqlite3")).unwrap();
        std::fs::remove_dir(data).unwrap();
    }

    #[tokio::test]
    #[ignore = "requires uv sync --locked in app"]
    async fn cancels_and_disconnects_real_python_queries() {
        // 只替换联网查询，保留真实的进程通信和内存数据库，以区分取消与断开连接。
        let script = r#"
import asyncio
from pathlib import Path
from traceable_agent import desktop, agent
async def wait(run, question, github_token, review=None):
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
                piped(python()).args(["-c", script]),
                json!({"action":"query","repository":"foo/bar","question":"PR #1 改动？"}),
                Some((&queries, Instant::now())),
                Duration::from_secs(65),
                |progress| {
                    if progress.kind == "started" {
                        queries.signal(signal.clone()).unwrap();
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
    #[ignore = "requires uv sync --locked in app"]
    async fn write_approval_through_real_pipes() {
        let script = r#"
import sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from fixture_mcp import fixture_service
from traceable_agent import agent,desktop,services
services.BUILTINS=(fixture_service(),)
async def offline(client,request,call):
    if len(request["messages"]) > 2:
        return {"content":"done"}
    return {"role":"assistant","tool_calls":[{"id":"call","type":"function","function":{
        "name":"simulate_note","arguments":'{"pr_number":42,"content":"preview-only"}'}}]}
agent.complete=offline
desktop.main(Path(":memory:"))
"#;
        for (choice, expected) in [
            (Some(true), "succeeded"),
            (Some(false), "cancelled"),
            (None, "interrupted"),
        ] {
            let queries = Queries::default();
            let task = exchange(
                piped(python()).args(["-c",script]).arg(workspace().join("app/tests")),
                json!({"action":"query","repository":"foo/bar","question":"PR #42",
                    "interactive":true,"full":true,"model_config":{"model":"mock","api_key":"test-secret",
                    "base_url":"https://mock.test","api_type":"chat_completions","thinking":"default"}}),
                Some((&queries, Instant::now())),
                Duration::from_secs(30),
                |progress| {
                    let budget=progress.budget.unwrap();
                    if let Some(ticket)=budget.ticket {
                        assert_eq!(progress.kind,"awaiting_confirmation");
                        let write=budget.write.unwrap();
                        assert_eq!(write.target,"foo/bar#42");
                        assert_eq!(write.content,"preview-only");
                        assert!(!write.reason.is_empty() && !write.impact.is_empty());
                        let signal=match choice {
                            Some(approve)=>Signal::Decide{ticket,approve,number:None,edit:None},
                            None=>Signal::Close,
                        };
                        queries.signal(signal).unwrap();
                    }
                    Ok(())
                },
            ).await.unwrap();
            assert_eq!(task["status"], expected, "{}", task["detail"]);
            for kind in ["write_dispatched", "evidence"] {
                assert_eq!(
                    task["events"]
                        .as_array()
                        .unwrap()
                        .iter()
                        .filter(|e| e["kind"] == kind)
                        .count(),
                    usize::from(choice == Some(true))
                );
            }
            for hidden in ["test-secret", "ticket", "signature", "preview-only"] {
                assert!(!task.to_string().contains(hidden));
            }
        }
    }

    #[tokio::test]
    #[ignore = "requires uv sync --locked in app"]
    async fn interactive_decisions_match_saved_steps() {
        // 替换联网部分，使用真实的双向控制管道、确认逻辑与事件记录。
        let script = r#"
from pathlib import Path
from traceable_agent import desktop, agent
async def offline(run, question, github_token, review):
    run.record("validated", {"pr_number": 42})
    assert await review(run, "get_pr_overview", 42, True)
    run.record("tool_request", {"name": "get_pr_overview"})
    run.declined = not await review(run, "list_pr_files", 42, False)
    return "done"
agent._query = offline
desktop.main(Path(":memory:"))
"#;
        let queries = Queries::default();
        let steps = RefCell::new(Vec::new());
        let task = exchange(
            piped(python()).args(["-c", script]),
            json!({"action":"query","repository":"foo/bar","question":"PR #42",
                "interactive":true,"confirm_tools":true}),
            Some((&queries, Instant::now())),
            Duration::from_secs(30),
            |progress| {
                let budget = progress.budget.unwrap();
                let mut steps = steps.borrow_mut();
                assert_eq!(budget.step as usize, steps.len());
                if let Some(ticket) = budget.ticket {
                    let approve = progress.kind == "needs_number";
                    assert_eq!(budget.remaining, if approve { 2 } else { 1 });
                    queries
                        .signal(Signal::Decide {
                            ticket,
                            approve,
                            number: Some(42),
                            edit: None,
                        })
                        .unwrap();
                }
                steps.push(progress.kind);
                Ok(())
            },
        )
        .await
        .unwrap();
        assert_eq!(task["status"], "cancelled");
        let events = task["events"].as_array().unwrap();
        let steps = steps.into_inner();
        assert_eq!(steps[0], "started");
        assert_eq!(steps.len(), events.len() + 1);
        assert_eq!(steps.last().unwrap(), "declined");
        for (event, kind) in events.iter().zip(&steps[1..]) {
            assert_eq!(event["kind"], kind.as_str());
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
        assert_eq!(
            chat_error(r#"{"error":"当前模型不支持指定参数。"}"#.as_bytes()),
            "当前模型不支持指定参数。"
        );
        for output in [
            "private details",
            r#"{"error":"private details","trace":"trace"}"#,
        ] {
            assert!(!chat_error(output.as_bytes()).contains("private"));
        }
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

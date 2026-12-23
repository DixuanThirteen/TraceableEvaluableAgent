//! 首次使用、重启及断线恢复。目录与凭据库均为本次测试独占。
use super::super::settings;
use super::*;
use crate::models::Snapshot;
use std::{path::Path, process::Stdio};
use tokio::process::Command;

// 正式桌面桥不会传递调试地址。只在此测试的 PR 子进程中，将 MCP 指向
// Python 集成测试使用的本地 GitHub 服务，模型仍使用用户保存的同一份快照。
async fn local_pr(data: &Path, snapshot: Snapshot, parent: Option<&str>) -> Value {
    let app = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../app");
    let executable = if cfg!(windows) {
        "Scripts/python.exe"
    } else {
        "bin/python"
    };
    let mut python = Command::new(app.join(".venv").join(executable));
    python.env_clear();
    for name in ["SystemRoot", "PATH", "TEMP", "TMP", "HOME", "USERPROFILE"] {
        if let Some(value) = std::env::var_os(name) {
            python.env(name, value);
        }
    }
    #[cfg(windows)]
    python.creation_flags(windows_sys::Win32::System::Threading::CREATE_NO_WINDOW);
    let script = r#"
import mcp, runpy, sys
from traceable_agent import desktop
with runpy.run_path(sys.argv[1])["_server"]() as github:
    stdio = mcp.stdio_client
    def local(params):
        params.env = {"TRACEABLE_GITHUB_API": f"http://127.0.0.1:{github.server_port}"}
        return stdio(params)
    mcp.stdio_client = local
    desktop.main()
    assert github.paths == ["/repos/owner/repo/pulls/42/files?per_page=100"]
    assert github.github_auth == [None]
"#;
    let mut child = python
        .args(["-I", "-X", "utf8", "-c", script])
        .arg(app.join("tests/test_cli.py"))
        .env("TRACEABLE_AGENT_DATA_DIR", data)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .kill_on_drop(true)
        .spawn()
        .unwrap();
    let request = json!({
        "action":"query", "repository":"owner/repo", "question":"PR #42 改了哪些文件？",
        "thread_id":"first", "prompt":"改了哪些文件？", "parent_id":parent,
        "model_config":snapshot.into_agent_request()
    });
    // 写端需保持打开，提前 EOF 会被桌面协议视为取消。
    let mut input = child.stdin.take().unwrap();
    input
        .write_all(format!("{request}\n").as_bytes())
        .await
        .unwrap();
    let output = child.wait_with_output().await.unwrap();
    assert!(output.status.success());
    assert_no_keys(&output.stdout);
    let last = std::str::from_utf8(&output.stdout)
        .unwrap()
        .lines()
        .last()
        .unwrap();
    let mut reply: Value = serde_json::from_str(last).unwrap();
    assert_eq!(reply["data"]["status"], "succeeded");
    reply["data"].take()
}

async fn call(listener: &TcpListener, name: &str, args: Value) {
    let (mut socket, request) = read_request(listener, CHAT_KEY).await;
    assert_eq!(request["reasoning_effort"], "low");
    assert!(
        request["tools"]
            .as_array()
            .unwrap()
            .iter()
            .any(|t| t["function"]["name"] == name)
    );
    let body = json!({
        "id":"mock", "object":"chat.completion", "created":1, "model":"mock",
        "choices":[{"index":0, "finish_reason":"tool_calls", "message":{
            "role":"assistant", "tool_calls":[{"id":"call-1", "type":"function",
                "function":{"name":name,"arguments":args.to_string()}}]
        }}]
    })
    .to_string();
    let response = format!(
        "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
        body.len()
    );
    socket.write_all(response.as_bytes()).await.unwrap();
}

#[tokio::test]
#[ignore = "requires uv sync --locked in app and a debug build of traceable-mcp-server"]
async fn onboarding_and_offline_recovery() {
    let mut fixture = Fixture::new();
    fixture
        .dir
        .set_file_name(format!("首次启动 中文与空格 {}", uuid::Uuid::new_v4()));
    let start = || Agent::Development {
        data: fixture.dir.clone(),
    };
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let url = format!("http://{}/v1", listener.local_addr().unwrap());
    let draft = || {
        let mut form = draft(None, &url, Some(CHAT_KEY), "mock", "local");
        form.fields.thinking = Thinking::Low;
        form
    };
    let requests = async {
        let models = fixture.open(None);
        assert_eq!(settings(&models)["source"], "missing");
        let agent = start();
        let check = agent
            .check_model(models.for_check(Some(draft())).unwrap())
            .await
            .unwrap();
        assert_eq!(check, json!({"service":"ok","reply":"ok","tools":"ok"}));
        assert!(models.snapshot().is_err());
        let saved = save(&models, draft()).unwrap();
        let id = saved.selected_id.unwrap();
        let submit = || models.snapshot_for(&saved.revision).unwrap();
        let answer = agent
            .chat("你好".into(), "first".into(), submit())
            .await
            .unwrap();
        let task = local_pr(&fixture.dir, submit(), None).await;
        drop((models, agent));

        let models = fixture.open(None);
        let agent = start();
        let restored = settings(&models);
        assert_eq!(restored["selectedId"], json!(id));
        assert_eq!(restored["revision"], saved.revision);
        let retry = || {
            let config = models.snapshot_for(&saved.revision).unwrap();
            agent.chat("继续".into(), "first".into(), config)
        };
        let error = retry().await.unwrap_err();
        assert_no_keys(error.as_bytes());
        assert!(error.contains("无法连接"));
        let recovered = retry().await.unwrap();
        let turns = agent
            .read(json!({"action":"conversation","id":"first"}))
            .await
            .unwrap();
        assert_eq!(turns.as_array().unwrap().len(), 3);
        assert_eq!(turns[0]["answer"], answer["answer"]);
        assert_eq!(turns[1]["task"], task);
        assert_eq!(turns[2]["answer"], recovered["answer"]);
        assert_eq!(
            recovered["execution"]["evidenceTaskIds"],
            json!([task["id"]])
        );
        assert_eq!(turns[2]["execution"], recovered["execution"]);
        for file in ["history.sqlite3", "model-profiles.json"] {
            assert_no_keys(&fs::read(fixture.dir.join(file)).unwrap());
        }
    };
    let serve = async {
        let ordinary = || serve_once(&listener, "mock", CHAT_KEY, false, Some("low"));
        ordinary().await;
        call(&listener, "connection_ping", json!({"number":7})).await;
        ordinary().await;
        call(&listener, "list_pr_files", json!({"pr_number":42})).await;
        let (socket, request) = read_request(&listener, CHAT_KEY).await;
        assert!(request["messages"].to_string().contains("新文件"));
        reply(socket).await;
        // 第一次追问时断开连接，重试时恢复相同地址的服务。
        drop(read_request(&listener, CHAT_KEY).await);
        ordinary().await;
    };
    timeout(Duration::from_secs(90), async {
        tokio::join!(requests, serve);
    })
    .await
    .expect("首次使用与断线恢复超时");
}

#[tokio::test]
#[ignore = "requires uv sync --locked in app and a debug build of traceable-mcp-server"]
async fn bound_thread_requery_and_delete_keep_both_tasks() {
    let fixture = Fixture::new();
    let models = fixture.open(None);
    let agent = Agent::Development {
        data: fixture.dir.clone(),
    };
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let url = format!("http://{}/v1", listener.local_addr().unwrap());
    let mut form = draft(None, &url, Some(CHAT_KEY), "mock", "session");
    form.fields.thinking = Thinking::Low;
    let saved = save(&models, form).unwrap();
    let submit = || models.snapshot_for(&saved.revision).unwrap();
    let version =
        json!({"kind":"branch","value":"main","sha":"a".repeat(40),"repository":"owner/repo"});
    let requests = async {
        let edit = |operation: &str, value: Value| {
            agent.read(
                json!({"action":"change_thread","id":"first","operation":operation,"value":value}),
            )
        };
        edit("bind", json!("owner/repo")).await.unwrap();
        let reply = agent
            .chat_with_target(
                "分支".into(),
                "first".into(),
                submit(),
                Some(version.clone()),
            )
            .await
            .unwrap();
        assert_eq!(reply["target"], version);
        let first = local_pr(&fixture.dir, submit(), None).await;
        let second = local_pr(&fixture.dir, submit(), first["id"].as_str()).await;
        assert_ne!(first["id"], second["id"]);
        assert_eq!(second["parent_id"], first["id"]);
        let turns = agent
            .read(json!({"action":"conversation","id":"first"}))
            .await
            .unwrap();
        assert_eq!(turns[0]["target"], version);
        assert_eq!(turns[1]["task"], first);
        assert_eq!(turns[2]["task"], second);
        edit("rename", json!("回归")).await.unwrap();
        let rows = agent
            .read(json!({"action":"threads","keyword":"main"}))
            .await
            .unwrap();
        assert_eq!(rows[0]["title"], "回归");
        assert_eq!(rows[0]["hit"], true);
        edit("delete", json!(true)).await.unwrap();
        assert_eq!(
            agent.read(json!({"action":"threads"})).await.unwrap(),
            json!([])
        );
        let tasks = agent.read(json!({"action":"history"})).await.unwrap();
        assert_eq!(tasks.as_array().unwrap().len(), 2);
        assert_eq!(tasks[0]["parent_id"], first["id"]);
    };
    let serve = async {
        let (socket, body) = read_request(&listener, CHAT_KEY).await;
        assert!(body["messages"].to_string().contains(&"a".repeat(40)));
        reply(socket).await;
        for _ in 0..2 {
            call(&listener, "list_pr_files", json!({"pr_number":42})).await;
            serve_once(&listener, "mock", CHAT_KEY, true, Some("low")).await;
        }
    };
    timeout(Duration::from_secs(80), async {
        tokio::join!(requests, serve);
    })
    .await
    .unwrap();
}

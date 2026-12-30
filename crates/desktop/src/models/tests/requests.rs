mod first_run;

use super::{Fixture, Thinking, draft, save};
use crate::bridge::{Agent, Queries};
use serde_json::{Value, json};
use std::{
    fs,
    time::{Duration, Instant},
};
use tokio::{
    io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader},
    net::{TcpListener, TcpStream},
    time::timeout,
};

const CHAT_KEY: &str = "synthetic-chat-a-740fd9";
const PR_KEY: &str = "synthetic-agent-b-593ae2";
const PR_MODEL: &str = "vendor/DeepSeek-flash";
const PRIVATE: &str = "mock-private-reasoning";

#[tokio::test]
#[ignore = "requires uv sync --locked in app"]
async fn checks_unsaved_profile_without_writing_chat_history() {
    let fixture = Fixture::new();
    let models = fixture.open(None);
    let agent = Agent::Development {
        data: fixture.dir.clone(),
    };
    let http = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let url = format!("http://{}/v1", http.local_addr().unwrap());
    let form = draft(None, &url, Some(CHAT_KEY), "mock", "session");
    let snapshot = models.for_check(Some(form)).unwrap();
    let serve = async {
        serve_once(&http, "mock", CHAT_KEY, false, Some("medium")).await;
        let (socket, request) = read_request(&http, CHAT_KEY).await;
        assert_eq!(request["tools"].as_array().unwrap().len(), 1);
        assert_eq!(request["tools"][0]["function"]["name"], "connection_ping");
        reply(socket).await;
    };
    let (response, _) = timeout(Duration::from_secs(40), async {
        tokio::join!(agent.check_model(snapshot), serve)
    })
    .await
    .unwrap();
    let result = response.unwrap();
    assert_no_keys(result.to_string().as_bytes());
    assert_eq!(
        result,
        json!({"service":"ok","reply":"ok","tools":"unsupported"})
    );
    assert!(!fixture.dir.join("history.sqlite3").exists());
    assert!(!fixture.dir.join("model-profiles.json").exists());
}

fn assert_no_keys(bytes: &[u8]) {
    for key in [CHAT_KEY, PR_KEY, PRIVATE] {
        assert!(!bytes.windows(key.len()).any(|part| part == key.as_bytes()));
    }
}

// 只验证凭据匹配与否，断言失败时不打印请求头和正文。
async fn read_request(listener: &TcpListener, key: &str) -> (TcpStream, Value) {
    let (socket, _) = listener.accept().await.unwrap();
    let mut stream = BufReader::new(socket);
    let mut line = String::new();
    stream.read_line(&mut line).await.unwrap();
    assert!(line.starts_with("POST /v1/chat/completions "));
    let mut length = None;
    let mut authorized = false;
    loop {
        line.clear();
        assert!(stream.read_line(&mut line).await.unwrap() > 0);
        if line == "\r\n" {
            break;
        }
        let (name, value) = line.split_once(':').unwrap();
        if name.eq_ignore_ascii_case("authorization") {
            assert!(!authorized && value.trim() == format!("Bearer {key}"));
            authorized = true;
        } else if name.eq_ignore_ascii_case("content-length") {
            length = Some(value.trim().parse::<usize>().unwrap());
        }
    }
    assert!(authorized);
    let size = length.unwrap();
    assert!(size < 1024 * 1024);
    let mut body = vec![0; size];
    stream.read_exact(&mut body).await.unwrap();
    assert_no_keys(&body);
    (stream.into_inner(), serde_json::from_slice(&body).unwrap())
}

async fn serve_once(
    listener: &TcpListener,
    model: &str,
    key: &str,
    expect_tools: bool,
    effort: Option<&str>,
) {
    let (socket, request) = read_request(listener, key).await;
    assert!(request["model"] == model);
    match effort {
        Some(value) => assert_eq!(request["reasoning_effort"], value),
        None => assert!(request.get("reasoning_effort").is_none()),
    }
    assert_eq!(request["tools"].is_array(), expect_tools);
    reply(socket).await;
}

async fn reply(mut socket: TcpStream) {
    // 故意不发出工具调用。PR 经过真实 MCP 发现和模型请求，随后按预期失败，无 GitHub 请求。
    let reply = json!({
        "id":"local", "object":"chat.completion", "created":1, "model":"actual-model",
        "usage":{"prompt_tokens":21, "completion_tokens":7, "total_tokens":28},
        "choices":[{"index":0,"finish_reason":"stop",
                   "message":{"role":"assistant","content":"本地模拟回复","reasoning_content":PRIVATE}}]
    })
    .to_string();
    let response = format!(
        "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{reply}",
        reply.len()
    );
    socket.write_all(response.as_bytes()).await.unwrap();
}

#[tokio::test]
#[ignore = "requires uv sync --locked in app and a debug build of traceable-mcp-server"]
async fn chat_and_pr_send_separate_snapshots_without_persisting_keys() {
    let fixture = Fixture::new();
    let models = fixture.open(None);
    let agent = Agent::Development {
        data: fixture.dir.clone(),
    };
    let chat = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let pr = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let add = |listener: &TcpListener, model, key, thinking| {
        let url = format!("http://{}/v1", listener.local_addr().unwrap());
        let mut profile = draft(None, &url, Some(key), model, "session");
        profile.fields.thinking = thinking;
        save(&models, profile).unwrap().selected_id
    };
    let chat_id = add(&chat, "chat-a", CHAT_KEY, Thinking::Medium);
    let pr_id = add(&pr, PR_MODEL, PR_KEY, Thinking::High);
    let run = async {
        models.access(|s, c| s.select(c, chat_id)).unwrap();
        let snapshot = |choice| models.snapshot().unwrap().with_thinking(choice).unwrap();
        let chat = agent.chat(
            "你好".into(),
            "thread".into(),
            snapshot(Some(Thinking::XHigh)),
        );
        models.access(|s, c| s.select(c, pr_id)).unwrap();
        let answer = chat.await.unwrap();
        assert_no_keys(answer.to_string().as_bytes());
        assert_eq!(answer["answer"], "本地模拟回复");
        assert_eq!(answer["execution"]["thinking"], "xhigh");
        let check_usage = |calls: &serde_json::Value, purpose: &str| {
            assert_eq!(calls.as_array().unwrap().len(), 1);
            let call = &calls[0];
            assert_eq!(call["model"], "actual-model");
            assert_eq!(call["promptTokens"], 21);
            assert_eq!(call["completionTokens"], 7);
            assert_eq!(call["totalTokens"], 28);
            assert_eq!(call["purpose"], purpose);
            assert_eq!(call["status"], "succeeded");
            assert_eq!(call["usage_source"], "provider");
            assert!(call["duration_ms"].is_u64());
            assert!(call["request_id"].is_string());
        };
        check_usage(&answer["execution"]["calls"], "chat");
        let task = agent
            .query(
                json!({"action":"query","repository":"foo/bar","question":"PR #1 改动？",
                       "thread_id":"thread","prompt":"改动？"}),
                snapshot(Some(Thinking::Max)),
                &Queries::default(),
                Instant::now(),
                |_| Ok(()),
            )
            .await
            .unwrap();
        assert_no_keys(task.to_string().as_bytes());
        assert_eq!(task["status"], "failed");
        assert_eq!(task["execution"]["thinking"], "max");
        check_usage(&task["execution"]["calls"], "decision");
        assert_ne!(
            task["execution"]["calls"][0]["request_id"],
            answer["execution"]["calls"][0]["request_id"]
        );
        assert!(task["detail"].as_str().unwrap().contains("未调用工具"));
        models
            .access(|s, c| s.remove(c, pr_id.unwrap(), false))
            .unwrap();
        assert!(models.snapshot().is_err());
        let history = agent
            .read(json!({"action":"conversation","id":"thread"}))
            .await
            .unwrap();
        assert_no_keys(history.to_string().as_bytes());
        assert_eq!(history[0]["answer"], answer["answer"]);
        assert_eq!(history[0]["execution"], answer["execution"]);
        assert_eq!(history[1]["task"], task);
        // 显式选模型默认时省略参数，下一轮未覆盖时恢复已保存的中等强度。
        models.access(|s, c| s.select(c, chat_id)).unwrap();
        for choice in [Some(Thinking::Ultra), Some(Thinking::Default), None] {
            agent
                .chat("继续".into(), "thread".into(), snapshot(choice))
                .await
                .unwrap();
        }
        for file in ["history.sqlite3", "model-profiles.json"] {
            assert_no_keys(&fs::read(fixture.dir.join(file)).unwrap());
        }
    };
    timeout(Duration::from_secs(45), async {
        tokio::join!(
            async {
                for effort in [Some("xhigh"), Some("ultra"), None, Some("medium")] {
                    serve_once(&chat, "chat-a", CHAT_KEY, false, effort).await;
                }
            },
            serve_once(&pr, PR_MODEL, PR_KEY, true, Some("max")),
            run
        );
    })
    .await
    .expect("本地模型集成测试超时");
}

#[tokio::test]
#[ignore = "requires uv sync --locked in app"]
async fn chat_forwards_sampling_and_off_and_allows_default_retry_after_rejection() {
    let fixture = Fixture::new();
    let models = fixture.open(None);
    let agent = Agent::Development {
        data: fixture.dir.clone(),
    };
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let url = format!("http://{}/v1", listener.local_addr().unwrap());
    let mut profile = draft(None, &url, Some(CHAT_KEY), "generic", "session");
    profile.fields.generation = serde_json::from_value(json!({
        "timeoutSeconds":25, "maxTokens":128, "temperature":0.4, "topP":0.8, "contextLength":4096
    }))
    .unwrap();
    save(&models, profile).unwrap();
    let run = async {
        let chat = |thinking| {
            let config = models
                .snapshot()
                .unwrap()
                .with_thinking(Some(thinking))
                .unwrap();
            agent.chat("你好".into(), "retry".into(), config)
        };
        let error = chat(Thinking::High).await.unwrap_err();
        assert!(error.contains("400") && error.contains("默认"));
        assert_no_keys(error.as_bytes());
        for mode in [Thinking::Default, Thinking::Off] {
            let answer = chat(mode).await.unwrap();
            let execution = &answer["execution"];
            assert_eq!(execution["thinking"], json!(mode));
            assert_eq!(execution["timeoutSeconds"], 25);
            assert_eq!(execution["contextLength"], 4096);
            assert_eq!(execution["temperature"], 0.4);
        }
        let mut deepseek = draft(None, &url, Some(CHAT_KEY), PR_MODEL, "session");
        deepseek.fields.thinking = Thinking::Off;
        save(&models, deepseek).unwrap();
        let answer = chat(Thinking::Off).await.unwrap();
        assert_eq!(answer["execution"]["thinking"], "off");
        assert_no_keys(&fs::read(fixture.dir.join("history.sqlite3")).unwrap());
    };
    let serve = async {
        for effort in [Some("high"), None, Some("none")] {
            let (mut socket, request) = read_request(&listener, CHAT_KEY).await;
            assert_eq!(
                request.get("reasoning_effort").and_then(Value::as_str),
                effort
            );
            assert_eq!(request["max_tokens"], 128);
            assert_eq!(request["temperature"], 0.4);
            assert_eq!(request["top_p"], 0.8);
            for private in [
                "thinking",
                "contextLength",
                "timeoutSeconds",
                "capabilities",
                "generation",
            ] {
                assert!(request.get(private).is_none());
            }
            if effort == Some("high") {
                let body = json!({"error":{"message":CHAT_KEY}}).to_string();
                let error = format!(
                    "HTTP/1.1 400 Bad Request\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                    body.len()
                );
                socket.write_all(error.as_bytes()).await.unwrap();
            } else {
                reply(socket).await;
            }
        }
        let (socket, request) = read_request(&listener, CHAT_KEY).await;
        assert_eq!(request["thinking"], json!({"type":"disabled"}));
        assert!(request.get("reasoning_effort").is_none());
        reply(socket).await;
    };
    timeout(Duration::from_secs(45), async {
        tokio::join!(run, serve);
    })
    .await
    .expect("本地模型集成测试超时");
}

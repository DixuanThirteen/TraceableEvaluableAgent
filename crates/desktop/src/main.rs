mod bridge;
#[cfg(windows)]
mod windows;

use std::time::Instant;

use bridge::{Progress, Queries, Signal};
use serde_json::{Value, json};
use tauri::{Manager, State, WindowEvent, ipc::Channel};

#[derive(serde::Serialize)]
struct AppInfo {
    name: String,
    version: String,
}

#[tauri::command]
fn get_app_info() -> AppInfo {
    AppInfo {
        name: "TraceableEvaluableAgent".to_string(),
        version: env!("CARGO_PKG_VERSION").to_string(),
    }
}

#[tauri::command]
async fn ask_llm(prompt: String) -> Result<Value, String> {
    bridge::chat(prompt).await
}

#[tauri::command]
async fn query_pr(
    repository: String,
    question: String,
    on_progress: Channel<Progress>,
    queries: State<'_, Queries>,
) -> Result<Value, String> {
    let started = Instant::now();
    let request = json!({"action":"query", "repository":repository, "question":question});
    bridge::request(request, Some((&queries, started)), |progress| {
        on_progress
            .send(progress)
            .map_err(|_| "无法向窗口发送进度。")
    })
    .await
}

#[tauri::command]
fn cancel_query(queries: State<'_, Queries>) -> Result<(), String> {
    queries.signal(Signal::Cancel)
}

#[tauri::command]
async fn query_history() -> Result<Value, String> {
    bridge::request(json!({"action":"history"}), None, |_| Ok(())).await
}

#[tauri::command]
async fn query_detail(id: String) -> Result<Value, String> {
    bridge::request(json!({"action":"show", "id":id}), None, |_| Ok(())).await
}

fn pr_url(repository: &str, number: i32) -> Result<String, String> {
    let Some((owner, repo)) = repository.split_once('/') else {
        return Err("无效的 PR 仓库。".into());
    };
    if number < 1
        || !(1..=39).contains(&owner.len())
        || owner.starts_with('-')
        || owner.ends_with('-')
        || owner.contains("--")
        || !owner
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || c == b'-')
        || !(1..=100).contains(&repo.len())
        || matches!(repo, "." | "..")
        || !repo
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"-._".contains(&c))
    {
        return Err("无效的 PR 来源。".into());
    }
    Ok(format!("https://github.com/{repository}/pull/{number}"))
}

#[tauri::command]
fn open_pr(repository: String, number: i32) -> Result<(), String> {
    #[cfg(windows)]
    return windows::open(&pr_url(&repository, number)?);
    #[cfg(not(windows))]
    {
        pr_url(&repository, number)?;
        Err("当前桌面开发版仅支持 Windows。".into())
    }
}

fn main() {
    tauri::Builder::default()
        .manage(Queries::default())
        .on_window_event(|window, event| {
            if matches!(
                event,
                WindowEvent::CloseRequested { .. } | WindowEvent::Destroyed
            ) {
                let _ = window.state::<Queries>().signal(Signal::Close);
            }
        })
        .invoke_handler(tauri::generate_handler![
            get_app_info,
            ask_llm,
            query_pr,
            cancel_query,
            query_history,
            query_detail,
            open_pr
        ])
        .run(tauri::generate_context!())
        .expect("启动桌面应用失败");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_opens_canonical_github_pull_requests() {
        assert_eq!(
            pr_url("my-org/a.b_1", 42).unwrap(),
            "https://github.com/my-org/a.b_1/pull/42"
        );
        for repo in [
            "https://other.org/owner/repo",
            "x/y/z",
            "x/..",
            "a/b#1",
            "a/b?c",
            "x/%2f",
            "x/a&b",
            "x/a\n",
            "x/",
        ] {
            assert!(pr_url(repo, 1).is_err(), "{repo}");
        }
        assert!(pr_url("a/b", 0).is_err());
        assert!(pr_url("a/b", -1).is_err());
    }
}

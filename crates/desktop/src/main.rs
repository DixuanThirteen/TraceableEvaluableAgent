mod bridge;
#[cfg(windows)]
mod windows;

use std::{sync::LazyLock, time::Instant};

use bridge::{Progress, Queries, Signal};
use serde_json::{Value, json};
use tauri::{Manager, State, WindowEvent, ipc::Channel};
use traceable_mcp_server::{GitHub, PullRequest, PullRequestPage, pr_url};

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

// Keep the form fields independent. The shared agent and its history use
// a single question with the PR reference, just like a CLI query.
fn agent_question(pr_number: i32, question: &str) -> Result<String, &'static str> {
    if pr_number < 1 {
        return Err("请选择 PR 编号。");
    }
    let question = question.trim();
    if question.is_empty() {
        return Err("请输入查询问题。");
    }
    Ok(format!("PR #{pr_number} · {question}"))
}

#[tauri::command]
async fn query_pr(
    repository: String,
    pr_number: i32,
    question: String,
    on_progress: Channel<Progress>,
    queries: State<'_, Queries>,
) -> Result<Value, String> {
    let started = Instant::now();
    let question = agent_question(pr_number, &question)?;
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

// Share the anonymous client across picker pages. Browsing does not start
// an Agent task, consume tool calls or add entries to the query history.
fn github() -> Result<&'static GitHub, &'static str> {
    static CLIENT: LazyLock<Result<GitHub, &'static str>> = LazyLock::new(GitHub::new);
    CLIENT.as_ref().map_err(|message| *message)
}

#[tauri::command]
async fn list_pull_requests(repository: String, page: i32) -> Result<PullRequestPage, String> {
    github()?.list_pull_requests(&repository, page).await
}

#[tauri::command]
async fn get_pull_request(repository: String, number: i32) -> Result<PullRequest, String> {
    github()?.get_pull_request(&repository, number).await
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
            list_pull_requests,
            get_pull_request,
            open_pr
        ])
        .run(tauri::generate_context!())
        .expect("启动桌面应用失败");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn binds_the_selected_pr_to_a_nonempty_question() {
        assert_eq!(
            agent_question(42, " 改了哪些文件？ ").unwrap(),
            "PR #42 · 改了哪些文件？"
        );
        assert!(agent_question(0, "改动？").is_err());
        assert!(agent_question(-1, "改动？").is_err());
        assert!(agent_question(42, "  \t").is_err());
        // Keep conflicting references visible to the agent's single-PR check.
        assert_eq!(agent_question(1, "查 #2").unwrap(), "PR #1 · 查 #2");
    }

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

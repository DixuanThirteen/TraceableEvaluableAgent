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
async fn ask_llm(prompt: String, thread_id: String) -> Result<Value, String> {
    bridge::chat(prompt, thread_id).await
}

#[tauri::command]
async fn chat_threads() -> Result<Value, String> {
    bridge::request(json!({"action":"threads"}), None, |_| Ok(())).await
}

#[tauri::command]
async fn chat_detail(id: String) -> Result<Value, String> {
    bridge::request(json!({"action":"conversation","id":id}), None, |_| Ok(())).await
}

// 桌面表单分开收集编号和问题，交给 Agent 时合成与命令行一致的查询文本。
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
    thread_id: Option<String>,
    on_progress: Channel<Progress>,
    queries: State<'_, Queries>,
) -> Result<Value, String> {
    let started = Instant::now();
    // 对话保留原始提问，执行记录保留包含所选 PR 编号的完整问题。
    let request = json!({
        "action":"query", "repository":repository, "thread_id":thread_id,
        "prompt":question, "question":agent_question(pr_number, &question)?
    });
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
async fn pr_tools() -> Result<Value, String> {
    bridge::request(json!({"action":"pr_tools"}), None, |_| Ok(())).await
}

#[tauri::command]
async fn query_history() -> Result<Value, String> {
    bridge::request(json!({"action":"history"}), None, |_| Ok(())).await
}

#[tauri::command]
async fn query_detail(id: String) -> Result<Value, String> {
    bridge::request(json!({"action":"show", "id":id}), None, |_| Ok(())).await
}

// 选择框跨页复用匿名客户端。浏览 PR 只消耗 GitHub 请求额度，不占用 Agent 的工具次数。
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

fn source_url(repository: &str, number: i32, comment_id: Option<u64>) -> Result<String, String> {
    // 仅从已校验的仓库和编号构造来源链接。评论 ID 限于 JavaScript 能精确表示的正整数。
    let url = pr_url(repository, number)?;
    match comment_id {
        None => Ok(url),
        Some(id @ 1..=9_007_199_254_740_991) => Ok(format!("{url}#issuecomment-{id}")),
        _ => Err("无效的评论编号。".into()),
    }
}

#[tauri::command]
fn open_pr(repository: String, number: i32, comment_id: Option<u64>) -> Result<(), String> {
    let url = source_url(&repository, number, comment_id)?;
    #[cfg(windows)]
    return windows::open(&url);
    #[cfg(not(windows))]
    {
        let _ = url;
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
            chat_threads,
            chat_detail,
            query_pr,
            cancel_query,
            pr_tools,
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
        // 保留提问中冲突的编号，交给 Agent 拦截多 PR 查询。
        assert_eq!(agent_question(1, "查 #2").unwrap(), "PR #1 · 查 #2");
    }

    #[test]
    fn only_allows_numeric_comment_anchors_on_the_selected_pr() {
        assert_eq!(
            source_url("org/repo", 12, Some(4_000_000_000)).unwrap(),
            "https://github.com/org/repo/pull/12#issuecomment-4000000000"
        );
        assert!(source_url("org/repo", 12, Some(0)).is_err());
        assert!(source_url("org/repo", 12, Some(u64::MAX)).is_err());
        assert!(source_url("org/repo#other", 12, Some(1)).is_err());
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

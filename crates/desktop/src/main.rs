#![cfg_attr(all(windows, not(debug_assertions)), windows_subsystem = "windows")]

mod bridge;
#[cfg(windows)]
mod caption;
mod credentials;
mod diagnostics;
mod github;
mod local_data;
mod models;
#[cfg(windows)]
mod windows;

use std::time::Instant;

use bridge::{Agent, Progress, Queries, Signal};
use models::{Environment, Models, Thinking};
use serde_json::{Value, json};
use tauri::{Manager, State, WindowEvent, ipc::Channel};
use traceable_mcp_server::{PullRequest, PullRequestPage, Selection, pr_url};

#[tauri::command]
#[allow(clippy::too_many_arguments)]
async fn ask_llm(
    agent: State<'_, Agent>,
    models: State<'_, Models>,
    prompt: String,
    thread_id: String,
    model_revision: String,
    thinking: Option<Thinking>,
    access: State<'_, github::Access>,
    target: Option<Selection>,
) -> Result<Value, String> {
    let config = models
        .snapshot_for(&model_revision)?
        .with_thinking(thinking)?;
    if let Some(selection) = target {
        // 在发送时重新解析可移动的引用，以本轮的实际 SHA 为准。
        let snapshot = access.client()?.resolve_selection(selection).await?;
        agent
            .chat_with_target(prompt, thread_id, config, Some(snapshot))
            .await
    } else {
        agent.chat(prompt, thread_id, config).await
    }
}

#[tauri::command]
async fn chat_threads(agent: State<'_, Agent>, keyword: Option<String>) -> Result<Value, String> {
    agent
        .read(json!({"action":"threads","keyword":keyword}))
        .await
}

#[tauri::command]
async fn selection_options(
    access: State<'_, github::Access>,
    target: Selection,
    page: i32,
) -> Result<Value, String> {
    access.client()?.selection_options(target, page).await
}

#[tauri::command]
async fn bind_repository(
    agent: State<'_, Agent>,
    access: State<'_, github::Access>,
    id: String,
    target: Selection,
) -> Result<Value, String> {
    let snapshot = access.client()?.resolve_selection(target).await?;
    agent.read(json!({"action":"change_thread","id":id,"operation":"bind","value":snapshot["repository"]})).await?;
    Ok(snapshot)
}

#[tauri::command]
async fn change_thread(
    agent: State<'_, Agent>,
    id: String,
    operation: String,
    value: Value,
) -> Result<Value, String> {
    if !matches!(
        operation.as_str(),
        "rename" | "pinned" | "archived" | "delete"
    ) {
        return Err("无效的会话操作。".into());
    }
    agent
        .read(json!({"action":"change_thread","id":id,"operation":operation,"value":value}))
        .await
}

#[tauri::command]
async fn chat_detail(agent: State<'_, Agent>, id: String) -> Result<Value, String> {
    agent.read(json!({"action":"conversation","id":id})).await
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
#[allow(clippy::too_many_arguments)]
async fn query_pr(
    repository: String,
    pr_number: Option<i32>,
    target: Option<Selection>,
    question: String,
    thread_id: Option<String>,
    parent_id: Option<String>,
    confirm_tools: Option<bool>,
    full: Option<bool>,
    model_revision: String,
    thinking: Option<Thinking>,
    on_progress: Channel<Progress>,
    queries: State<'_, Queries>,
    access: State<'_, github::Access>,
    agent: State<'_, Agent>,
    models: State<'_, Models>,
) -> Result<Value, String> {
    let started = Instant::now();
    // 发送时重新解析引用，不使用窗口缓存的 SHA。
    let (query, snapshot) = match (pr_number, target) {
        (Some(number), None) => (agent_question(number, &question)?, None),
        (None, Some(selection)) if !question.trim().is_empty() => {
            let snapshot = access
                .client()?
                .query_selection(selection, &repository)
                .await?;
            (question.trim().to_owned(), Some(snapshot))
        }
        _ => return Err("请选择一个查询对象并输入问题。".into()),
    };
    let repository = snapshot
        .as_ref()
        .and_then(|s| s["repository"].as_str())
        .unwrap_or(&repository);
    let request = json!({
        "action":"query", "repository":repository, "thread_id":thread_id, "github_token":access.token()?,
        "prompt":question, "question":query, "target":snapshot, "parent_id":parent_id,
        "interactive":true,"durable":true, "full":full.unwrap_or(false), "confirm_tools":confirm_tools.unwrap_or(false)
    });
    let config = models
        .snapshot_for(&model_revision)?
        .with_thinking(thinking)?;
    agent
        .query(request, config, &queries, started, |progress| {
            on_progress
                .send(progress)
                .map_err(|_| "无法向窗口发送进度。")
        })
        .await
}

#[tauri::command]
#[allow(clippy::too_many_arguments)]
async fn resume_query(
    resume: Value,
    thread_id: String,
    full: bool,
    model_revision: Option<String>,
    thinking: Option<Thinking>,
    on_progress: Channel<Progress>,
    queries: State<'_, Queries>,
    access: State<'_, github::Access>,
    agent: State<'_, Agent>,
    models: State<'_, Models>,
) -> Result<Value, String> {
    let started = Instant::now();
    let mut request = json!({"action":"resume","resume":resume,"thread_id":thread_id,
        "interactive":true,"full":full});
    if matches!(
        request["resume"]["decision"].as_str(),
        Some("decline" | "cancel")
    ) {
        request["interactive"] = json!(false);
        return agent.read(request).await;
    }
    request["github_token"] = json!(access.token()?);
    let config = models
        .snapshot_for(model_revision.as_deref().ok_or("请先设置模型。")?)?
        .with_thinking(thinking)?;
    agent
        .query(request, config, &queries, started, |progress| {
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
fn decide_query(
    queries: State<'_, Queries>,
    ticket: u64,
    approve: bool,
    number: Option<u64>,
    edit: Option<String>,
) -> Result<(), String> {
    queries.signal(Signal::Decide {
        edit,
        ticket,
        approve,
        number,
    })
}

#[tauri::command]
async fn pr_file_diff(
    access: State<'_, github::Access>,
    repository: String,
    number: i32,
    filename: String,
) -> Result<Value, String> {
    access
        .client()?
        .file_diff(&repository, number, &filename)
        .await
}

#[tauri::command]
async fn notifications(agent: State<'_, Agent>, mut request: Value) -> Result<Value, String> {
    if !request.is_object() {
        return Err("通知参数无效。".into());
    }
    request["action"] = json!("notifications");
    agent.read(request).await
}

#[tauri::command]
async fn tool_catalog(agent: State<'_, Agent>, full: bool) -> Result<Value, String> {
    agent
        .read(json!({"action":"tool_catalog", "full": full}))
        .await
}

#[tauri::command]
async fn query_history(agent: State<'_, Agent>, filters: Option<Value>) -> Result<Value, String> {
    agent
        .read(json!({"action":"history", "filters":filters}))
        .await
}

#[tauri::command]
async fn reconcile_receipt(agent: State<'_, Agent>, id: String) -> Result<Value, String> {
    agent.read(json!({"action":"reconcile","id":id})).await
}

#[tauri::command]
async fn query_detail(agent: State<'_, Agent>, id: String) -> Result<Value, String> {
    agent.read(json!({"action":"show", "id":id})).await
}

#[tauri::command]
async fn list_pull_requests(
    access: State<'_, github::Access>,
    repository: String,
    page: i32,
) -> Result<PullRequestPage, String> {
    access.client()?.list_pull_requests(&repository, page).await
}

#[tauri::command]
async fn get_pull_request(
    access: State<'_, github::Access>,
    repository: String,
    number: i32,
) -> Result<PullRequest, String> {
    access.client()?.get_pull_request(&repository, number).await
}

fn source_url(
    repository: &str,
    number: i32,
    comment_id: Option<u64>,
    scope: Option<&str>,
) -> Result<String, String> {
    // 仅从已校验的仓库和编号构造来源链接。评论 ID 限于 JavaScript 能精确表示的正整数。
    let url = pr_url(repository, number)?;
    let anchor = match scope.unwrap_or("discussion") {
        "discussion" => "issuecomment-",
        "reviews" => "pullrequestreview-",
        "inline" => "discussion_r",
        _ => return Err("无效的评论范围。".into()),
    };
    match comment_id {
        None => Ok(url),
        Some(id @ 1..=9_007_199_254_740_991) => Ok(format!("{url}#{anchor}{id}")),
        _ => Err("无效的评论编号。".into()),
    }
}

#[tauri::command]
fn open_pr(
    repository: String,
    number: i32,
    comment_id: Option<u64>,
    scope: Option<String>,
) -> Result<(), String> {
    let url = source_url(&repository, number, comment_id, scope.as_deref())?;
    #[cfg(windows)]
    return windows::open(&url);
    #[cfg(not(windows))]
    {
        let _ = url;
        Err("当前桌面开发版仅支持 Windows。".into())
    }
}

fn main() {
    let environment = Environment::at_startup();
    tauri::Builder::default()
        .manage(Queries::default())
        .manage(github::Access::default())
        .setup(move |app| {
            #[cfg(windows)]
            if let Some(window) = app.get_webview_window("main") {
                caption::hide_branding(&window)?;
            }
            let agent = if tauri::is_dev() {
                Agent::Development {
                    data: bridge::workspace().join("data").join("local"),
                }
            } else {
                Agent::Installed {
                    resources: app.path().resource_dir()?,
                    data: app.path().app_local_data_dir()?,
                }
            };
            app.manage(Models::new(agent.data_dir(), environment));
            let _ = agent.start_reminders();
            app.manage(agent);
            Ok(())
        })
        .on_window_event(|window, event| {
            #[cfg(windows)]
            if matches!(event, WindowEvent::CloseRequested { .. }) {
                let lock = window
                    .state::<Agent>()
                    .data_dir()
                    .join("history.sqlite3.reminders.lock");
                if let Ok(file) = std::fs::File::open(lock)
                    && matches!(file.try_lock(), Err(std::fs::TryLockError::WouldBlock))
                {
                    windows::reminder_notice();
                }
            }
            if matches!(
                event,
                WindowEvent::CloseRequested { .. } | WindowEvent::Destroyed
            ) {
                let _ = window.state::<Queries>().signal(Signal::Close);
            }
        })
        .invoke_handler(tauri::generate_handler![
            #[cfg(windows)]
            caption::sidebar_button,
            diagnostics::get_app_info,
            diagnostics::export_diagnostics,
            models::get_model_settings,
            models::save_model_profile,
            models::select_model_profile,
            models::delete_model_profile,
            models::clear_model_key,
            models::list_model_ids,
            models::check_model_connection,
            github::get_github_settings,
            github::login::open_github_token_page,
            github::login::authorize_github,
            github::login::open_github_device_page,
            github::login::cancel_github_login,
            github::save_github_token,
            github::check_github_connection,
            ask_llm,
            chat_threads,
            local_data::manage_data,
            bind_repository,
            selection_options,
            change_thread,
            chat_detail,
            query_pr,
            resume_query,
            cancel_query,
            decide_query,
            local_data::save_changelog,
            pr_file_diff,
            notifications,
            tool_catalog,
            query_history,
            query_detail,
            reconcile_receipt,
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
            source_url("org/repo", 12, Some(4_000_000_000), None).unwrap(),
            "https://github.com/org/repo/pull/12#issuecomment-4000000000"
        );
        assert_eq!(
            source_url("org/repo", 12, Some(9), Some("inline")).unwrap(),
            "https://github.com/org/repo/pull/12#discussion_r9"
        );
        assert!(source_url("org/repo", 12, Some(9), Some("other")).is_err());
        assert!(source_url("org/repo", 12, Some(0), None).is_err());
        assert!(source_url("org/repo", 12, Some(u64::MAX), None).is_err());
        assert!(source_url("org/repo#other", 12, Some(1), None).is_err());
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

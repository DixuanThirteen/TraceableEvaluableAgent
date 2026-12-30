// 桌面 PR 选择框和 MCP 工具共用公开仓库校验、HTTP 客户端和错误处理。
pub mod ci;
mod commits;
pub mod deps;
mod details;
pub mod docs;
pub mod meter;
pub mod release;
mod work_items;
pub use commits::{CommitQuery, HistoryQuery};
pub use details::{CommentQuery, FileQuery};
pub use work_items::{IssueQuery, SearchQuery};

mod selection;
pub use selection::Selection;

pub use details::VerifiedPull;
use std::time::Duration;

use reqwest::{Client, Response, StatusCode, header, redirect, retry};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

fn first_page() -> i32 {
    1
}

fn page_suffix(page: i32) -> Result<String, String> {
    match page {
        1 => Ok(String::new()),
        2..=10000 => Ok(format!("&page={page}")),
        _ => Err("页码应为 1 到 10000。".into()),
    }
}

fn metadata(page: i32, more: bool) -> Value {
    json!({"fetched_at":jiff::Timestamp::now().to_string(),
        "version":env!("CARGO_PKG_VERSION"), "page":page,
        "next_page":if more && page<10000 {Some(page+1)} else {None}})
}

// 对固定提交直接使用 SHA。可变列表保留 GitHub 返回的版本标识，不用程序版本冒充数据版本。
fn response_version(response: &Response) -> Option<String> {
    let headers = response.headers();
    headers
        .get(header::ETAG)
        .or_else(|| headers.get(header::LAST_MODIFIED))?
        .to_str()
        .ok()
        .map(str::to_owned)
}

type DateRange = (Option<jiff::Timestamp>, Option<jiff::Timestamp>);
fn date_range(since: &str, until: &str) -> Result<DateRange, String> {
    let parse = |value: &str| {
        if value.is_empty() {
            Ok(None)
        } else {
            value
                .parse::<jiff::Timestamp>()
                .map(Some)
                .map_err(|_| "请使用带时区的 ISO 8601 时间。")
        }
    };
    let range = (parse(since)?, parse(until)?);
    if let (Some(start), Some(end)) = range
        && start > end
    {
        return Err("起始时间不能晚于结束时间。".into());
    }
    Ok(range)
}

#[derive(Debug, Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct PrQuery {
    /// 已绑定的公开仓库，格式为 owner/repo。
    repository: String,
    /// PR 编号。
    #[schemars(range(min = 1, max = 2147483647))]
    pr_number: i32,
}

// 仓库名会直接拼入 API 和来源链接，两个路径段都要校验，尤其要排除 . 和 ..。
fn validate_repository(repository: &str) -> Result<(), &'static str> {
    let Some((owner, repo)) = repository.split_once('/') else {
        return Err("仓库格式应为 owner/repo。");
    };
    if !(1..=39).contains(&owner.len())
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
        return Err("GitHub 仓库名称无效。");
    }
    Ok(())
}

fn validate_pr(repository: &str, number: i32) -> Result<(), &'static str> {
    validate_repository(repository)?;
    if number < 1 {
        return Err("PR 编号必须为正整数。");
    }
    Ok(())
}

pub fn pr_url(repository: &str, number: i32) -> Result<String, &'static str> {
    validate_pr(repository, number)?;
    Ok(format!("https://github.com/{repository}/pull/{number}"))
}

#[derive(Serialize)]
pub struct PullRequestPage {
    items: Vec<PullRequest>,
    has_more: bool,
}

#[derive(Deserialize)]
struct GitHubPull {
    number: i32,
    title: String,
    state: PullState,
    merged_at: Option<String>,
}

#[derive(Clone, Copy, Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
enum PullState {
    Open,
    Closed,
    #[serde(skip_deserializing)]
    Merged,
}

impl GitHubPull {
    fn display_state(&self) -> PullState {
        // GitHub 也把已合并的 PR 标为 closed，合并时间用于区分两种关闭方式。
        match self.state {
            PullState::Closed if self.merged_at.is_some() => PullState::Merged,
            state => state,
        }
    }
}

#[derive(Deserialize, Serialize)]
#[serde(try_from = "GitHubPull")]
pub struct PullRequest {
    number: i32,
    title: String,
    state: PullState,
}

impl TryFrom<GitHubPull> for PullRequest {
    type Error = &'static str;

    fn try_from(pull: GitHubPull) -> Result<Self, Self::Error> {
        if pull.number < 1 {
            return Err("GitHub 返回的 PR 编号无效。");
        }
        let state = pull.display_state();
        Ok(Self {
            number: pull.number,
            title: pull.title,
            state,
        })
    }
}

// 仅在完成长度限制后序列化差异片段。
#[derive(Debug, Serialize, Deserialize)]
struct ChangedFile {
    filename: String,
    status: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    previous_filename: Option<String>,
    additions: u64,
    deletions: u64,
    #[serde(skip_serializing_if = "Option::is_none")]
    patch: Option<String>,
    #[serde(default)]
    patch_truncated: bool,
}

#[derive(Clone)]
pub struct GitHub {
    client: Client,
    api: String,
    authenticated: bool,
}

impl GitHub {
    pub fn new() -> Result<Self, &'static str> {
        Self::with_origin(api_origin()?)
    }

    pub fn with_token(token: &str) -> Result<Self, &'static str> {
        // 已绑定的凭据永远不发送到调试环境覆盖的地址。
        Self::build("https://api.github.com".into(), Some(token))
    }

    fn with_origin(api: String) -> Result<Self, &'static str> {
        Self::build(api, None)
    }

    fn build(api: String, token: Option<&str>) -> Result<Self, &'static str> {
        // 仓库发生迁移时交由用户重新确认。重试由 Agent 统一计入执行预算。
        let mut client = Client::builder()
            .user_agent(concat!("traceable-mcp-server/", env!("CARGO_PKG_VERSION")))
            .redirect(redirect::Policy::none())
            .retry(retry::never())
            .timeout(Duration::from_secs(20));
        if let Some(token) = token {
            if token.is_empty()
                || token.len() > 2560
                || !token.bytes().all(|b| b.is_ascii_graphic())
            {
                return Err("GitHub 令牌格式无效。");
            }
            let mut headers = header::HeaderMap::new();
            let mut value = header::HeaderValue::from_str(&format!("Bearer {token}"))
                .map_err(|_| "GitHub 令牌格式无效。")?;
            value.set_sensitive(true);
            headers.insert(header::AUTHORIZATION, value);
            client = client.default_headers(headers);
        }
        if api.starts_with("http://") {
            // 本机模拟请求绕过系统代理，确保测试数据只发往回环地址。
            client = client.no_proxy();
        }
        Ok(Self {
            client: client.build().map_err(|_| "无法初始化 GitHub 客户端。")?,
            api,
            authenticated: token.is_some(),
        })
    }

    async fn get(&self, repository: &str, suffix: &str) -> Result<Response, String> {
        self.get_resource(repository, &format!("pulls{suffix}"))
            .await
    }

    async fn get_resource(&self, repository: &str, path: &str) -> Result<Response, String> {
        self.ensure_public(repository).await?;
        self.read(&format!("repos/{repository}/{path}")).await
    }

    async fn ensure_public(&self, repository: &str) -> Result<(), String> {
        validate_repository(repository)?;
        // 授权令牌也可能有私有仓库权限。读取仓库数据及证据前先确认仓库公开。
        if self.authenticated {
            let meta: Value = self
                .read(&format!("repos/{repository}"))
                .await?
                .json()
                .await
                .map_err(|_| "无法验证仓库可见性。")?;
            if meta["visibility"] != "public" || meta["private"] != false {
                return Err("仅允许读取公开仓库。".into());
            }
        }
        Ok(())
    }

    // 检测只读取固定公开样例。返回是否存在明确的写范围缺失，不推断某仓库可写。
    pub async fn check_read(&self) -> Result<bool, String> {
        let response = self
            .read("repos/octocat/Hello-World/pulls?per_page=1")
            .await?;
        let missing = response
            .headers()
            .get("x-oauth-scopes")
            .and_then(|value| value.to_str().ok())
            .is_some_and(|scopes| {
                !scopes
                    .split(',')
                    .any(|s| matches!(s.trim(), "repo" | "public_repo"))
            });
        response
            .json::<Vec<Value>>()
            .await
            .map_err(|_| "GitHub 返回的 PR 列表无效。")?;
        Ok(missing)
    }

    async fn read(&self, path: &str) -> Result<Response, String> {
        self.read_as(path, "application/vnd.github+json").await
    }

    async fn read_as(&self, path: &str, accept: &str) -> Result<Response, String> {
        let url = format!("{}/{path}", self.api);
        use crate::meter::MeasuredRequest;
        let response = self
            .client
            .get(url)
            .header(header::ACCEPT, accept)
            .measured_send()
            .await
            .map_err(|error| {
                if error.is_timeout() {
                    "GitHub 请求超时。"
                } else {
                    "无法连接 GitHub API。"
                }
            })?;
        if response.status() != StatusCode::OK {
            let mut error = http_error(response.status(), response.headers());
            if !self.authenticated && exhausted(response.status(), response.headers()) {
                error.push_str("当前使用匿名额度，也可在设置中授权 GitHub 后重查。");
            }
            return Err(error);
        }
        Ok(response)
    }

    pub async fn list_pull_requests(
        &self,
        repository: &str,
        page: i32,
    ) -> Result<PullRequestPage, String> {
        validate_repository(repository)?;
        if page < 1 {
            return Err("页码必须为正整数。".into());
        }
        let params = format!("?state=all&sort=created&direction=desc&per_page=50&page={page}");
        let response = self.get(repository, &params).await?;
        let has_more = has_more(&response);
        let items = response
            .json()
            .await
            .map_err(|_| "GitHub PR 列表格式无效。")?;
        Ok(PullRequestPage { items, has_more })
    }

    // 选择框可按编号直达旧 PR，避免逐页加载整份列表。
    pub async fn get_pull_request(
        &self,
        repository: &str,
        number: i32,
    ) -> Result<PullRequest, String> {
        validate_pr(repository, number)?;
        let response = self.get(repository, &format!("/{number}")).await?;
        let pull: PullRequest = response
            .json()
            .await
            .map_err(|_| "GitHub PR 数据格式无效。")?;
        if pull.number != number {
            return Err("GitHub 返回的 PR 编号与查询不符。".into());
        }
        Ok(pull)
    }

    // 仅在用户展开时读取当前差异。文件名用于精确匹配，不参与 URL 拼接。
    // 预览与原任务证据分离，不写进历史，也不发送给模型。
    pub async fn file_diff(
        &self,
        repository: &str,
        number: i32,
        filename: &str,
    ) -> Result<Value, String> {
        validate_pr(repository, number)?;
        if filename.is_empty() {
            return Err("缺少文件路径。".into());
        }
        #[derive(Deserialize)]
        struct FileDiff {
            filename: String,
            patch: Option<String>,
            additions: u64,
            deletions: u64,
        }
        let files: Vec<FileDiff> = self
            .get(repository, &format!("/{number}/files?per_page=100"))
            .await?
            .json()
            .await
            .map_err(|_| "GitHub 文件差异格式无效。")?;
        let file = files
            .into_iter()
            .find(|file| file.filename == filename)
            .ok_or("当前前 100 个变更文件中没有该路径，PR 可能已更新。请重新查询。")?;
        let patch = file.patch.unwrap_or_default();
        let excerpt: String = patch.chars().take(12_000).collect();
        Ok(json!({
            "patch": excerpt, "truncated": excerpt.len() < patch.len(),
            "additions": file.additions, "deletions": file.deletions
        }))
    }
}

// 只读取下一页标记，不访问响应提供的 URL。无法解码的分页头按可能有后续页处理。
fn has_more(response: &Response) -> bool {
    response
        .headers()
        .get_all(header::LINK)
        .iter()
        .any(|value| value.to_str().map_or(true, has_next))
}

fn api_origin() -> Result<String, &'static str> {
    // 仅调试构建支持本机模拟服务，正式构建始终使用固定的 GitHub API 地址。
    #[cfg(debug_assertions)]
    if let Ok(value) = std::env::var("TRACEABLE_GITHUB_API") {
        return mock_origin(&value);
    }
    Ok("https://api.github.com".to_owned())
}

#[cfg(any(debug_assertions, test))]
fn mock_origin(value: &str) -> Result<String, &'static str> {
    let port = value
        .strip_prefix("http://127.0.0.1:")
        .and_then(|s| s.parse::<std::num::NonZeroU16>().ok())
        .ok_or("模拟服务仅支持 http://127.0.0.1:<port>。")?;
    Ok(format!("http://127.0.0.1:{port}"))
}

fn has_next(link: &str) -> bool {
    link.split([',', ';'])
        .any(|part| matches!(part.trim(), "rel=\"next\"" | "rel=next"))
}

fn reset_time(headers: &header::HeaderMap) -> Option<String> {
    let seconds = headers
        .get("x-ratelimit-reset")?
        .to_str()
        .ok()?
        .parse::<i64>()
        .ok()?;
    if seconds <= 0 {
        return None;
    }
    let reset = jiff::Timestamp::from_second(seconds).ok()?;
    let local = jiff::tz::offset(8).to_datetime(reset);
    Some(local.strftime("%Y-%m-%d %H:%M:%S").to_string())
}

fn exhausted(status: StatusCode, headers: &header::HeaderMap) -> bool {
    matches!(
        status,
        StatusCode::FORBIDDEN | StatusCode::TOO_MANY_REQUESTS
    ) && headers
        .get("x-ratelimit-remaining")
        .is_some_and(|value| value == "0")
}

fn http_error(status: StatusCode, headers: &header::HeaderMap) -> String {
    // 403 也可能是权限不足。仅使用明确的限流信号，不回显响应正文或原始头部。
    if matches!(
        status,
        StatusCode::FORBIDDEN | StatusCode::TOO_MANY_REQUESTS
    ) {
        let delay = headers
            .get(header::RETRY_AFTER)
            .and_then(|value| value.to_str().ok()?.parse::<u32>().ok())
            .filter(|seconds| *seconds > 0);
        let quota = exhausted(status, headers);
        if quota || delay.is_some() {
            let reason = if quota {
                "API 请求额度已用尽"
            } else {
                "请求触发 GitHub API 速率限制"
            };
            let retry = match (delay, reset_time(headers).filter(|_| quota)) {
                (Some(seconds), Some(time)) => {
                    format!("请至少等待 {seconds} 秒，并在 {time}（北京时间 UTC+8）后重试。")
                }
                (None, Some(time)) => format!("请在 {time}（北京时间 UTC+8）后重试。"),
                (Some(seconds), None) => format!("请至少等待 {seconds} 秒后重试。"),
                _ => "请稍后重试。".to_owned(),
            };
            return format!("GitHub HTTP {}：{reason}。{retry}", status.as_u16());
        }
    }
    let reason = match status {
        StatusCode::UNAUTHORIZED => "令牌无效或已过期，请在设置中替换或清除 GitHub 令牌。",
        StatusCode::NOT_FOUND => "公开仓库或所选对象不存在。",
        StatusCode::FORBIDDEN => "访问受限，请检查仓库是否公开或稍后重试。",
        StatusCode::TOO_MANY_REQUESTS => "请求触发 GitHub API 速率限制，请稍后重试。",
        StatusCode::UNPROCESSABLE_ENTITY => "请检查仓库、对象和查询条件。",
        _ if status.is_redirection() => "资源已迁移，请核对仓库名。",
        _ if status.is_server_error() => "GitHub 服务暂不可用。",
        _ => "无法获取仓库数据。",
    };
    format!("GitHub HTTP {}：{reason}", status.as_u16())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        io::{BufRead, BufReader, Write},
        net::TcpListener,
    };

    fn mock_api(path: &'static str, status: u16, more: bool, body: Value) -> GitHub {
        mock_sequence(vec![(path, status, more, body)])
    }

    // 在本机按顺序核对匿名请求，避免依赖外网或修改并行测试共用的环境变量。
    pub(super) fn mock_sequence(responses: Vec<(&'static str, u16, bool, Value)>) -> GitHub {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let api = format!("http://{}", listener.local_addr().unwrap());
        std::thread::spawn(move || {
            for (path, status, more, body) in responses {
                let (mut socket, _) = listener.accept().unwrap();
                let mut lines = BufReader::new(&socket).lines().map(Result::unwrap);
                assert_eq!(lines.next().unwrap(), format!("GET {path} HTTP/1.1"));
                for header in lines.take_while(|line| !line.is_empty()) {
                    assert!(!header.to_ascii_lowercase().starts_with("authorization:"));
                }
                let link = if more {
                    "Link: <https://example.org/>; rel=\"next\"\r\n"
                } else {
                    ""
                };
                write!(
                    socket,
                    "HTTP/1.1 {status} test\r\n{link}Connection: close\r\n\r\n{body}"
                )
                .unwrap();
            }
        });
        GitHub::with_origin(api).unwrap()
    }

    #[tokio::test]
    async fn manual_check_only_reads_public_pulls() {
        let path = "/repos/octocat/Hello-World/pulls?per_page=1";
        assert!(
            !mock_api(path, 200, false, json!([]))
                .check_read()
                .await
                .unwrap()
        );
        let msg = mock_api(path, 401, false, json!({"error":"secret-value"}))
            .check_read()
            .await
            .unwrap_err();
        assert!(msg.contains("401") && !msg.contains("secret-value"));
    }

    fn token_api(paths: Vec<(&'static str, Value)>, scopes: &'static str) -> GitHub {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let api = format!("http://{}", listener.local_addr().unwrap());
        std::thread::spawn(move || {
            for (path, body) in paths {
                let (mut socket, _) = listener.accept().unwrap();
                let mut lines = BufReader::new(&socket).lines().map(Result::unwrap);
                assert_eq!(lines.next().unwrap(), format!("GET {path} HTTP/1.1"));
                assert!(
                    lines
                        .by_ref()
                        .take_while(|line| !line.is_empty())
                        .any(|h| h.eq_ignore_ascii_case("authorization: bearer test-token"))
                );
                write!(
                    socket,
                    "HTTP/1.1 200 OK\r\n{scopes}Connection: close\r\n\r\n{body}"
                )
                .unwrap();
            }
        });
        GitHub::build(api, Some("test-token")).unwrap()
    }

    #[tokio::test]
    async fn confirmed_missing_scope_is_distinct_from_unverified_access() {
        for (header, missing) in [
            ("", false),
            ("X-OAuth-Scopes: read:user\r\n", true),
            ("X-OAuth-Scopes: repo\r\n", false),
        ] {
            let api = token_api(
                vec![("/repos/octocat/Hello-World/pulls?per_page=1", json!([]))],
                header,
            );
            assert_eq!(api.check_read().await.unwrap(), missing);
        }
    }

    #[tokio::test]
    async fn token_reads_only_verified_public_repositories() {
        let meta = "/repos/org/project";
        let api = token_api(
            vec![(meta, json!({"private":true,"visibility":"private"}))],
            "",
        );
        let result = api.get_pull_request("org/project", 42).await;
        assert!(result.err().unwrap().contains("仅允许读取公开仓库"));
        let api = token_api(
            vec![
                (meta, json!({"private":false,"visibility":"public"})),
                (
                    "/repos/org/project/pulls/42",
                    json!({"number":42,"state":"open","title":"ok","merged_at":null}),
                ),
            ],
            "",
        );
        assert!(api.get_pull_request("org/project", 42).await.is_ok());
        assert_eq!(
            GitHub::with_token("test-token").unwrap().api,
            "https://api.github.com"
        );
    }

    #[tokio::test]
    async fn picker_pages_all_states_and_returns_only_summary_fields() {
        let path =
            "/repos/org/project/pulls?state=all&sort=created&direction=desc&per_page=50&page=2";
        let api = mock_api(
            path,
            200,
            true,
            json!([
                {"number":8, "title":"新请求", "state":"open", "merged_at":null, "body":"long"},
                {"number":7, "title":"Closed", "state":"closed", "merged_at":null},
                {"number":6, "title":"Merged", "state":"closed", "merged_at":"2026-01-01T00:00:00Z"}
            ]),
        );
        assert!(api.list_pull_requests("org/project", 0).await.is_err());
        assert!(api.list_pull_requests("org/..", 1).await.is_err());
        let page = api.list_pull_requests("org/project", 2).await.unwrap();
        assert_eq!(
            json!(page),
            json!({"has_more":true,"items":[
                {"number":8, "title":"新请求", "state":"open"},
                {"number":7, "title":"Closed", "state":"closed"},
                {"number":6, "title":"Merged", "state":"merged"}
            ]})
        );
        let last_page = mock_api(path, 200, false, json!([]))
            .list_pull_requests("org/project", 2)
            .await
            .unwrap();
        assert_eq!(json!(last_page), json!({"has_more":false, "items":[]}));
    }

    #[tokio::test]
    async fn picker_resolves_an_old_number_and_rejects_mismatches_and_missing_prs() {
        let path = "/repos/org/project/pulls/1";
        let pull = json!({"number":1,"title":"First","state":"open"});
        let api = mock_api(path, 200, false, pull.clone());
        assert!(api.get_pull_request("org/project", -1).await.is_err());
        assert!(api.get_pull_request("org/project?x", 1).await.is_err());
        assert_eq!(
            json!(api.get_pull_request("org/project", 1).await.unwrap()),
            pull
        );
        let wrong = mock_api(
            path,
            200,
            false,
            json!({"number":2,"title":"Second","state":"open"}),
        );
        assert!(wrong.get_pull_request("org/project", 1).await.is_err());
        let missing = mock_api(path, 404, false, json!({"message":"private details"}));
        let err = missing
            .get_pull_request("org/project", 1)
            .await
            .err()
            .unwrap();
        assert!(err.contains("404") && !err.contains("private details"));
    }

    #[test]
    fn rejects_invalid_tool_arguments() {
        for value in [
            json!({"repository": "x/y", "pr_number": 1, "token": "extra"}),
            json!({"repository": "x/y", "pr_number": 2147483648_i64}),
            json!({"repository": "x/y", "pr_number": true}),
            json!({"repository": "x/y", "pr_number": "1"}),
            json!({"repository": "x/y"}),
        ] {
            assert!(serde_json::from_value::<PrQuery>(value).is_err());
        }
        assert!(validate_pr("my-org/a.b_1", 1).is_ok());
        for n in [0, -1] {
            assert!(validate_pr("my-org/a.b_1", n).is_err());
        }
        for repo in [
            "x", "x/y/z", "x/..", "x/.", "x/%2f", "x/y?", "-x/a", "x--y/a", "x/",
        ] {
            assert!(validate_pr(repo, 1).is_err(), "{repo}");
        }
    }

    #[test]
    fn recognizes_more_pages_without_following_links() {
        assert!(has_next(
            r#"<https://api.github.com/?page=2>; rel="next", <...>; rel="last""#
        ));
        assert!(!has_next(r#"<https://api.github.com/?page=1>; rel="prev""#));
    }

    #[test]
    fn maps_github_errors_without_echoing_server_data() {
        for (status, message) in [
            (StatusCode::NOT_FOUND, "不存在"),
            (StatusCode::FORBIDDEN, "访问受限"),
            (StatusCode::TOO_MANY_REQUESTS, "速率限制"),
            (StatusCode::MOVED_PERMANENTLY, "迁移"),
            (StatusCode::BAD_GATEWAY, "暂不可用"),
        ] {
            let error = http_error(status, &header::HeaderMap::new());
            assert!(error.contains(status.as_str()) && error.contains(message));
        }
    }

    #[test]
    fn reports_exhausted_quota_with_beijing_time_only_when_confirmed() {
        let mut headers = header::HeaderMap::new();
        headers.insert("x-ratelimit-remaining", "0".parse().unwrap());
        headers.insert("x-ratelimit-reset", "1704067200".parse().unwrap());
        for status in [StatusCode::FORBIDDEN, StatusCode::TOO_MANY_REQUESTS] {
            let message = http_error(status, &headers);
            assert!(message.contains("额度已用尽"));
            assert!(message.contains("2024-01-01 08:00:00（北京时间 UTC+8）"));
        }
        assert!(!http_error(StatusCode::NOT_FOUND, &headers).contains("额度"));
        headers.insert("x-ratelimit-reset", "private".parse().unwrap());
        let error = http_error(StatusCode::FORBIDDEN, &headers);
        assert!(error.contains("额度已用尽") && !error.contains("private"));
        headers.insert("x-ratelimit-remaining", "10".parse().unwrap());
        assert!(!http_error(StatusCode::FORBIDDEN, &headers).contains("额度"));
    }

    #[test]
    fn honors_retry_after_without_confusing_ordinary_permission_errors() {
        let mut headers = header::HeaderMap::new();
        headers.insert(header::RETRY_AFTER, "12".parse().unwrap());
        for status in [StatusCode::FORBIDDEN, StatusCode::TOO_MANY_REQUESTS] {
            let message = http_error(status, &headers);
            assert!(message.contains("速率限制") && message.contains("等待 12 秒"));
        }
        assert!(!http_error(StatusCode::UNAUTHORIZED, &headers).contains("等待"));
        headers.insert("x-ratelimit-remaining", "0".parse().unwrap());
        headers.insert("x-ratelimit-reset", "1704067200".parse().unwrap());
        let both = http_error(StatusCode::FORBIDDEN, &headers);
        assert!(both.contains("等待 12 秒") && both.contains("2024-01-01 08:00:00"));
        headers.clear();
        for bad in ["-1", "private", "0"] {
            headers.insert(header::RETRY_AFTER, bad.parse().unwrap());
            assert!(http_error(StatusCode::FORBIDDEN, &headers).contains("访问受限"));
        }
    }

    #[test]
    fn mock_origin_only_accepts_loopback_with_port() {
        assert!(mock_origin("http://127.0.0.1:8080").is_ok());
        for value in [
            "http://127.0.0.1:0",
            "http://127.0.0.1:8000@other.example",
            "http://127.0.0.1:8080/path",
            "https://example.com",
        ] {
            assert!(mock_origin(value).is_err());
        }
    }
}

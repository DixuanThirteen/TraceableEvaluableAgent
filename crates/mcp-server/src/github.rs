use std::time::Duration;

use reqwest::{Client, StatusCode, header, redirect, retry};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

#[derive(Debug, Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct PrQuery {
    /// 已绑定的公开仓库，格式为 owner/repo。
    repository: String,
    /// PR 编号。
    #[schemars(range(min = 1, max = 2147483647))]
    pr_number: i32,
}

impl PrQuery {
    fn validate(&self) -> Result<(), &'static str> {
        if self.pr_number < 1 {
            return Err("PR 编号必须为正整数。");
        }
        let Some((owner, repo)) = self.repository.split_once('/') else {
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
}

#[derive(Debug, Serialize, Deserialize)]
struct ChangedFile {
    filename: String,
    status: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    previous_filename: Option<String>,
}

#[derive(Clone)]
pub struct GitHub {
    client: Client,
    api: String,
}

impl GitHub {
    pub fn new() -> Result<Self, &'static str> {
        let mut client = Client::builder()
            .user_agent(concat!("traceable-mcp-server/", env!("CARGO_PKG_VERSION")))
            .redirect(redirect::Policy::none())
            .retry(retry::never())
            .timeout(Duration::from_secs(20));
        let api = api_origin()?;
        if api.starts_with("http://") {
            // Test requests must never leave loopback via a configured proxy.
            client = client.no_proxy();
        }
        Ok(Self {
            client: client.build().map_err(|_| "无法初始化 GitHub 客户端。")?,
            api,
        })
    }

    pub async fn files(&self, query: PrQuery) -> Result<Value, String> {
        query.validate()?;
        let PrQuery {
            repository,
            pr_number,
        } = query;
        let url = format!(
            "{}/repos/{repository}/pulls/{pr_number}/files?per_page=100",
            self.api
        );
        let response = self
            .client
            .get(url)
            .header(header::ACCEPT, "application/vnd.github+json")
            .send()
            .await
            .map_err(|error| {
                if error.is_timeout() {
                    "GitHub 请求超时。"
                } else {
                    "无法连接 GitHub API。"
                }
            })?;
        if response.status() != StatusCode::OK {
            return Err(http_error(response.status()));
        }
        let incomplete = response
            .headers()
            .get_all(header::LINK)
            .iter()
            .any(|value| value.to_str().map_or(true, has_next));
        let files: Vec<ChangedFile> = response
            .json()
            .await
            .map_err(|_| "GitHub 文件列表格式无效。")?;
        Ok(json!({
            "repository": repository,
            "pr_number": pr_number,
            "source_url": format!("https://github.com/{repository}/pull/{pr_number}"),
            "incomplete": incomplete,
            "files": files
        }))
    }
}

fn api_origin() -> Result<String, &'static str> {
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

fn http_error(status: StatusCode) -> String {
    let reason = match status {
        StatusCode::NOT_FOUND => "公开仓库或 PR 不存在。",
        StatusCode::FORBIDDEN | StatusCode::TOO_MANY_REQUESTS => {
            "访问受限或已达到 GitHub API 速率限制。"
        }
        StatusCode::UNPROCESSABLE_ENTITY => "请检查仓库名和 PR 编号。",
        _ if status.is_redirection() => "资源已迁移，请核对仓库名。",
        _ if status.is_server_error() => "GitHub 服务暂不可用。",
        _ => "无法获取 PR 文件列表。",
    };
    format!("GitHub HTTP {}：{reason}", status.as_u16())
}

#[cfg(test)]
mod tests {
    use super::*;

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
        let mut query = PrQuery {
            repository: "my-org/a.b_1".into(),
            pr_number: 1,
        };
        assert!(query.validate().is_ok());
        for n in [0, -1] {
            query.pr_number = n;
            assert!(query.validate().is_err());
        }
        query.pr_number = 1;
        for repo in [
            "x", "x/y/z", "x/..", "x/.", "x/%2f", "x/y?", "-x/a", "x--y/a", "x/",
        ] {
            query.repository = repo.into();
            assert!(query.validate().is_err(), "{repo}");
        }
    }

    #[test]
    fn exposes_only_file_metadata_and_preserves_renames() {
        let raw = json!([
            {"filename": "新.md", "status": "renamed", "previous_filename": "旧.md", "patch": "..."},
            {"filename": "src/main.rs", "status": "modified", "additions": 5}
        ]);
        let files = serde_json::from_value::<Vec<ChangedFile>>(raw).unwrap();
        assert_eq!(
            json!(files),
            json!([
                {"filename": "新.md", "status": "renamed", "previous_filename": "旧.md"},
                {"filename": "src/main.rs", "status": "modified"}
            ])
        );
        assert!(serde_json::from_value::<ChangedFile>(json!({"status": "added"})).is_err());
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
            let error = http_error(status);
            assert!(error.contains(status.as_str()) && error.contains(message));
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

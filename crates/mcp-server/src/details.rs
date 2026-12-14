// 将 GitHub 的 PR 概况和主讨论区响应转换为带来源、可判断完整性的工具结果。
use std::num::NonZeroU64;

use serde::Deserialize;
use serde_json::{Value, json};

use super::{GitHub, GitHubPull, PrQuery, has_more, pr_url};

const DESCRIPTION_LIMIT: usize = 6_000;
const COMMENT_COUNT: usize = 50;
const COMMENT_LIMIT: usize = 1_500;
const DISCUSSION_LIMIT: usize = 14_000;

#[derive(Deserialize)]
struct User {
    login: String,
}

fn author(user: Option<User>) -> String {
    // 账号删除后作者可能为空，保留正文并用 ghost 标记缺失的署名。
    user.map_or_else(|| "ghost".to_owned(), |user| user.login)
}

#[derive(Deserialize)]
struct Repository {
    full_name: String,
}

#[derive(Deserialize)]
struct Branch {
    #[serde(rename = "ref")]
    name: String,
    repo: Option<Repository>,
}

#[derive(Deserialize)]
struct Overview {
    #[serde(flatten)]
    pull: GitHubPull,
    body: Option<String>,
    user: Option<User>,
    #[serde(default)]
    draft: bool,
    head: Branch,
    base: Branch,
    created_at: String,
    updated_at: String,
    merged_by: Option<User>,
    commits: u64,
    changed_files: u64,
    additions: u64,
    deletions: u64,
    comments: u64,
}

// 单独查询评论时，只解析确认 PR 身份和判断评论完整性所需的字段。
#[derive(Deserialize)]
struct PullIdentity {
    number: i32,
    comments: Option<u64>,
}

// 仅在概况响应通过仓库与编号校验后创建，外部调用方无法直接构造。
pub struct VerifiedPull {
    repository: String,
    number: i32,
    comments: u64,
}

#[derive(Deserialize)]
struct Comment {
    id: NonZeroU64,
    user: Option<User>,
    body: Option<String>,
    created_at: String,
    updated_at: String,
}

fn limit_text(body: Option<String>, limit: usize) -> (String, bool) {
    // 按 Unicode 字符计数，截断时使用对应的 UTF-8 字节边界。
    let mut text = body.unwrap_or_default();
    if let Some((index, _)) = text.char_indices().nth(limit) {
        text.truncate(index);
        return (text, true);
    }
    (text, false)
}

impl GitHub {
    pub async fn overview(&self, query: PrQuery) -> Result<(Value, VerifiedPull), String> {
        let PrQuery {
            repository,
            pr_number,
        } = query;
        let source_url = pr_url(&repository, pr_number)?;
        let data: Overview = self
            .get(&repository, &format!("/{pr_number}"))
            .await?
            .json()
            .await
            .map_err(|_| "GitHub PR 概况格式无效。")?;
        // 跨仓库 PR 绑定目标仓库。源仓库可能已被删除，保留其空值。
        let base_repo = data
            .base
            .repo
            .map_or_else(|| repository.clone(), |repo| repo.full_name);
        if data.pull.number != pr_number || !base_repo.eq_ignore_ascii_case(&repository) {
            return Err("GitHub 返回的 PR 与查询不符。".into());
        }
        let (body, incomplete) = limit_text(data.body, DESCRIPTION_LIMIT);
        let result = json!({
            "repository": repository,
            "pr_number": pr_number,
            "source_url": source_url,
            "incomplete": incomplete,
            "overview": {
                "title": data.pull.title,
                "body": body,
                "author": author(data.user),
                "state": data.pull.display_state(),
                "draft": data.draft,
                "head_ref": data.head.name,
                "head_repo": data.head.repo.map(|repo| repo.full_name),
                "base_ref": data.base.name,
                "base_repo": base_repo,
                "created_at": data.created_at,
                "updated_at": data.updated_at,
                "merged_at": data.pull.merged_at,
                "merged_by": data.merged_by.map(|user| user.login),
                "commits": data.commits,
                "changed_files": data.changed_files,
                "additions": data.additions,
                "deletions": data.deletions,
                "comments": data.comments
            }
        });
        Ok((
            result,
            VerifiedPull {
                repository,
                number: pr_number,
                comments: data.comments,
            },
        ))
    }

    pub async fn comments(
        &self,
        query: PrQuery,
        verified: Option<VerifiedPull>,
    ) -> Result<Value, String> {
        let PrQuery {
            repository,
            pr_number,
        } = query;
        let source_url = pr_url(&repository, pr_number)?;
        // 评论接口同样接受普通 Issue 编号。只有同仓库、同编号的概况才能代替 PR 核验。
        let expected_count = match verified {
            Some(pull) if pull.repository == repository && pull.number == pr_number => {
                Some(pull.comments)
            }
            _ => {
                let pull: PullIdentity = self
                    .get(&repository, &format!("/{pr_number}"))
                    .await?
                    .json()
                    .await
                    .map_err(|_| "GitHub PR 数据格式无效。")?;
                if pull.number != pr_number {
                    return Err("GitHub 返回的 PR 编号与查询不符。".into());
                }
                pull.comments
            }
        };
        let path = format!("issues/{pr_number}/comments?per_page={COMMENT_COUNT}");
        let response = self.get_resource(&repository, &path).await?;
        let mut incomplete = has_more(&response);
        let entries: Vec<Comment> = response
            .json()
            .await
            .map_err(|_| "GitHub PR 评论格式无效。")?;
        let mut comments = Vec::new();
        let mut remaining = DISCUSSION_LIMIT;
        for entry in entries {
            if comments.len() == COMMENT_COUNT || remaining == 0 {
                incomplete = true;
                break;
            }
            // 同时限制单条和总正文长度，避免一条长评论耗尽全部字符预算。
            let (body, clipped) = limit_text(entry.body, COMMENT_LIMIT.min(remaining));
            remaining -= body.chars().count();
            incomplete |= clipped;
            comments.push(json!({
                "id": entry.id,
                "author": author(entry.user),
                "body": body,
                "created_at": entry.created_at,
                "updated_at": entry.updated_at,
                "source_url": format!("{source_url}#issuecomment-{}", entry.id)
            }));
        }
        // 两次请求之间评论可能变化，返回数量偏少时也提示用户结果可能不完整。
        incomplete |= expected_count.is_some_and(|count| count > comments.len() as u64);
        Ok(json!({
            "repository": repository,
            "pr_number": pr_number,
            "source_url": source_url,
            "incomplete": incomplete,
            "comments": comments
        }))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tests::mock_sequence;

    const PULL: &str = "/repos/org/project/pulls/42";
    const COMMENTS: &str = "/repos/org/project/issues/42/comments?per_page=50";

    fn query() -> PrQuery {
        PrQuery {
            repository: "org/project".into(),
            pr_number: 42,
        }
    }

    fn overview() -> Value {
        json!({
            "number":42, "title":"修复边界", "body":null, "user":null, "state":"closed",
            "draft":false, "head":{"ref":"fix","repo":null},
            "base":{"ref":"main","repo":{"full_name":"Org/Project"}},
            "created_at":"2026-02-01", "updated_at":"2026-02-02",
            "merged_at":"2026-02-02", "merged_by":{"login":"maintainer"},
            "commits":2, "changed_files":3, "additions":8, "deletions":4, "comments":1,
            "html_url":"https://invalid.example/"
        })
    }

    #[tokio::test]
    async fn overview_returns_metadata_for_a_deleted_fork_and_author() {
        let github = mock_sequence(vec![(PULL, 200, false, overview())]);
        let (result, _) = github.overview(query()).await.unwrap();
        assert_eq!(
            result,
            json!({
                "repository":"org/project", "pr_number":42,
                "source_url":"https://github.com/org/project/pull/42", "incomplete":false,
                "overview":{
                    "title":"修复边界", "body":"", "author":"ghost", "state":"merged", "draft":false,
                    "head_ref":"fix", "head_repo":null, "base_ref":"main", "base_repo":"Org/Project",
                    "created_at":"2026-02-01", "updated_at":"2026-02-02",
                    "merged_at":"2026-02-02", "merged_by":"maintainer",
                    "commits":2, "changed_files":3, "additions":8, "deletions":4, "comments":1
                }
            })
        );
    }

    #[tokio::test]
    async fn overview_limits_unicode_text_and_checks_the_base_repository() {
        let mut pull = overview();
        pull["body"] = json!("中文".repeat(3001));
        pull["merged_at"] = Value::Null;
        pull["merged_by"] = Value::Null;
        let github = mock_sequence(vec![(PULL, 200, false, pull.clone())]);
        let (result, _) = github.overview(query()).await.unwrap();
        assert_eq!(result["incomplete"], true);
        assert_eq!(result["overview"]["body"], "中文".repeat(3000));
        assert_eq!(result["overview"]["state"], "closed");
        assert!(result["overview"]["merged_by"].is_null());
        pull["base"]["repo"]["full_name"] = json!("other/repo");
        let github = mock_sequence(vec![(PULL, 200, false, pull)]);
        assert!(github.overview(query()).await.is_err());
    }

    fn comment(id: u64, body: Value) -> Value {
        json!({
            "id":id, "user":{"login":"alice"}, "body":body,
            "created_at":"2026-02-01", "updated_at":"2026-02-02",
            "html_url":"https://invalid.example/"
        })
    }

    fn discussion(count: u64, more: bool, comments: Vec<Value>) -> GitHub {
        mock_sequence(vec![
            (PULL, 200, false, json!({"number":42,"comments":count})),
            (COMMENTS, 200, more, json!(comments)),
        ])
    }

    #[tokio::test]
    async fn verified_overview_skips_only_the_matching_confirmation_request() {
        // 模拟服务只接受两次请求，重复读取概况会导致第二个路径断言失败。
        let github = mock_sequence(vec![
            (PULL, 200, false, overview()),
            (COMMENTS, 200, false, json!([comment(7, json!("实时评论"))])),
        ]);
        let (_, verified) = github.overview(query()).await.unwrap();
        let result = github.comments(query(), Some(verified)).await.unwrap();
        assert_eq!(result["comments"][0]["body"], "实时评论");
        assert_eq!(result["incomplete"], false);

        for (repository, number, path) in [
            ("org/other", 42, "/repos/org/other/pulls/42"),
            ("org/project", 99, "/repos/org/project/pulls/99"),
        ] {
            let github = mock_sequence(vec![
                (PULL, 200, false, overview()),
                (path, 404, false, json!({})),
            ]);
            let (_, verified) = github.overview(query()).await.unwrap();
            let other = PrQuery {
                repository: repository.to_string(),
                pr_number: number,
            };
            let error = github.comments(other, Some(verified)).await.unwrap_err();
            assert!(error.contains("404"));
        }
    }

    #[tokio::test]
    async fn comments_use_only_main_discussion_and_canonical_sources() {
        let mut deleted = comment(1, Value::Null);
        deleted["user"] = Value::Null;
        let github = discussion(2, false, vec![deleted, comment(2, json!("合并前再测一次"))]);
        let result = github.comments(query(), None).await.unwrap();
        assert_eq!(result["incomplete"], false);
        assert_eq!(result["comments"][0]["author"], "ghost");
        assert_eq!(result["comments"][0]["body"], "");
        assert_eq!(
            result["comments"][1],
            json!({
                "id":2,"author":"alice","body":"合并前再测一次",
                "created_at":"2026-02-01","updated_at":"2026-02-02",
                "source_url":"https://github.com/org/project/pull/42#issuecomment-2"
            })
        );
        let empty = discussion(0, false, vec![])
            .comments(query(), None)
            .await
            .unwrap();
        assert_eq!(empty["incomplete"], false);
        assert_eq!(empty["comments"], json!([]));
    }

    #[tokio::test]
    async fn comments_enforce_per_comment_total_page_and_count_limits() {
        let entries = (1..=11)
            .map(|id| comment(id, json!("评".repeat(1501))))
            .collect();
        let result = discussion(11, false, entries)
            .comments(query(), None)
            .await
            .unwrap();
        assert_eq!(result["incomplete"], true);
        let comments = result["comments"].as_array().unwrap();
        assert_eq!(comments.len(), 10);
        assert_eq!(comments[0]["body"], "评".repeat(1500));
        assert_eq!(comments[9]["body"], "评".repeat(500));
        let entries = (1..=51).map(|id| comment(id, json!("ok"))).collect();
        let result = discussion(51, false, entries)
            .comments(query(), None)
            .await
            .unwrap();
        assert_eq!(result["incomplete"], true);
        assert_eq!(result["comments"].as_array().unwrap().len(), 50);
        for (count, more) in [(1, true), (2, false)] {
            let api = discussion(count, more, vec![comment(1, json!("ok"))]);
            assert_eq!(
                api.comments(query(), None).await.unwrap()["incomplete"],
                true
            );
        }
    }

    #[tokio::test]
    async fn ordinary_issues_and_unrelated_pr_numbers_are_rejected() {
        let github = mock_sequence(vec![(PULL, 404, false, json!({"message":"private"}))]);
        let error = github.comments(query(), None).await.unwrap_err();
        assert!(error.contains("404") && !error.contains("private"));
        let github = mock_sequence(vec![(PULL, 200, false, json!({"number":43}))]);
        assert!(
            github
                .comments(query(), None)
                .await
                .unwrap_err()
                .contains("编号")
        );
    }
}

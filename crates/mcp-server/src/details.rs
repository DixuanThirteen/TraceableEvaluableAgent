// 将 GitHub 的 PR 概况、文件和讨论响应转换为带来源、可判断完整性的工具结果。
use std::{
    collections::{BTreeMap, BTreeSet},
    num::NonZeroU64,
};

use serde::Deserialize;
use serde_json::{Value, json};

use super::{
    ChangedFile, GitHub, GitHubPull, PrQuery, first_page, has_more, metadata, page_suffix, pr_url,
    selection::sha,
};

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct FileQuery {
    repository: String,
    #[schemars(range(min = 1, max = 2147483647))]
    pr_number: i32,
    #[serde(default = "first_page")]
    #[schemars(range(min = 1, max = 30))]
    page: i32,
}

#[derive(Default, Copy, Clone, Deserialize, serde::Serialize, schemars::JsonSchema, PartialEq)]
#[serde(rename_all = "lowercase")]
#[schemars(inline)]
pub(super) enum Scope {
    #[default]
    Discussion,
    Reviews,
    Inline,
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct CommentQuery {
    repository: String,
    #[schemars(range(min = 1, max = 2147483647))]
    pr_number: i32,
    #[serde(default)]
    scope: Scope,
    #[serde(default = "first_page")]
    #[schemars(range(min = 1, max = 10000))]
    page: i32,
}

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
    sha: Value,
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
    created_at: Option<String>,
    updated_at: Option<String>,
    submitted_at: Option<String>,
    path: Option<String>,
    line: Option<u64>,
    original_line: Option<u64>,
    state: Option<String>,
}

pub(super) async fn discussion(
    response: reqwest::Response,
    scope: Scope,
    source: &str,
) -> Result<(Vec<Value>, bool), String> {
    let entries: Vec<Comment> = response.json().await.map_err(|_| "GitHub 评论格式无效。")?;
    let mut comments = Vec::new();
    let mut remaining = DISCUSSION_LIMIT;
    let mut incomplete = entries.len() > COMMENT_COUNT;
    let mut ids = BTreeSet::new();
    for entry in entries.into_iter().take(COMMENT_COUNT) {
        if !ids.insert(entry.id) {
            return Err("GitHub 返回重复的评论编号。".into());
        }

        let anchor = match scope {
            Scope::Discussion => "issuecomment-",
            Scope::Reviews => "pullrequestreview-",
            Scope::Inline => "discussion_r",
        };
        // 待提交的评审对其他人不可见，不能当作公开评审结论。
        if scope == Scope::Reviews && entry.state.as_deref() == Some("PENDING") {
            incomplete = true;
            continue;
        }
        // 正文达到上限后仍保留其余评论的作者、原文链接、评审状态和行号。
        let (body, clipped) = limit_text(entry.body, COMMENT_LIMIT.min(remaining));
        remaining -= body.chars().count();
        incomplete |= clipped;
        let created = entry
            .created_at
            .or(entry.submitted_at)
            .ok_or("评论缺少时间。")?;
        let mut row = json!({
            "id":entry.id, "author":author(entry.user),"body":body,"scope":scope,
            "created_at":created,"updated_at":entry.updated_at.as_ref().unwrap_or(&created),
            "source_url":format!("{source}#{anchor}{}",entry.id)
        });
        if clipped {
            row["body_truncated"] = json!(true);
        }
        match scope {
            Scope::Reviews => row["state"] = json!(entry.state.ok_or("评审缺少状态。")?),
            Scope::Inline => {
                row["path"] = json!(entry.path.ok_or("行内讨论缺少文件路径。")?);
                row["line"] = json!(entry.line);
                row["original_line"] = json!(entry.original_line);
            }
            _ => {}
        }
        comments.push(row);
    }
    Ok((comments, incomplete))
}

pub(super) fn limit_text(body: Option<String>, limit: usize) -> (String, bool) {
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
        let mut meta = metadata(1, false);
        meta["data_version"] =
            json!({"head":data.head.sha,"base":data.base.sha,"updated_at":data.updated_at});
        let result = json!({
            "repository": repository,
            "pr_number": pr_number,
            "source_url": source_url,
            "incomplete": incomplete,
            "meta":meta,
            "overview": {
                "title": data.pull.title,
                "body": body,
                "author": author(data.user),
                "state": data.pull.display_state(),
                "draft": data.draft,
                "head_ref": data.head.name,
                "head_sha":sha(&data.head.sha)?,
                "base_sha":sha(&data.base.sha)?,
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

    pub async fn files(&self, query: FileQuery) -> Result<Value, String> {
        let FileQuery {
            repository,
            pr_number,
            page,
        } = query;
        let source_url = pr_url(&repository, pr_number)?;
        if page > 30 {
            return Err("GitHub 最多提供 3000 个变更文件。".into());
        }
        let response = self
            .get(
                &repository,
                &format!("/{pr_number}/files?per_page=100{}", page_suffix(page)?),
            )
            .await?;
        let more = has_more(&response);
        let version = super::response_version(&response);
        let mut files: Vec<ChangedFile> = response
            .json()
            .await
            .map_err(|_| "GitHub 文件列表格式无效。")?;
        let mut incomplete = more || page > 1 || files.len() > 100;
        files.truncate(100);
        let mut budget = 12000;
        let mut directories = BTreeMap::new();
        let mut names = BTreeSet::new();
        for file in &mut files {
            if file.filename.is_empty()
                || !names.insert(&file.filename)
                || (file.status == "renamed"
                    && file.previous_filename.as_deref().is_none_or(str::is_empty))
            {
                return Err("GitHub 变更路径无效。".into());
            }
            let dir = file.filename.rsplit_once('/').map_or(".", |(dir, _)| dir);
            *directories.entry(dir).or_insert(0usize) += 1;
            if let Some(patch) = file.patch.take() {
                let (excerpt, clipped) = limit_text(Some(patch), budget.min(800));
                budget -= excerpt.chars().count();
                file.patch = Some(excerpt);
                file.patch_truncated = clipped;
                incomplete |= clipped;
            }
        }
        let mut meta = metadata(page, more && page < 30);
        meta["data_version"] = json!(version);
        meta["directories"] = json!(directories);
        Ok(
            json!({"repository":repository,"pr_number":pr_number,"source_url":source_url,
            "meta":meta,"incomplete":incomplete,"files":files}),
        )
    }

    pub async fn comments(
        &self,
        query: CommentQuery,
        verified: Option<VerifiedPull>,
    ) -> Result<Value, String> {
        let CommentQuery {
            repository,
            pr_number,
            scope,
            page,
        } = query;
        let suffix = page_suffix(page)?;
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
        let resource = match scope {
            Scope::Discussion => format!("issues/{pr_number}/comments"),
            Scope::Inline => format!("pulls/{pr_number}/comments"),
            Scope::Reviews => format!("pulls/{pr_number}/reviews"),
        };
        let response = self
            .get_resource(
                &repository,
                &format!("{resource}?per_page={COMMENT_COUNT}{suffix}"),
            )
            .await?;
        let more = has_more(&response);
        let version = super::response_version(&response);
        let (comments, clipped) = discussion(response, scope, &source_url).await?;
        let incomplete = more
            || page > 1
            || clipped
            || (scope == Scope::Discussion
                && expected_count.is_some_and(|count| count > comments.len() as u64));
        let mut meta = metadata(page, more);
        meta["data_version"] = json!(version);
        meta["scope"] = json!(scope);
        Ok(
            json!({"repository":repository,"pr_number":pr_number,"source_url":source_url,
            "meta":meta,"incomplete":incomplete,"comments":comments}),
        )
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

    fn comment_query() -> CommentQuery {
        CommentQuery {
            repository: "org/project".into(),
            pr_number: 42,
            scope: Scope::Discussion,
            page: 1,
        }
    }

    fn overview() -> Value {
        json!({
            "number":42, "title":"修复边界", "body":null, "user":null, "state":"closed",
            "draft":false, "head":{"sha":"a".repeat(40),"ref":"fix","repo":null},
            "base":{"sha":"b".repeat(40),"ref":"main","repo":{"full_name":"Org/Project"}},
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
                "meta":result["meta"], "repository":"org/project", "pr_number":42,
                "source_url":"https://github.com/org/project/pull/42", "incomplete":false,
                "overview":{
                    "title":"修复边界", "body":"", "author":"ghost", "state":"merged", "draft":false,
                    "head_sha":"a".repeat(40),"base_sha":"b".repeat(40),"head_ref":"fix", "head_repo":null, "base_ref":"main", "base_repo":"Org/Project",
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
        let result = github
            .comments(comment_query(), Some(verified))
            .await
            .unwrap();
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
            let other = CommentQuery {
                scope: Scope::Discussion,
                page: 1,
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
        let result = github.comments(comment_query(), None).await.unwrap();
        assert_eq!(result["incomplete"], false);
        assert_eq!(result["comments"][0]["author"], "ghost");
        assert_eq!(result["comments"][0]["body"], "");
        assert_eq!(
            result["comments"][1],
            json!({
                "scope":"discussion","id":2,"author":"alice","body":"合并前再测一次",
                "created_at":"2026-02-01","updated_at":"2026-02-02",
                "source_url":"https://github.com/org/project/pull/42#issuecomment-2"
            })
        );
        let empty = discussion(0, false, vec![])
            .comments(comment_query(), None)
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
            .comments(comment_query(), None)
            .await
            .unwrap();
        assert_eq!(result["incomplete"], true);
        let comments = result["comments"].as_array().unwrap();
        assert_eq!(comments.len(), 11);
        assert_eq!(comments[10]["body"], "");
        assert_eq!(comments[10]["body_truncated"], true);
        assert_eq!(comments[0]["body"], "评".repeat(1500));
        assert_eq!(comments[9]["body"], "评".repeat(500));
        let entries = (1..=51).map(|id| comment(id, json!("ok"))).collect();
        let result = discussion(51, false, entries)
            .comments(comment_query(), None)
            .await
            .unwrap();
        assert_eq!(result["incomplete"], true);
        assert_eq!(result["comments"].as_array().unwrap().len(), 50);
        for (count, more) in [(1, true), (2, false)] {
            let api = discussion(count, more, vec![comment(1, json!("ok"))]);
            assert_eq!(
                api.comments(comment_query(), None).await.unwrap()["incomplete"],
                true
            );
        }
    }

    #[tokio::test]
    async fn file_evidence_limits_total_patch_and_counts_each_destination_once() {
        let entries: Vec<_> = (0..16)
            .map(|i| {
                json!({
                    "filename":format!("new/{i}"),"previous_filename":format!("old/{i}"),
                    "status":"renamed","additions":1,"deletions":2,"patch":"行".repeat(801)
                })
            })
            .collect();
        let api = mock_sequence(vec![(
            "/repos/org/project/pulls/42/files?per_page=100&page=2",
            200,
            false,
            json!(entries),
        )]);
        let result = api
            .files(FileQuery {
                repository: "org/project".into(),
                pr_number: 42,
                page: 2,
            })
            .await
            .unwrap();
        assert_eq!(result["meta"]["directories"], json!({"new":16}));
        assert_eq!(result["files"][0]["previous_filename"], "old/0");
        assert_eq!(result["files"][14]["patch"], "行".repeat(800));
        assert_eq!(result["files"][15]["patch"], "");
        assert_eq!(result["files"][15]["patch_truncated"], true);
        assert_eq!(result["incomplete"], true);
    }

    #[tokio::test]
    async fn pending_reviews_are_not_public_evidence() {
        let api = mock_sequence(vec![
            (PULL, 200, false, json!({"number":42})),
            (
                "/repos/org/project/pulls/42/reviews?per_page=50",
                200,
                false,
                json!([{"id":1,"state":"PENDING","body":"private draft"}]),
            ),
        ]);
        let result = api
            .comments(
                CommentQuery {
                    scope: Scope::Reviews,
                    ..comment_query()
                },
                None,
            )
            .await
            .unwrap();
        assert_eq!(result["comments"], json!([]));
        assert_eq!(result["incomplete"], true);
    }

    #[tokio::test]
    async fn ordinary_issues_and_unrelated_pr_numbers_are_rejected() {
        let github = mock_sequence(vec![(PULL, 404, false, json!({"message":"private"}))]);
        let error = github.comments(comment_query(), None).await.unwrap_err();
        assert!(error.contains("404") && !error.contains("private"));
        let github = mock_sequence(vec![(PULL, 200, false, json!({"number":43}))]);
        assert!(
            github
                .comments(comment_query(), None)
                .await
                .unwrap_err()
                .contains("编号")
        );
    }
}

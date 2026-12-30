//! Public repository releases. Only the four declared operations cross the MCP boundary.
use super::*;
use crate::ci::{Approval, rerun::live};
mod changes;
#[cfg(test)]
mod tests;
pub use changes::{RangeQuery, draft};

const INVALID: &str = "GitHub 发布数据与请求不符。";
const UNKNOWN: &str = "发布结果不明，请核对远端版本，禁止自动重试。";
const PAGE: usize = 10;

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct ListQuery {
    repository: String,
    #[serde(default)]
    #[schemars(length(max = 128))]
    tag: String,
    #[serde(default = "first_page")]
    #[schemars(range(min = 1, max = 10000))]
    page: i32,
}

// Field order must match Python canonical JSON for the single-use approval.
#[derive(Deserialize, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct CreateQuery {
    #[schemars(length(min = 1, max = 32000))]
    body: String,
    create_tag: bool,
    repository: String,
    #[schemars(length(min = 1, max = 128))]
    tag: String,
    #[schemars(regex(pattern = "^[a-f0-9]{40}$"))]
    target_sha: String,
    #[schemars(length(min = 1, max = 200))]
    title: String,
    #[schemars(regex(pattern = "^(draft|prerelease|published)$"))]
    visibility: String,
}

fn valid_sha(s: &str) -> bool {
    s.len() == 40
        && s.bytes()
            .all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase())
}

fn tag_path(tag: &str) -> Result<String, String> {
    if tag.is_empty()
        || tag.chars().count() > 128
        || tag.starts_with('-')
        || tag.ends_with('.')
        || tag.contains("..")
        || tag.contains("@{")
        || tag == "@"
        || tag
            .split('/')
            .any(|p| p.is_empty() || p.starts_with('.') || p.ends_with(".lock"))
        || tag
            .chars()
            .any(|c| c.is_whitespace() || c.is_control() || "~^:?*[\\".contains(c))
    {
        return Err("标签名称无效。".into());
    }
    Ok(form_urlencoded::byte_serialize(tag.as_bytes())
        .collect::<String>()
        .replace("%2F", "/")
        .replace("%7E", "~"))
}

fn id(item: &Value) -> Result<u64, String> {
    item["id"]
        .as_u64()
        .filter(|n| (1..=9007199254740991).contains(n))
        .ok_or(INVALID.into())
}

fn release_url_matches(url: &str, repo: &str, tag: &str, draft: bool) -> bool {
    let prefix = format!("https://github.com/{repo}/releases/tag/");
    let Some((base, suffix)) = url.split_at_checked(prefix.len()) else {
        return false;
    };
    if !base.eq_ignore_ascii_case(&prefix) || suffix.contains(['?', '#']) {
        return false;
    }
    if draft
        && suffix.strip_prefix("untagged-").is_some_and(|id| {
            !id.is_empty() && id.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-')
        })
    {
        return true;
    }
    // Compare decoded tag names case-sensitively. A literal '+' in a path is not a space.
    let encoded = format!("tag={}", suffix.replace('+', "%2B").replace('&', "%26"));
    form_urlencoded::parse(encoded.as_bytes())
        .next()
        .is_some_and(|(_, value)| value == tag)
}

async fn decode(response: Response) -> Result<Value, String> {
    response.json().await.map_err(|_| INVALID.into())
}

impl GitHub {
    // Read all visible releases, including private drafts visible to the current writer.
    // Refuse writes when the bounded scan cannot rule out a duplicate.
    async fn release_index(&self, repo: &str) -> Result<(Vec<Value>, bool), String> {
        self.ensure_public(repo).await?;
        let mut rows = vec![];
        for page in 1..=10 {
            let response = self
                .read(&format!("repos/{repo}/releases?per_page=100&page={page}"))
                .await?;
            let more = has_more(&response);
            let values: Vec<Value> = response.json().await.map_err(|_| INVALID)?;
            for r in values {
                id(&r)?;
                if !r["tag_name"].is_string()
                    || !r["draft"].is_boolean()
                    || !r["prerelease"].is_boolean()
                    || (r["draft"] == false
                        && r["published_at"]
                            .as_str()
                            .and_then(|s| s.parse::<jiff::Timestamp>().ok())
                            .is_none())
                {
                    return Err(INVALID.into());
                }
                rows.push(r);
            }
            if !more {
                return Ok((rows, false));
            }
        }
        Ok((rows, true))
    }

    async fn tag_commit(&self, repo: &str, tag: &str) -> Result<Option<String>, String> {
        let path = tag_path(tag)?;
        let mut reference = match self
            .read(&format!("repos/{repo}/git/ref/tags/{path}"))
            .await
        {
            Err(e) if e.starts_with("GitHub HTTP 404") => return Ok(None),
            r => decode(r?).await?,
        };
        if reference["ref"] != format!("refs/tags/{tag}") {
            return Err(INVALID.into());
        }
        for _ in 0..8 {
            let sha = reference["object"]["sha"]
                .as_str()
                .filter(|v| valid_sha(v))
                .ok_or(INVALID)?;
            match reference["object"]["type"].as_str() {
                Some("commit") => return Ok(Some(sha.into())),
                Some("tag") => {
                    let next =
                        decode(self.read(&format!("repos/{repo}/git/tags/{sha}")).await?).await?;
                    if next["sha"] != sha {
                        return Err(INVALID.into());
                    }
                    reference = next;
                }
                _ => return Err(INVALID.into()),
            }
        }
        Err(INVALID.into())
    }

    pub async fn list_releases(&self, q: ListQuery) -> Result<Value, String> {
        page_suffix(q.page)?;
        let repo = &q.repository;
        if !q.tag.is_empty() {
            tag_path(&q.tag)?;
        }
        let (rows, limited) = self.release_index(repo).await?;
        let first = rows.iter().filter(|r| r["draft"] == false).min_by_key(|r| {
            r["published_at"]
                .as_str()
                .unwrap()
                .parse::<jiff::Timestamp>()
                .unwrap()
        });
        let matches: Vec<_> = rows
            .iter()
            .filter(|r| q.tag.is_empty() || r["tag_name"] == q.tag)
            .collect();
        let end = q.page as usize * PAGE;
        let more = matches.len() > end;
        let mut missing = vec![];
        if limited {
            missing.push("发布历史超过 1000 条，无法核定首次发布。".to_owned())
        }
        let selected = if q.tag.is_empty() {
            None
        } else {
            self.tag_commit(repo, &q.tag).await?
        };
        let mut releases = vec![];
        for r in matches.into_iter().skip(end - PAGE).take(PAGE) {
            let tag = r["tag_name"].as_str().ok_or(INVALID)?;
            let sha = if q.tag.is_empty() {
                self.tag_commit(repo, tag).await.unwrap_or_default()
            } else {
                selected.clone()
            }
            .or_else(|| {
                r["target_commitish"]
                    .as_str()
                    .filter(|s| r["draft"] == true && valid_sha(s))
                    .map(str::to_owned)
            });
            if sha.is_none() {
                missing.push(format!("{tag} 未核实提交"))
            }
            let link = if r["draft"] == true {
                format!("https://github.com/{repo}/releases")
            } else {
                format!("https://github.com/{repo}/releases/tag/{}", tag_path(tag)?)
            };
            releases.push(json!({"id":id(r)?,"name":r["name"],"tag":tag,"sha":sha,"draft":r["draft"],"prerelease":r["prerelease"],
                "published_at":r["published_at"],"first":(!limited).then(||first.is_some_and(|v|v["id"]==r["id"])),"source_url":link}));
        }
        Ok(
            json!({"repository":repo,"source_url":format!("https://github.com/{repo}/releases"),
            "releases":releases,"tag":q.tag,"tag_sha":selected,"missing":missing,"first_release":(!limited).then_some(first.is_none()),
            "meta":metadata(q.page,more),"incomplete":more||!missing.is_empty()}),
        )
    }

    async fn preflight_release(&self, q: &CreateQuery) -> Result<(), String> {
        tag_path(&q.tag)?;
        if !self.authenticated {
            return Err("需要 GitHub Contents 写入权限。".into());
        }
        if !valid_sha(&q.target_sha)
            || !matches!(q.visibility.as_str(), "draft" | "prerelease" | "published")
            || q.title.trim().is_empty()
            || q.title.chars().count() > 200
            || q.title.chars().any(char::is_control)
            || q.body.trim().is_empty()
            || q.body.chars().count() > 32000
            || q.body
                .chars()
                .any(|c| c.is_control() && !matches!(c, '\n' | '\t'))
        {
            return Err("请核对发布标题、正文、提交和可见性。".into());
        }
        let repo = &q.repository;
        let (rows, limited) = self.release_index(repo).await?;
        if limited || rows.iter().any(|r| r["tag_name"] == q.tag) {
            return Err("已存在同名发布、草稿或无法排除标签冲突。".into());
        }
        let commit = decode(
            self.read(&format!("repos/{repo}/commits/{}", q.target_sha))
                .await?,
        )
        .await?;
        if commit["sha"] != q.target_sha
            || self.tag_commit(repo, &q.tag).await?.as_ref()
                != (!q.create_tag).then_some(&q.target_sha)
        {
            return Err("标签或目标提交已变化，需重新确认。".into());
        }
        Ok(())
    }

    pub async fn create_release(
        &self,
        q: CreateQuery,
        approval: &Approval,
        meta: Value,
        cancelled: impl Fn() -> bool,
    ) -> Result<Value, String> {
        let deadline = approval
            .consume("create_release", "contents:write", &q, &meta)
            .ok_or("审批无效、过期或已使用。")?;
        let repo = &q.repository;
        let mut result = json!({"name":"create_release","id":meta["id"],"repository":repo,"target":format!("{repo}@{}",q.tag),
          "status":"failed","tag":q.tag,"sha":q.target_sha,"visibility":q.visibility,"create_tag":q.create_tag});
        if let Err(reason) = self.preflight_release(&q).await {
            result["reason"] = json!(reason);
            return Ok(result);
        }
        if cancelled() || !live(deadline) {
            result["reason"] = json!("审批已过期或任务已取消，未发布。");
            return Ok(result);
        }
        let draft = q.visibility == "draft";
        let prerelease = q.visibility == "prerelease";
        let payload = json!({
            "name":q.title, "body":q.body, "tag_name":q.tag,
            "target_commitish":q.target_sha, "draft":draft, "prerelease":prerelease
        });
        use crate::meter::MeasuredRequest;
        let response = self
            .client
            .post(format!("{}/repos/{repo}/releases", self.api))
            .json(&payload)
            .measured_send()
            .await
            .map_err(|_| UNKNOWN)?;
        match response.status().as_u16() {
            201 => {}
            401 | 403 | 404 | 409 | 422 => {
                result["reason"] = json!("GitHub 拒绝创建，请核对标签冲突及 Contents 写入权限。");
                return Ok(result);
            }
            _ => return Err(UNKNOWN.into()),
        }
        let created = decode(response).await.map_err(|_| UNKNOWN)?;
        let rid = id(&created).map_err(|_| UNKNOWN)?;
        let current = decode(
            self.read(&format!("repos/{repo}/releases/{rid}"))
                .await
                .map_err(|_| UNKNOWN)?,
        )
        .await
        .map_err(|_| UNKNOWN)?;
        let url = current["html_url"].as_str().ok_or(UNKNOWN)?;
        if !release_url_matches(url, repo, &q.tag, draft)
            || [&created, &current].iter().any(|row| {
                row["html_url"] != url
                    || row["id"] != rid
                    || row["tag_name"] != q.tag
                    || row["draft"] != draft
                    || row["prerelease"] != prerelease
                    || row["name"] != q.title
                    || row["body"]
                        .as_str()
                        .map(|s| s.replace("\r\n", "\n"))
                        .as_deref()
                        != Some(q.body.as_str())
                    || row.get("published_at").is_none()
                    || row["published_at"].is_null() != draft
                    || (!draft
                        && row["published_at"]
                            .as_str()
                            .and_then(|s| s.parse::<jiff::Timestamp>().ok())
                            .is_none())
                    || (draft && row["target_commitish"] != q.target_sha)
            })
        {
            return Err(UNKNOWN.into());
        }
        let tag = self.tag_commit(repo, &q.tag).await.map_err(|_| UNKNOWN)?;
        if !(draft && q.create_tag && tag.is_none()) && tag.as_ref() != Some(&q.target_sha) {
            return Err(UNKNOWN.into());
        }
        result["status"] = json!("succeeded");
        result["release_id"] = json!(rid);
        result["url"] = json!(url);
        result["tag_created"] = json!(q.create_tag && tag.is_some());
        Ok(result)
    }
}

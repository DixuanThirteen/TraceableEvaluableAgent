//! 桌面附件选择器。只核验对象标识与版本，不注册新的 MCP 工具。
use super::{GitHub, has_more, validate_repository};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

#[cfg(test)]
mod tests;

#[derive(Deserialize, Debug)]
#[serde(deny_unknown_fields, rename_all = "camelCase")]
pub struct Selection {
    repository: String,
    kind: String,
    value: String,
    base: Option<String>,
    base_kind: Option<Revision>,
    value_kind: Option<Revision>,
}

#[derive(Clone, Copy, Debug, Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
enum Revision {
    Branch,
    Tag,
    Commit,
}

// 每个路径段分别编码，不能让文件名或引用改变请求路径、参数和片段。
pub(super) fn path(value: &str) -> Result<String, String> {
    if value.is_empty()
        || value.len() > 1024
        || value.chars().any(char::is_control)
        || value.split('/').any(|p| matches!(p, "" | "." | ".."))
    {
        return Err("请检查版本名或仓库内相对路径。".into());
    }
    let mut encoded = String::new();
    for b in value.bytes() {
        if b.is_ascii_alphanumeric() || b"-._~/".contains(&b) {
            encoded.push(char::from(b));
        } else {
            use std::fmt::Write;
            write!(encoded, "%{b:02X}").unwrap();
        }
    }
    Ok(encoded)
}

pub(super) fn sha(value: &Value) -> Result<&str, String> {
    value
        .as_str()
        .filter(|s| s.len() == 40 && s.bytes().all(|b| b.is_ascii_hexdigit()))
        .ok_or_else(|| "GitHub 返回的提交 SHA 无效。".into())
}

fn number(value: &str) -> Result<u64, String> {
    value
        .parse::<u64>()
        .ok()
        .filter(|id| *id > 0 && id.to_string() == value)
        .ok_or_else(|| "请输入正整数编号。".into())
}

impl GitHub {
    // 候选列表仅用于填写表单。绑定与发送仍按标识独立验证，不信任列表中的版本。
    pub async fn selection_options(&self, selected: Selection, page: i32) -> Result<Value, String> {
        let Selection {
            repository,
            kind,
            value,
            base,
            base_kind,
            ..
        } = selected;
        if page < 1 {
            return Err("页码必须为正整数。".into());
        }
        let paging = format!("per_page=30&page={page}");
        let response = if kind == "file" {
            let repo = self.public_repository(&repository).await?;
            let reference = self
                .version_sha(
                    &repo,
                    base_kind.ok_or("请选择文件版本类型。")?,
                    base.as_deref().unwrap_or(""),
                )
                .await?;
            let dir = if value.is_empty() {
                String::new()
            } else {
                format!("/{}", path(&value)?)
            };
            self.read(&format!("repos/{repo}/contents{dir}?ref={reference}"))
                .await?
        } else {
            let resource = match kind.as_str() {
                "branch" => format!("branches?{paging}"),
                "tag" => format!("tags?{paging}"),
                "issue" => format!("issues?state=all&{paging}"),
                "run" => format!("actions/runs?{paging}"),
                "commit" => format!("commits?{paging}"),
                _ => return Err("无法浏览该类型。".into()),
            };
            self.get_resource(&repository, &resource).await?
        };
        let more = has_more(&response);
        let data: Value = response.json().await.map_err(|_| "对象列表格式无效。")?;
        let rows = if kind == "run" {
            &data["workflow_runs"]
        } else {
            &data
        };
        let rows = rows.as_array().ok_or("请检查仓库、路径或版本。")?;
        let items: Vec<_> = rows
            .iter()
            .filter_map(|row| {
                let mut directory = false;
                let (id, label) = match kind.as_str() {
                    "issue" if row.get("pull_request").is_none() => {
                        (row["number"].as_u64()?.to_string(), row["title"].as_str())
                    }
                    "run" => (row["id"].as_u64()?.to_string(), row["name"].as_str()),
                    "branch" | "tag" => (row["name"].as_str()?.to_owned(), None),
                    "commit" => (
                        sha(&row["sha"]).ok()?.to_owned(),
                        row["commit"]["message"].as_str(),
                    ),
                    "file" if row["type"] == "dir" || row["type"] == "file" => {
                        directory = row["type"] == "dir";
                        (row["path"].as_str()?.to_owned(), None)
                    }
                    _ => return None,
                };
                let label: String = label
                    .unwrap_or("")
                    .lines()
                    .next()
                    .unwrap_or("")
                    .chars()
                    .take(120)
                    .collect();
                Some(json!({"value":id,"label":label,"directory":directory}))
            })
            .collect();
        Ok(json!({"items":items,"more":more}))
    }

    async fn object(&self, repo: &str, resource: &str) -> Result<Value, String> {
        self.read(&format!("repos/{repo}/{resource}"))
            .await
            .map_err(|e| {
                if e.starts_with("GitHub HTTP 404") {
                    "找不到所选对象，请核对编号、路径或版本。".into()
                } else {
                    e
                }
            })?
            .json()
            .await
            .map_err(|_| "GitHub 返回的对象无效。".into())
    }

    async fn version_sha(&self, repo: &str, kind: Revision, name: &str) -> Result<String, String> {
        match kind {
            Revision::Branch => return self.reference(repo, "branch", name).await,
            Revision::Tag => return self.reference(repo, "tag", name).await,
            Revision::Commit => {}
        }
        if !(7..=40).contains(&name.len()) || !name.bytes().all(|b| b.is_ascii_hexdigit()) {
            return Err("请输入 7 到 40 位提交 SHA。".into());
        }
        let commit = self
            .object(repo, &format!("commits/{}", path(name)?))
            .await?;
        let id = sha(&commit["sha"])?;
        if !id
            .to_ascii_lowercase()
            .starts_with(&name.to_ascii_lowercase())
        {
            return Err("返回的提交 SHA 与输入不符。".into());
        }
        Ok(id.to_owned())
    }

    async fn reference(&self, repo: &str, kind: &str, name: &str) -> Result<String, String> {
        let prefix = if kind == "branch" { "heads" } else { "tags" };
        let data = self
            .object(repo, &format!("git/ref/{prefix}/{}", path(name)?))
            .await?;
        if data["ref"] != format!("refs/{prefix}/{name}") {
            return Err("GitHub 返回的版本名不符。".into());
        }
        let mut object = data["object"].clone();
        // 附注标签的 SHA 指向标签对象，必须继续解析到实际提交。
        for _ in 0..8 {
            let id = sha(&object["sha"])?;
            match object["type"].as_str() {
                Some("commit") => return Ok(id.to_owned()),
                Some("tag") if kind == "tag" => {
                    let tag = self.object(repo, &format!("git/tags/{id}")).await?;
                    if tag["sha"] != id {
                        break;
                    }
                    object = tag["object"].clone();
                }
                _ => break,
            }
        }
        Err("该引用无法解析到提交。".into())
    }

    async fn public_repository(&self, repository: &str) -> Result<String, String> {
        validate_repository(repository)?;
        let meta: Value = self
            .read(&format!("repos/{repository}"))
            .await?
            .json()
            .await
            .map_err(|_| "无法验证仓库可见性。")?;
        let repo = meta["full_name"].as_str().ok_or("仓库全名无效。")?;
        if !repo.eq_ignore_ascii_case(repository)
            || meta["private"] != false
            || meta["visibility"] != "public"
        {
            return Err("请选择名称匹配的公开仓库。".into());
        }
        Ok(repo.to_owned())
    }

    /// 仓库和 Issue 已在绑定时核验。只读 MCP 会在实际读取时核对公开性和对象类型。
    /// 不预取正文，也不让仅搜索工作项的请求额外消耗 GitHub 的核心 API 额度。
    pub async fn query_selection(
        &self,
        selected: Selection,
        repository: &str,
    ) -> Result<Value, String> {
        validate_repository(repository)?;
        if !selected.repository.eq_ignore_ascii_case(repository) {
            return Err("查询对象与当前仓库不符。".into());
        }
        match selected.kind.as_str() {
            "repository" if selected.value.is_empty() => {}
            "issue" if number(&selected.value)? <= i32::MAX as u64 => {}
            "file" | "branch" | "tag" | "commit" | "run" | "range" => {
                return self.resolve_selection(selected).await;
            }
            _ => return Err("请检查仓库和查询对象。".into()),
        }
        Ok(json!({"repository":repository, "kind":selected.kind, "value":selected.value}))
    }

    pub async fn resolve_selection(&self, selected: Selection) -> Result<Value, String> {
        let Selection {
            repository,
            kind,
            value,
            base,
            base_kind,
            value_kind,
        } = selected;
        let repo = self.public_repository(&repository).await?;
        let repo = repo.as_str();
        let mut result = json!({"repository":repo,"kind":kind,"value":value});
        match kind.as_str() {
            "repository" if value.is_empty() => {}
            "pr" | "issue" | "run" => {
                let id = number(&value)?;
                let (resource, field) = match kind.as_str() {
                    "pr" => ("pulls", "number"),
                    "issue" => ("issues", "number"),
                    _ => ("actions/runs", "id"),
                };
                let obj = self.object(repo, &format!("{resource}/{id}")).await?;
                if obj[field] != id || (kind == "issue" && obj.get("pull_request").is_some()) {
                    return Err("所选对象与类型或编号不符，请检查是否为 PR。".into());
                }
                if kind == "run" {
                    result["sha"] = json!(sha(&obj["head_sha"])?);
                }
            }
            "branch" | "tag" => result["sha"] = json!(self.reference(repo, &kind, &value).await?),
            "commit" => {
                result["sha"] = json!(self.version_sha(repo, Revision::Commit, &value).await?)
            }
            "file" | "range" => {
                let base = base
                    .as_deref()
                    .filter(|s| !s.is_empty())
                    .ok_or("请填写版本。")?;
                let base_kind = base_kind.ok_or("请选择起点或文件的版本类型。")?;
                let id = self.version_sha(repo, base_kind, base).await?;
                result["base"] = json!(base);
                result["baseKind"] = json!(base_kind);
                if kind == "range" {
                    let value_kind = value_kind.ok_or("请选择终点的版本类型。")?;
                    result["base_sha"] = json!(id);
                    result["valueKind"] = json!(value_kind);
                    result["sha"] = json!(self.version_sha(repo, value_kind, &value).await?);
                } else {
                    let file = self
                        .object(repo, &format!("contents/{}?ref={id}", path(&value)?))
                        .await?;
                    if file["type"] != "file" || file["path"] != value {
                        return Err("所选路径不是该版本中的文件。".into());
                    }
                    result["sha"] = json!(id);
                }
            }
            _ => return Err("请选择有效的对象类型。".into()),
        }
        Ok(result)
    }
}

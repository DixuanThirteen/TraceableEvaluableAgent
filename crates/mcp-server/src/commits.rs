use super::{
    GitHub, date_range,
    details::limit_text,
    first_page, has_more, metadata, page_suffix,
    selection::{path, sha},
};
use serde::Deserialize;
use serde_json::{Value, json};
use std::collections::{BTreeMap, BTreeSet};

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct CommitQuery {
    repository: String,
    #[schemars(regex(pattern = "^[a-fA-F0-9]{7,40}$"))]
    sha: String,
    #[serde(default = "first_page")]
    #[schemars(range(min = 1, max = 30))]
    page: i32,
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct HistoryQuery {
    repository: String,
    /// 分支、标签或提交 SHA。后续翻页请使用首次返回的 revision_sha。
    #[schemars(length(min = 1, max = 1024))]
    revision: String,
    /// 仓库内相对路径，可以是目录。
    #[schemars(length(min = 1, max = 1024))]
    path: String,
    /// ISO 8601 时间下限。
    #[serde(default)]
    since: String,
    /// ISO 8601 时间上限。
    #[serde(default)]
    until: String,
    #[serde(default = "first_page")]
    #[schemars(range(min = 1, max = 10000))]
    page: i32,
    #[serde(default = "sample_size")]
    #[schemars(range(min = 1, max = 50))]
    per_page: i32,
}
fn sample_size() -> i32 {
    20
}

fn is_sha(value: &str) -> bool {
    (7..=40).contains(&value.len()) && value.bytes().all(|b| b.is_ascii_hexdigit())
}

fn commit_summary(row: &Value, repo: &str, limit: usize) -> Result<(Value, bool), String> {
    let id = sha(&row["sha"])?;
    let details = &row["commit"];
    let message = details["message"].as_str().ok_or("提交缺少说明。")?;
    let (message, clipped) = limit_text(Some(message.to_owned()), limit);
    // 不把未经 GitHub 关联的 Git 署名当作可推荐的登录账号。
    let login = row["author"]["login"].as_str().filter(|s| !s.is_empty());
    let author = login
        .or(details["author"]["name"].as_str())
        .unwrap_or("ghost");
    let date = details["author"]["date"]
        .as_str()
        .or(details["committer"]["date"].as_str())
        .ok_or("提交缺少时间。")?;
    date.parse::<jiff::Timestamp>()
        .map_err(|_| "提交时间无效。")?;
    Ok((
        json!({"sha":id,"message":message,"author":author,"login":login,"date":date,
        "source_url":format!("https://github.com/{repo}/commit/{id}")}),
        clipped,
    ))
}

impl GitHub {
    pub(super) async fn resolve_commit(
        &self,
        repo: &str,
        reference: &str,
        params: &str,
    ) -> Result<(Value, bool), String> {
        let resource = format!("commits/{}{params}", path(reference)?);
        let response = self.get_resource(repo, &resource).await.map_err(|error| {
            if is_sha(reference)
                && reference.len() < 40
                && ["404", "409", "422"]
                    .iter()
                    .any(|code| error.starts_with(&format!("GitHub HTTP {code}")))
            {
                "短 SHA 不存在或有歧义，请提供完整的 40 位提交 SHA。".to_string()
            } else {
                error
            }
        })?;
        let more = has_more(&response);
        let row: Value = response.json().await.map_err(|_| "GitHub 提交格式无效。")?;
        let id = sha(&row["sha"])?;
        if is_sha(reference)
            && !id
                .to_ascii_lowercase()
                .starts_with(&reference.to_ascii_lowercase())
        {
            return Err("返回的提交与输入不符，请提供完整的 40 位 SHA。".into());
        }
        Ok((row, more))
    }

    pub async fn commit(&self, q: CommitQuery) -> Result<Value, String> {
        if !is_sha(&q.sha) {
            return Err("请输入 7 到 40 位提交 SHA。".into());
        }
        if q.page > 30 {
            return Err("提交变更最多提供 30 页。".into());
        }
        let params = format!("?per_page=100{}", page_suffix(q.page)?);
        let (row, more) = self.resolve_commit(&q.repository, &q.sha, &params).await?;
        let (mut commit, clipped) = commit_summary(&row, &q.repository, 6000)?;
        let parents = row["parents"]
            .as_array()
            .ok_or("提交缺少父提交列表。")?
            .iter()
            .map(|p| sha(&p["sha"]))
            .collect::<Result<Vec<_>, _>>()?;
        let files = row["files"].as_array().ok_or("提交缺少变更列表。")?;
        let mut paths = Vec::new();
        let mut names = BTreeSet::new();
        for file in files.iter().take(100) {
            let name = file["filename"]
                .as_str()
                .filter(|v| !v.is_empty())
                .ok_or("提交文件路径无效。")?;
            if !names.insert(name) {
                return Err("提交变更路径重复。".into());
            }
            let status = file["status"].as_str().ok_or("提交变更类型无效。")?;
            let mut entry = json!({"filename":name,"status":status});
            if let Some(old) = file["previous_filename"].as_str() {
                entry["previous_filename"] = json!(old);
            }
            paths.push(entry);
        }
        let mut meta = metadata(q.page, more && q.page < 30);
        meta["data_version"] = commit["sha"].clone();
        commit["parents"] = json!(parents);
        commit["files"] = json!(paths);
        Ok(
            json!({"repository":q.repository,"source_url":commit["source_url"],"commit":commit,
            "meta":meta,"incomplete":more || clipped || q.page>1 || files.len()>100}),
        )
    }

    pub async fn path_commits(&self, q: HistoryQuery) -> Result<Value, String> {
        page_suffix(q.page)?;
        if !(1..=50).contains(&q.per_page)
            || q.path.contains(['\\', ':'])
            || q.revision.contains(['\\', ':'])
        {
            return Err("请检查仓库路径、版本或每页数量。".into());
        }
        path(&q.path)?;
        date_range(&q.since, &q.until)?;
        // 先将可变分支或标签固定到具体提交，后续请求和证据均使用该 SHA。
        let revision = if is_sha(&q.revision) && q.revision.len() == 40 {
            q.revision.to_ascii_lowercase()
        } else {
            let (row, _) = self.resolve_commit(&q.repository, &q.revision, "").await?;
            sha(&row["sha"])?.to_string()
        };
        let resource = {
            let mut params = form_urlencoded::Serializer::new(String::new());
            params
                .append_pair("sha", &revision)
                .append_pair("path", &q.path);
            for (name, value) in [("since", &q.since), ("until", &q.until)] {
                if !value.is_empty() {
                    params.append_pair(name, value);
                }
            }
            "commits?".to_owned()
                + &params
                    .append_pair("per_page", &q.per_page.to_string())
                    .append_pair("page", &q.page.to_string())
                    .finish()
        };
        let response = self.get_resource(&q.repository, &resource).await?;
        let more = has_more(&response);
        let rows: Vec<Value> = response.json().await.map_err(|_| "提交历史格式无效。")?;
        let mut incomplete = q.page > 1 || more || rows.len() > q.per_page as usize;
        let mut commits = Vec::new();
        let mut seen = BTreeSet::new();
        let mut contributors = BTreeMap::<String, Vec<Value>>::new();
        for row in rows.into_iter().take(q.per_page as usize) {
            let (mut evidence, clipped) = commit_summary(&row, &q.repository, 300)?;
            if !seen.insert(sha(&row["sha"])?.to_ascii_lowercase()) {
                return Err("提交历史含有重复 SHA，无法统计贡献者。".into());
            }
            incomplete |= clipped;
            evidence["path"] = json!(q.path);
            if let Some(login) = evidence["login"].as_str() {
                contributors
                    .entry(login.to_owned())
                    .or_default()
                    .push(evidence["sha"].clone());
            }
            commits.push(evidence);
        }
        let mut contributors = contributors
            .into_iter()
            .map(|(login, ids)| {
                json!({
                    "login":login,"path":q.path,"commit_count":ids.len(),"commits":ids
                })
            })
            .collect::<Vec<_>>();
        contributors.sort_by_key(|entry| std::cmp::Reverse(entry["commit_count"].as_u64()));
        // 候选人按本页提交数排序，证据与贡献者清单逐项对应。实际评审须另查 PR。
        let candidates: Vec<_> = contributors
            .iter()
            .filter(|row| {
                row["login"]
                    .as_str()
                    .is_some_and(|login| !login.ends_with("[bot]") && login != "ghost")
            })
            .take(3)
            .collect();
        let limitation = if candidates.is_empty() {
            "当前样本缺少能关联到个人账号的提交，无法建议评审人。"
        } else {
            "仅按当前页的路径提交记录建议，未核实实际评审或可用性。"
        };
        let mut meta = metadata(q.page, more);
        meta["data_version"] = json!(revision);
        Ok(json!({"repository":q.repository,
            "reviewer_candidates":candidates, "reviewer_note":limitation,
            "source_url":format!("https://github.com/{}/commits/{}/{}",q.repository,revision,path(&q.path)?),
            "incomplete":incomplete,"meta":meta,
            "sample":{"revision":q.revision,"revision_sha":revision,"path":q.path,"since":q.since,
                "until":q.until,"per_page":q.per_page,"returned":commits.len()},
            "contributors":contributors,"commits":commits}))
    }
}

//! Actions 只使用固定 API 路径。工作流、检查和日志响应中的 URL 不是请求地址。
mod logs;
pub(crate) mod rerun;
pub use logs::LogQuery;
pub use rerun::{Approval, RerunQuery};

use super::{GitHub, first_page, has_more, metadata, page_suffix, response_version};
use jiff::Timestamp;
use logs::clean;
use serde::Deserialize;
use serde_json::{Value, json};

const INVALID: &str = "GitHub 返回的运行、尝试或作业与查询不符。";
const MAX_ID: u64 = 9_007_199_254_740_991;

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct RunsQuery {
    repository: String,
    #[serde(default)]
    #[schemars(length(max = 40))]
    head_sha: String,
    #[serde(default)]
    #[schemars(length(max = 255))]
    branch: String,
    #[serde(default)]
    #[schemars(length(max = 255))]
    workflow: String,
    #[serde(default)]
    #[schemars(length(max = 20))]
    status: String,
    #[serde(default = "first_page")]
    #[schemars(range(min = 1, max = 10000))]
    page: i32,
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct JobsQuery {
    repository: String,
    #[schemars(range(min = 1, max = 9007199254740991i64))]
    run_id: i64,
    /// 0 表示最新尝试。
    #[serde(default)]
    #[schemars(range(min = 0, max = 2147483647))]
    attempt: i32,
    #[serde(default)]
    failed_only: bool,
    #[serde(default = "first_page")]
    #[schemars(range(min = 1, max = 10000))]
    page: i32,
}

fn id(v: &Value) -> Result<u64, String> {
    v.as_u64()
        .filter(|n| (1..=MAX_ID).contains(n))
        .ok_or(INVALID.into())
}
fn valid_sha(s: &str) -> bool {
    s.len() == 40 && s.bytes().all(|b| b.is_ascii_hexdigit())
}
fn run_info(repo: &str, v: &Value) -> Result<Value, String> {
    let run = id(&v["id"])?;
    let attempt = id(&v["run_attempt"])?;
    if attempt > i32::MAX as u64
        || !v["head_sha"].as_str().is_some_and(valid_sha)
        || !v["status"].is_string()
        || !v["name"].is_string()
        || v["repository"]["full_name"]
            .as_str()
            .is_some_and(|r| !repo.eq_ignore_ascii_case(r))
    {
        return Err(INVALID.into());
    }
    let url = format!("https://github.com/{repo}/actions/runs/{run}");
    Ok(
        json!({"run_id":run,"attempt":attempt,"sha":v["head_sha"],"branch":v["head_branch"],
        "workflow":clean(&v["name"],160),"workflow_id":v["workflow_id"],"status":v["status"],
        "conclusion":v["conclusion"],"updated_at":v["updated_at"],"url":format!("{url}/attempts/{attempt}"),
        "workflow_url":format!("{url}/workflow")}),
    )
}
fn duration(v: &Value) -> Option<u64> {
    let time = |key: &str| {
        v[key]
            .as_str()?
            .parse::<Timestamp>()
            .ok()
            .map(|t| t.as_second())
    };
    (time("completed_at")? - time("started_at")?)
        .try_into()
        .ok()
}
fn job_url(repo: &str, run: u64, job: u64) -> String {
    format!("https://github.com/{repo}/actions/runs/{run}/job/{job}")
}
fn check_job(job: &Value, run: &Value) -> Result<u64, String> {
    if job["run_id"] != run["run_id"]
        || job["run_attempt"] != run["attempt"]
        || job["head_sha"] != run["sha"]
        || !job["name"].is_string()
        || !job["status"].is_string()
    {
        return Err(INVALID.into());
    }
    id(&job["id"])
}
fn scope_denied(response: &reqwest::Response) -> bool {
    response.headers().get("x-oauth-scopes").is_some_and(|h| {
        !h.to_str()
            .unwrap_or("")
            .split(',')
            .any(|s| s.trim() == "repo")
    })
}

impl GitHub {
    async fn ci_read(&self, repo: &str, path: &str) -> Result<reqwest::Response, String> {
        self.read(&format!("repos/{repo}/actions/{path}")).await
    }

    pub async fn list_runs(&self, q: RunsQuery) -> Result<Value, String> {
        let repo = &q.repository;
        let suffix = page_suffix(q.page)?;
        let wf = &q.workflow;
        if !wf.is_empty()
            && !(wf.parse::<u64>().is_ok_and(|n| n > 0)
                || ((wf.ends_with(".yml") || wf.ends_with(".yaml"))
                    && wf.len() <= 255
                    && wf
                        .bytes()
                        .all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b))))
        {
            return Err("工作流请填写数字 ID 或 .yml、.yaml 文件名。".into());
        }
        if (!q.head_sha.is_empty() && !valid_sha(&q.head_sha))
            || q.branch.len() > 255
            || q.branch
                .chars()
                .any(|c| c.is_control() || c.is_whitespace())
            || !matches!(
                q.status.as_str(),
                "" | "completed"
                    | "action_required"
                    | "cancelled"
                    | "failure"
                    | "neutral"
                    | "skipped"
                    | "stale"
                    | "success"
                    | "timed_out"
                    | "in_progress"
                    | "queued"
                    | "requested"
                    | "waiting"
                    | "pending"
            )
        {
            return Err("请核对完整 SHA、分支和运行状态。".into());
        }
        let params = {
            let mut query = form_urlencoded::Serializer::new(String::new());
            for (k, v) in [
                ("head_sha", &q.head_sha),
                ("branch", &q.branch),
                ("status", &q.status),
            ] {
                if !v.is_empty() {
                    query.append_pair(k, v);
                }
            }
            query.append_pair("per_page", "20").finish()
        };
        let prefix = if wf.is_empty() {
            String::new()
        } else {
            format!("workflows/{wf}/")
        };
        let response = self
            .get_resource(repo, &format!("actions/{prefix}runs?{params}{suffix}"))
            .await?;
        let more = has_more(&response);
        let mut meta = metadata(q.page, more);
        meta["data_version"] = json!(response_version(&response));
        let body: Value = response.json().await.map_err(|_| INVALID)?;
        let mut rows = vec![];
        for v in body["workflow_runs"]
            .as_array()
            .ok_or(INVALID)?
            .iter()
            .take(20)
        {
            let row = run_info(repo, v)?;
            if (!q.head_sha.is_empty() && row["sha"] != q.head_sha.to_ascii_lowercase())
                || (!q.branch.is_empty() && row["branch"] != q.branch)
                || (!q.status.is_empty()
                    && row["status"] != q.status
                    && row["conclusion"] != q.status)
                || (!wf.is_empty()
                    && wf.parse::<u64>().map_or_else(
                        |_| {
                            !v["path"]
                                .as_str()
                                .is_some_and(|p| p.rsplit('/').next() == Some(wf))
                        },
                        |n| row["workflow_id"] != n,
                    ))
            {
                return Err(INVALID.into());
            }
            rows.push(row)
        }
        let capped =
            body["total_count"].as_u64().unwrap_or(0) >= 1000 && !params.starts_with("per_page");
        Ok(
            json!({"repository":repo,"source_url":format!("https://github.com/{repo}/actions"),
            "meta":meta,"runs":rows,"incomplete":more || capped}),
        )
    }

    async fn run(&self, repo: &str, run: u64, attempt: i32) -> Result<(Value, bool), String> {
        let path = if attempt == 0 {
            format!("runs/{run}")
        } else {
            format!("runs/{run}/attempts/{attempt}")
        };
        let response = self.ci_read(repo, &path).await?;
        let denied = scope_denied(&response);
        let v = run_info(repo, &response.json().await.map_err(|_| INVALID)?)?;
        if v["run_id"] != run || (attempt != 0 && v["attempt"] != attempt) {
            return Err(INVALID.into());
        }
        Ok((v, denied))
    }

    async fn annotations(&self, repo: &str, job: &Value) -> Result<(Vec<Value>, bool), String> {
        let path = job["check_run_url"]
            .as_str()
            .and_then(|url| url.strip_prefix("https://api.github.com/repos/"))
            .ok_or(INVALID)?;
        let (base, num) = path.rsplit_once("/check-runs/").ok_or(INVALID)?;
        let check = num.parse::<u64>().map_err(|_| INVALID)?;
        if !base.eq_ignore_ascii_case(repo) || check == 0 {
            return Err(INVALID.into());
        }
        let response = self
            .read(&format!(
                "repos/{repo}/check-runs/{check}/annotations?per_page=10"
            ))
            .await?;
        let more = has_more(&response);
        let rows: Vec<Value> = response.json().await.map_err(|_| INVALID)?;
        Ok((
            rows.iter()
                .take(10)
                .map(|v| {
                    json!({"path":clean(&v["path"],200),"line":v["start_line"],
            "level":v["annotation_level"],"message":clean(&v["message"],300)})
                })
                .collect(),
            more,
        ))
    }

    pub async fn list_run_jobs(&self, q: JobsQuery) -> Result<Value, String> {
        let repo = &q.repository;
        let suffix = page_suffix(q.page)?;
        let rid = id(&json!(q.run_id))?;
        if q.attempt < 0 {
            return Err(INVALID.into());
        }
        self.ensure_public(repo).await?;
        let (run, denied) = self.run(repo, rid, q.attempt).await?;
        let path = format!(
            "runs/{rid}/attempts/{}/jobs?per_page=20{suffix}",
            run["attempt"]
        );
        let response = self.ci_read(repo, &path).await?;
        let more = has_more(&response);
        let mut meta = metadata(q.page, more);
        meta["data_version"] = json!(response_version(&response));
        let data: Value = response.json().await.map_err(|_| INVALID)?;
        let mut jobs = vec![];
        let mut incomplete = more;
        let mut checks = 0;
        for job in data["jobs"].as_array().ok_or(INVALID)?.iter().take(20) {
            let jid = check_job(job, &run)?;
            let failed = matches!(job["conclusion"].as_str(), Some("failure" | "timed_out"));
            if q.failed_only && !failed {
                continue;
            }
            let raw = job["steps"]
                .as_array()
                .map(Vec::as_slice)
                .unwrap_or_default();
            incomplete |= raw.len() > 100;
            let mut steps = vec![];
            for step in raw.iter().take(100) {
                steps.push(json!({"number":id(&step["number"])?,"name":clean(&step["name"],160),
                    "status":step["status"],"conclusion":step["conclusion"],"seconds":duration(step)}));
            }
            let mut annotations = vec![];
            let mut note = "not_available";
            if job["check_run_url"].is_string() {
                if checks < 4
                    && (failed
                        || !matches!(
                            job["conclusion"].as_str(),
                            Some("success" | "skipped" | "cancelled")
                        ))
                {
                    checks += 1;
                    match self.annotations(repo, job).await {
                        Ok((rows, more)) => {
                            annotations = rows;
                            incomplete |= more;
                            note = if more { "truncated" } else { "available" };
                        }
                        Err(_) => incomplete = true,
                    }
                } else {
                    note = "not_requested";
                    incomplete |= failed;
                }
            }
            jobs.push(
                json!({"job_id":jid,"name":clean(&job["name"],160),"status":job["status"],
                "conclusion":job["conclusion"],"seconds":duration(job),"url":job_url(repo,rid,jid),
                "steps":steps,"annotations":annotations,"annotation_status":note}),
            );
        }
        let eligible = self.authenticated
            && !denied
            && q.attempt == 0
            && run["status"] == "completed"
            && jobs
                .iter()
                .any(|j| j["status"] == "completed" && j["conclusion"] == "failure");
        Ok(
            json!({"repository":repo,"source_url":run["url"],"run":run,"meta":meta,"jobs":jobs,
            "can_request_rerun":eligible,
            "incomplete":incomplete}),
        )
    }
}

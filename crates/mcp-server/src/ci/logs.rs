use super::*;
use regex::Regex;
use reqwest::{StatusCode, Url, header};
use std::sync::LazyLock;

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct LogQuery {
    repository: String,
    #[schemars(range(min = 1, max = 9007199254740991i64))]
    job_id: i64,
    #[schemars(range(min = 1, max = 2147483647))]
    step: i32,
    #[serde(default = "radius")]
    #[schemars(range(min = 0, max = 10))]
    context: i32,
}
fn radius() -> i32 {
    3
}

static ANSI: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\x1b\[[0-?]*[ -/]*[@-~]").unwrap());
static SECRET: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(
        r"(?ix)
        authorization|bearer\s+|cookie|secret|password|passwd|credential|private[\s_-]?key
        |token|api[\s_-]?key|access[\s_-]?key|connection[\s_-]?string|gh[pousr]_|github_pat_
        |sk-[a-z0-9]|AKIA[A-Z0-9]|https?://\S*[@?]|::add-mask::|[a-z0-9+/_=-]{40,}
        |(?:^|\s)(?:env|[a-z_]+_key|pwd|key|auth|signature|sig)\s*[:=]
        |(?:mysql|postgres|postgresql|mongodb|redis)://",
    )
    .unwrap()
});
static ERROR: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)##\[error\]|error\b|fail(ed|ure)?\b|exception|panic|fatal|错误|失败").unwrap()
});

fn scrub(s: &str, n: usize) -> String {
    let plain = ANSI.replace_all(s, "");
    if SECRET.is_match(&plain) {
        return "[REDACTED]".into();
    }
    plain.chars().filter(|c| !c.is_control()).take(n).collect()
}
pub(super) fn clean(v: &Value, n: usize) -> String {
    scrub(v.as_str().unwrap_or_default(), n)
}

fn log_url(s: &str) -> Option<Url> {
    let u = Url::parse(s).ok()?;
    let host = u.host_str()?;
    (u.scheme() == "https"
        && u.port().is_none()
        && u.username().is_empty()
        && u.password().is_none()
        && (host.ends_with(".blob.core.windows.net")
            || host.ends_with(".actions.githubusercontent.com")
            || host.ends_with(".actions.github.com")
            || host == "objects.githubusercontent.com"))
        .then_some(u)
}

// GitHub 在执行前会回显整段脚本，包括条件不成立的错误分支。
// 只有执行步骤和 Run 组能逐一配对时才缩小边界，否则继续按时间定位。
fn step_lines(raw: &str, steps: &[Value], selected: usize) -> Option<std::ops::Range<usize>> {
    let active: Vec<_> = steps
        .iter()
        .enumerate()
        .filter(|(_, s)| {
            !s["started_at"].is_null()
                && s["conclusion"] != "skipped"
                && !matches!(s["name"].as_str(), Some("Set up job" | "Complete job"))
        })
        .collect();
    let position = active.iter().position(|(i, _)| *i == selected)?;
    let mut headers = Vec::new();
    for (i, line) in raw.lines().enumerate() {
        let Some((stamp, text)) = line.trim_start_matches('\u{feff}').split_once(' ') else {
            continue;
        };
        if !text.starts_with("##[group]Run ") {
            continue;
        }
        let (_, s) = active.get(headers.len())?;
        let sec = stamp.parse::<Timestamp>().ok()?.as_second();
        let start = s["started_at"]
            .as_str()?
            .parse::<Timestamp>()
            .ok()?
            .as_second();
        let end = s["completed_at"]
            .as_str()
            .and_then(|v| v.parse::<Timestamp>().ok())
            .map_or(i64::MAX, |t| t.as_second());
        if !(start..=end).contains(&sec) {
            return None;
        }
        headers.push(i);
    }
    if headers.len() != active.len() {
        return None;
    }
    Some(headers[position]..headers.get(position + 1).copied().unwrap_or(usize::MAX))
}

fn excerpt(raw: &str, steps: &[Value], q: &LogQuery) -> Result<(Vec<Value>, bool), String> {
    let i = steps
        .iter()
        .position(|s| s["number"] == q.step)
        .ok_or("所选步骤不存在。")?;
    let time = |s: &Value, key: &str| {
        s[key]
            .as_str()?
            .parse::<Timestamp>()
            .ok()
            .map(|t| t.as_second())
    };
    let Some(start) = time(&steps[i], "started_at") else {
        return Ok((vec![], false));
    };
    let end = time(&steps[i], "completed_at").unwrap_or(i64::MAX);
    let mut partial = false;
    let mut lines = vec![];
    let mut focus = None;
    let mut best = 0;
    let bounds = step_lines(raw, steps, i);
    let mut echo = false;
    let mut private = false;
    for (index, line) in raw.lines().enumerate() {
        if line.contains("-----BEGIN ") {
            private = true;
        }
        let hidden = private;
        if line.contains("-----END ") {
            private = false;
        }
        let Some((stamp, text)) = line.trim_start_matches('\u{feff}').split_once(' ') else {
            continue;
        };
        let Ok(ts) = stamp.parse::<Timestamp>() else {
            continue;
        };
        let sec = ts.as_second();
        if text.starts_with("##[group]Run ") {
            echo = true;
        }
        if echo {
            if text.trim() == "##[endgroup]" {
                echo = false;
            }
            continue;
        }
        if bounds.as_ref().is_some_and(|range| !range.contains(&index))
            || (text == "Cleaning up orphan processes" && steps[i]["name"] != "Complete job")
        {
            continue;
        }
        if !(start..=end).contains(&sec) {
            continue;
        }
        // GitHub 的步骤时间只有秒级精度，共用边界秒时不声称精确归属。
        partial |= i > 0 && sec == start && time(&steps[i - 1], "completed_at") == Some(start)
            || sec == end && steps.get(i + 1).and_then(|s| time(s, "started_at")) == Some(end);
        // Runner 最后会追加通用退出码。优先保留具体错误，避免零上下文时只剩退出码。
        let rank = if text.starts_with("##[error]Process completed with exit code") {
            1
        } else if text.starts_with("##[error]") {
            3
        } else if ERROR.is_match(text) {
            2
        } else {
            0
        };
        if rank > best {
            focus = Some(lines.len());
            best = rank;
        }
        lines.push((index + 1, text, hidden));
    }
    let center = focus.unwrap_or(lines.len().saturating_sub(1));
    let left = center.saturating_sub(q.context as usize);
    let right = (center + q.context as usize + 1).min(lines.len());
    let mut rows = vec![];
    for &(number, text, hidden) in &lines[left..right] {
        partial |= text.chars().count() > 400;
        let safe = if hidden {
            "[REDACTED]".to_owned()
        } else {
            scrub(text, 400)
        };
        rows.push(json!({"line":number,"text":safe}));
    }
    Ok((rows, partial || right - left < lines.len()))
}

impl GitHub {
    async fn fetch_log(&self, repo: &str, job: u64) -> Result<(String, bool), &'static str> {
        use crate::meter::MeasuredRequest;
        let mut response = self
            .client
            .get(format!("{}/repos/{repo}/actions/jobs/{job}/logs", self.api))
            .measured_send()
            .await
            .map_err(|_| "unavailable")?;
        if response.status() == StatusCode::FOUND {
            let link = response
                .headers()
                .get(header::LOCATION)
                .and_then(|h| h.to_str().ok())
                .and_then(log_url)
                .ok_or("unavailable")?;
            // 预签名地址只在内存使用一次，专用客户端不含 API 凭据，也不跟随下一跳。
            response = GitHub::build("https://api.github.com".into(), None)
                .map_err(|_| "unavailable")?
                .client
                .get(link)
                .measured_send()
                .await
                .map_err(|_| "unavailable")?;
        }
        if super::super::exhausted(response.status(), response.headers()) {
            return Err("rate_limited");
        }
        match response.status().as_u16() {
            200 => (),
            401 | 403 => return Err("forbidden"),
            410 => return Err("expired"),
            404 => return Err("missing_or_expired"),
            204 => return Err("empty"),
            _ => return Err("unavailable"),
        }
        const MAX: usize = 4 * 1024 * 1024;
        let mut bytes = Vec::new();
        let mut cut = false;
        while let Some(chunk) = response.chunk().await.map_err(|_| "unavailable")? {
            let room = MAX - bytes.len();
            if chunk.len() > room {
                bytes.extend(&chunk[..room]);
                bytes.truncate(bytes.iter().rposition(|b| *b == b'\n').unwrap_or(0));
                cut = true;
                break;
            }
            bytes.extend(&chunk);
        }
        Ok((String::from_utf8_lossy(&bytes).into_owned(), cut))
    }

    pub async fn get_job_log_excerpt(&self, q: LogQuery) -> Result<Value, String> {
        let repo = &q.repository;
        let jid = id(&json!(q.job_id))?;
        if q.step < 1 || !(0..=10).contains(&q.context) {
            return Err("请核对步骤编号和上下文行数。".into());
        }
        let job: Value = self
            .get_resource(repo, &format!("actions/jobs/{jid}"))
            .await?
            .json()
            .await
            .map_err(|_| INVALID)?;
        let run = id(&job["run_id"])?;
        let attempt = id(&job["run_attempt"])?;
        if job["id"] != jid || !job["head_sha"].as_str().is_some_and(valid_sha) {
            return Err(INVALID.into());
        }
        let steps = job["steps"].as_array().ok_or(INVALID)?;
        let step = steps
            .iter()
            .find(|s| s["number"] == q.step)
            .ok_or("所选步骤不存在。")?;
        let mut lines = vec![];
        let mut partial = false;
        let status = if step["conclusion"] == "skipped" || step["started_at"].is_null() {
            "empty"
        } else {
            match self.fetch_log(repo, jid).await {
                Err(reason) => reason,
                Ok((text, cut)) => {
                    let (rows, trimmed) = excerpt(&text, steps, &q)?;
                    lines = rows;
                    partial = cut || trimmed;
                    if !lines.is_empty() {
                        "available"
                    } else if cut {
                        "truncated"
                    } else if text.trim().is_empty() {
                        "empty"
                    } else {
                        "unlocated"
                    }
                }
            }
        };
        let mut meta = metadata(1, false);
        meta["data_version"] = json!([job["head_sha"], attempt, jid]);
        Ok(
            json!({"repository":repo,"source_url":job_url(repo,run,jid),"meta":meta,
            "incomplete":partial||status!="available","log":{"run_id":run,"attempt":attempt,"sha":job["head_sha"],
            "job_id":jid,"step":q.step,"name":clean(&step["name"],160),"status":status,"lines":lines,
            "location":"按步骤起止时间定位，边界秒可能包含相邻步骤。"}}),
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_signed_storage_hosts_over_https() {
        assert!(log_url("https://logs.blob.core.windows.net/a?sig=b").is_some());
        for url in [
            "http://x.blob.core.windows.net",
            "https://127.0.0.1/a",
            "https://x.blob.core.windows.net.other/a",
            "https://user@logs.blob.core.windows.net/",
        ] {
            assert!(log_url(url).is_none());
        }
    }
    #[test]
    fn a_successful_retry_does_not_report_the_unexecuted_failure_branch() {
        let steps=[1,2].map(|number|json!({"number":number,"name":"test","started_at":"2026-01-01T00:00:01Z","completed_at":"2026-01-01T00:00:01Z"}));
        let raw = [
            "##[group]Run set -eu",
            "echo ::error::TRANSIENT_503",
            "##[endgroup]",
            "RECOVERED_200",
            "##[group]Run next",
            "##[endgroup]",
            "##[error]different step",
        ]
        .map(|line| format!("2026-01-01T00:00:01Z {line}"))
        .join("\n");
        let (rows, _) = excerpt(
            &raw,
            &steps,
            &LogQuery {
                repository: "a/b".into(),
                job_id: 3,
                step: 1,
                context: 10,
            },
        )
        .unwrap();
        assert_eq!(rows, vec![json!({"line":4,"text":"RECOVERED_200"})]);
    }

    #[test]
    fn zero_context_keeps_the_diagnostic_over_the_runner_exit_code() {
        let steps = [
            json!({"number":2,"started_at":"2026-01-01T00:00:01Z","completed_at":"2026-01-01T00:00:05Z"}),
        ];
        let text = "2026-01-01T00:00:01Z echo ::error title=Status::expected 200\n2026-01-01T00:00:02Z ##[error]expected 200 but got 502\n2026-01-01T00:00:04Z ##[error]Process completed with exit code 1.";
        let (rows, cut) = excerpt(
            text,
            &steps,
            &LogQuery {
                repository: "a/b".into(),
                job_id: 3,
                step: 2,
                context: 0,
            },
        )
        .unwrap();
        assert!(cut);
        assert_eq!(
            rows,
            vec![json!({"line":2,"text":"##[error]expected 200 but got 502"})]
        );
    }
    #[test]
    fn step_window_and_redaction() {
        let steps = [
            json!({"number":3,"started_at":"2026-01-01T00:00:01Z","completed_at":"2026-01-01T00:00:10Z"}),
        ];
        let text = "2026-01-01T00:00:00Z outside\n2026-01-01T00:00:01Z Authorization: Basic abc\n2026-01-01T00:00:02Z ##[error]test failed\n2026-01-01T00:00:03Z ghp_123456789\n2026-01-01T00:00:05Z last\n";
        let (rows, cut) = excerpt(
            text,
            &steps,
            &LogQuery {
                repository: "a/b".into(),
                job_id: 3,
                step: 3,
                context: 1,
            },
        )
        .unwrap();
        assert!(cut);
        assert_eq!(rows.len(), 3);
        assert_eq!(rows[0]["text"], "[REDACTED]");
        assert_eq!(rows[1]["line"], 3);
        assert_eq!(rows[2]["text"], "[REDACTED]");
    }
}

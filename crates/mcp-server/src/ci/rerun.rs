use super::*;
use crate::meter::MeasuredRequest;
use hmac::{Hmac, Mac};
use serde::Serialize;
use sha2::Sha256;
use std::sync::atomic::{AtomicBool, Ordering};

#[derive(Deserialize, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct RerunQuery {
    #[schemars(range(min = 1, max = 2147483647))]
    attempt: i32,
    #[schemars(regex(pattern = "^[a-fA-F0-9]{40}$"))]
    head_sha: String,
    #[schemars(range(min = 1, max = 9007199254740991i64))]
    job_id: i64,
    repository: String,
    #[schemars(range(min = 1, max = 9007199254740991i64))]
    run_id: i64,
}

pub struct Approval {
    key: [u8; 32],
    used: AtomicBool,
}
fn decode(s: &str) -> Option<[u8; 32]> {
    if s.len() != 64 || !s.is_ascii() {
        return None;
    }
    let mut bytes = [0; 32];
    for (i, b) in bytes.iter_mut().enumerate() {
        *b = u8::from_str_radix(&s[2 * i..2 * i + 2], 16).ok()?;
    }
    Some(bytes)
}
pub(crate) fn live(deadline: i64) -> bool {
    let remaining = deadline.saturating_sub(Timestamp::now().as_millisecond());
    (1..=600_000).contains(&remaining)
}
impl Approval {
    pub fn new(key: &str) -> Option<Self> {
        Some(Self {
            key: decode(key)?,
            used: AtomicBool::new(false),
        })
    }
    fn verify(&self, q: &RerunQuery, meta: &Value) -> Option<i64> {
        self.consume("rerun_job", "actions:write", q, meta)
    }
    pub(crate) fn consume(
        &self,
        name: &str,
        permission: &str,
        q: &impl Serialize,
        meta: &Value,
    ) -> Option<i64> {
        let deadline = meta["deadline"].as_i64()?;
        let op = meta["id"].as_str()?;
        let task = meta["task"].as_str()?;
        if task.is_empty()
            || decode(op).is_none()
            || meta["permission"] != permission
            || !live(deadline)
        {
            return None;
        }
        // 与 Python Operation.proof 一致，字段按字典序序列化，数值只用整数。
        let fields = std::collections::BTreeMap::from([
            ("deadline", &meta["deadline"]),
            ("id", &meta["id"]),
            ("permission", &meta["permission"]),
            ("task", &meta["task"]),
        ]);
        let body = serde_json::to_vec(&(fields, name, serde_json::to_string(q).ok()?)).ok()?;
        let mut mac = Hmac::<Sha256>::new_from_slice(&self.key).ok()?;
        mac.update(&body);
        mac.verify_slice(&decode(meta["signature"].as_str()?)?)
            .ok()?;
        (!self.used.swap(true, Ordering::SeqCst)).then_some(deadline)
    }
}

impl GitHub {
    async fn verify_failed(&self, q: &RerunQuery) -> Result<(), String> {
        let repo = &q.repository;
        if !self.authenticated {
            return Err("需要对该仓库有 Actions 写入权限的令牌。".into());
        }
        let run_id = id(&json!(q.run_id))?;
        let job_id = id(&json!(q.job_id))?;
        self.ensure_public(repo).await?;
        let job: Value = self
            .ci_read(repo, &format!("jobs/{job_id}"))
            .await?
            .json()
            .await
            .map_err(|_| INVALID)?;
        let (run, denied) = self.run(repo, run_id, 0).await?;
        if denied {
            return Err("当前 GitHub 凭据缺少重跑权限。".into());
        }
        if run["status"] != "completed"
            || run["attempt"] != q.attempt
            || run["sha"] != q.head_sha
            || check_job(&job, &run)? != job_id
            || job["status"] != "completed"
            || job["conclusion"] != "failure"
        {
            return Err("尝试、提交或失败作业已变化，请重新查询。".into());
        }
        Ok(())
    }

    pub async fn rerun_job(
        &self,
        q: RerunQuery,
        approval: &Approval,
        meta: Value,
        cancelled: impl Fn() -> bool,
    ) -> Result<Value, String> {
        let deadline = approval
            .verify(&q, &meta)
            .ok_or("审批无效、过期或已使用。")?;
        let target = job_url(&q.repository, q.run_id as u64, q.job_id as u64);
        let mut result = json!({"id":meta["id"],"target":target,"name":"rerun_job","repository":q.repository,
            "status":"failed","run_id":q.run_id,"attempt":q.attempt,"job_id":q.job_id,"sha":q.head_sha});
        if let Err(error) = self.verify_failed(&q).await {
            result["reason"] = json!(error);
            return Ok(result);
        }
        if cancelled() || !live(deadline) {
            result["reason"] = json!("审批已过期或任务已取消，未重跑。");
            return Ok(result);
        }
        let unknown = "重跑结果不明，请核对原运行，禁止自动重试。";
        let response = self
            .client
            .post(format!(
                "{}/repos/{}/actions/jobs/{}/rerun",
                self.api, q.repository, q.job_id
            ))
            .json(&json!({}))
            .measured_send()
            .await
            .map_err(|_| unknown)?;
        match response.status().as_u16() {
            201 => result["status"] = json!("accepted"),
            401 | 403 => {
                result["reason"] = json!("GitHub 未允许重跑，请检查该仓库 Actions 写权限和额度。")
            }
            404 | 409 | 422 => {
                result["reason"] = json!("GitHub 拒绝重跑，请核对作业、尝试号及可重跑期限。")
            }
            _ => return Err(unknown.into()),
        }
        Ok(result)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        io::{BufRead, BufReader, Write},
        net::TcpListener,
    };

    fn query() -> RerunQuery {
        RerunQuery {
            repository: "org/test".into(),
            job_id: 9988776655,
            run_id: 1122334455,
            head_sha: "a".repeat(40),
            attempt: 1,
        }
    }
    fn proof(deadline: i64) -> Value {
        let mut fields = json!({"deadline":deadline,"id":"b".repeat(64),"permission":"actions:write","task":"task"});
        let mut mac = Hmac::<Sha256>::new_from_slice(&[2; 32]).unwrap();
        let encoded = serde_json::to_string(&query()).unwrap();
        let data = serde_json::to_vec(&(&fields, "rerun_job", encoded)).unwrap();
        mac.update(&data);
        fields["signature"] = json!(format!("{:x}", mac.finalize().into_bytes()));
        fields
    }
    #[test]
    fn approval_binds_exact_job_and_expires() {
        let approval = Approval::new(&"02".repeat(32)).unwrap();
        let now = Timestamp::now().as_millisecond();
        let signed = proof(now + 5000);
        let mut changed = query();
        changed.job_id += 1;
        assert!(approval.verify(&changed, &signed).is_none());
        assert!(approval.verify(&query(), &proof(now - 1)).is_none());
        assert!(approval.verify(&query(), &signed).is_some());
        assert!(approval.verify(&query(), &signed).is_none());
    }

    #[tokio::test]
    async fn rerun_once_or_stop_on_cancel_change_or_uncertainty() {
        for (code, attempt, cancel) in [
            (201, 1, false),
            (403, 1, false),
            (502, 1, false),
            (201, 2, false),
            (201, 1, true),
        ] {
            let listener = TcpListener::bind("127.0.0.1:0").unwrap();
            let api = GitHub::build(
                format!("http://{}", listener.local_addr().unwrap()),
                Some("test-only"),
            )
            .unwrap();
            let handle = std::thread::spawn(move || {
                let mut replies = vec![
                    (
                        "GET /repos/org/test",
                        200,
                        json!({"private":false,"visibility":"public"}),
                    ),
                    (
                        "GET /repos/org/test/actions/jobs/9988776655",
                        200,
                        json!({"id":9988776655u64,"name":"test","status":"completed","conclusion":"failure","run_id":1122334455,"run_attempt":1,"head_sha":"a".repeat(40)}),
                    ),
                    (
                        "GET /repos/org/test/actions/runs/1122334455",
                        200,
                        json!({"id":1122334455,"run_attempt":attempt,"name":"CI","head_sha":"a".repeat(40),"status":"completed","conclusion":"failure"}),
                    ),
                ];
                if attempt == 1 && !cancel {
                    replies.push((
                        "POST /repos/org/test/actions/jobs/9988776655/rerun",
                        code,
                        json!({}),
                    ))
                }
                for (path, status, body) in replies {
                    let (mut s, _) = listener.accept().unwrap();
                    let mut lines = BufReader::new(&s).lines().map(Result::unwrap);
                    assert_eq!(lines.next().unwrap(), format!("{path} HTTP/1.1"));
                    let headers = lines.take_while(|s| !s.is_empty()).collect::<Vec<_>>();
                    assert!(
                        headers
                            .iter()
                            .any(|h| h.eq_ignore_ascii_case("authorization: Bearer test-only"))
                    );
                    write!(
                        s,
                        "HTTP/1.1 {status} test\r\nConnection: close\r\n\r\n{body}"
                    )
                    .unwrap();
                }
            });
            let approval = Approval::new(&"02".repeat(32)).unwrap();
            let meta = proof(Timestamp::now().as_millisecond() + 10000);
            let result = api
                .rerun_job(query(), &approval, meta.clone(), || cancel)
                .await;
            assert!(
                api.rerun_job(query(), &approval, meta, || false)
                    .await
                    .is_err()
            );
            if code == 502 {
                assert!(result.unwrap_err().contains("不明"))
            } else {
                assert_eq!(
                    result.unwrap()["status"],
                    if code == 201 && attempt == 1 && !cancel {
                        "accepted"
                    } else {
                        "failed"
                    }
                )
            }
            handle.join().unwrap();
        }
    }
}

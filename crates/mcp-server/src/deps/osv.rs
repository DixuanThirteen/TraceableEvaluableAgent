use super::*;
use reqwest::{Client, redirect, retry};
use std::{collections::BTreeSet, time::Duration};

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct AdvisoryQuery {
    repository: String,
    #[schemars(length(min = 1, max = 16))]
    ecosystem: String,
    #[schemars(length(min = 1, max = 214))]
    package_name: String,
    #[serde(default)]
    #[schemars(length(max = 128))]
    version: String,
}

fn package(q: &AdvisoryQuery) -> Result<String, String> {
    let name = &q.package_name;
    let valid = |s: &str| {
        !s.is_empty()
            && s.bytes()
                .all(|c| c.is_ascii_alphanumeric() || b"-_.".contains(&c))
            && !matches!(s, "." | "..")
    };
    if name.len() > 214
        || q.version.len() > 128
        || !matches!(q.ecosystem.as_str(), "npm" | "PyPI" | "crates.io")
        || !(valid(name)
            || q.ecosystem == "npm"
                && name
                    .strip_prefix('@')
                    .and_then(|s| s.split_once('/'))
                    .is_some_and(|(scope, pkg)| valid(scope) && valid(pkg)))
    {
        return Err("请检查包名和生态（npm、PyPI、crates.io）。".into());
    }
    Ok(if q.ecosystem == "PyPI" {
        locks::normalize(name)
    } else {
        name.clone()
    })
}

fn exact(q: &AdvisoryQuery) -> bool {
    if q.ecosystem == "PyPI" {
        return regex::Regex::new(r"(?i)^(?:\d+!)?\d+(?:\.\d+)*(?:(?:a|b|rc)\d+)?(?:\.post\d+)?(?:\.dev\d+)?(?:\+[a-z0-9.]+)?$").unwrap().is_match(&q.version);
    }
    semver::Version::parse(&q.version).is_ok()
}

// Project only the affected entries for this package. Ignore unrelated products and Git commit events.
fn advisory(v: &Value, eco: &str, name: &str) -> Option<Value> {
    let id = v["id"].as_str().filter(|s| {
        s.as_bytes().first().is_some_and(u8::is_ascii_alphanumeric)
            && s.len() <= 128
            && s.bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"-_.".contains(&b))
    })?;
    let mut ranges = vec![];
    let mut versions = vec![];
    for a in v["affected"].as_array()? {
        let p = &a["package"];
        if p["ecosystem"] != eco {
            continue;
        }
        let n = p["name"].as_str()?;
        if !(n == name || eco == "PyPI" && locks::normalize(n) == name) {
            continue;
        }
        if let Some(items) = a["versions"].as_array() {
            for item in items {
                versions.push(item.as_str()?);
            }
        }
        for r in a["ranges"].as_array().into_iter().flatten() {
            if !matches!(r["type"].as_str(), Some("ECOSYSTEM" | "SEMVER")) {
                continue;
            }
            let events = r["events"].as_array()?;
            for event in events {
                let obj = event.as_object()?;
                if obj.len() != 1
                    || !obj.iter().all(|(k, v)| {
                        matches!(
                            k.as_str(),
                            "introduced" | "fixed" | "last_affected" | "limit"
                        ) && v.is_string()
                    })
                {
                    return None;
                }
            }
            if !events.is_empty() {
                ranges.push(json!({"type":r["type"],"events":events}));
            }
        }
    }
    if ranges.is_empty() && versions.is_empty() {
        return None;
    }
    let truncated = versions.len() > 40 || ranges.len() > 20;
    versions.truncate(40);
    ranges.truncate(20);
    let fixed: BTreeSet<_> = ranges
        .iter()
        .flat_map(|r| r["events"].as_array().into_iter().flatten())
        .filter_map(|e| e["fixed"].as_str())
        .collect();
    Some(
        json!({"id":id,"source_url":format!("https://osv.dev/vulnerability/{id}"),
        "modified":v["modified"].as_str(),"ranges":ranges,"versions":versions,"fixed_versions":fixed,"truncated":truncated}),
    )
}

async fn query(q: &AdvisoryQuery, name: &str) -> Option<Value> {
    // This client must never inherit the GitHub client's default Authorization header.
    #[allow(unused_mut)]
    let mut origin = "https://api.osv.dev".to_owned();
    #[cfg(debug_assertions)]
    if let Ok(value) = std::env::var("TRACEABLE_OSV_API") {
        origin = crate::mock_origin(&value).ok()?;
    }
    let mut builder = Client::builder()
        .timeout(Duration::from_secs(15))
        .redirect(redirect::Policy::none())
        .retry(retry::never());
    if origin.starts_with("http://") {
        builder = builder.no_proxy();
    }
    use crate::meter::MeasuredRequest;
    let response = builder
        .build()
        .ok()?
        .post(format!("{origin}/v1/query"))
        .json(&json!({"package":{"ecosystem":q.ecosystem,"name":name},"version":q.version}))
        .measured_send()
        .await
        .ok()?;
    if response.status() != reqwest::StatusCode::OK {
        return None;
    }
    serde_json::from_str(&bounded(response, 2 * 1024 * 1024).await.ok()?).ok()
}

impl GitHub {
    pub async fn check_vulnerabilities(&self, q: AdvisoryQuery) -> Result<Value, String> {
        crate::validate_repository(&q.repository)?;
        let name = package(&q)?;
        let mut records = vec![];
        let mut reason = "version_unknown";
        if exact(&q) {
            reason = "unavailable";
            if let Some(data) = query(&q, &name).await
                && data.is_object()
                && data.get("error").is_none()
            {
                if data == json!({}) || data["vulns"].is_array() {
                    reason = "";
                }
                if data["next_page_token"]
                    .as_str()
                    .is_some_and(|s| !s.is_empty())
                {
                    reason = "partial";
                }
                for entry in data["vulns"].as_array().into_iter().flatten() {
                    if entry["withdrawn"].is_string() {
                        continue;
                    }
                    if records.len() == 20 {
                        reason = "partial";
                        break;
                    }
                    if let Some(row) = advisory(entry, &q.ecosystem, &name) {
                        if row["truncated"] == true {
                            reason = "partial";
                        }
                        records.push(row);
                    } else {
                        reason = "partial";
                    }
                }
            }
        }
        let status = if !records.is_empty() {
            "matched"
        } else if reason.is_empty() {
            "not_found"
        } else {
            "unknown"
        };
        let mut meta = metadata(1, false);
        meta["data_version"] = json!(
            records
                .iter()
                .map(|r| (&r["id"], &r["modified"]))
                .collect::<Vec<_>>()
        );
        Ok(
            json!({"repository":q.repository,"ecosystem":q.ecosystem,"package_name":name,"version":q.version,
            "status":status,"reason":reason,"advisories":records,"source_url":"https://api.osv.dev/v1/query",
            "incomplete":!reason.is_empty(),"meta":meta,"notice":"未检出公告不能证明安全。"}),
        )
    }
}

use super::*;
use regex::Regex;
use std::collections::{BTreeMap, BTreeSet};

#[derive(Deserialize, schemars::JsonSchema, PartialEq, Clone)]
#[serde(deny_unknown_fields)]
pub struct RangeQuery {
    repository: String,
    #[schemars(regex(pattern = "^[a-f0-9]{40}$"))]
    base_sha: String,
    #[schemars(regex(pattern = "^[a-f0-9]{40}$"))]
    target_sha: String,
    #[serde(default = "first_page")]
    #[schemars(range(min = 1, max = 10000))]
    page: i32,
}

fn references(
    repo: &str,
    text: &str,
    source: &str,
    refs: &mut BTreeMap<i32, BTreeSet<String>>,
    excluded: &mut BTreeSet<String>,
) {
    static RE: std::sync::LazyLock<Regex> = std::sync::LazyLock::new(|| {
        Regex::new(
        r"(?i)(?:^|[^\w./-])(?:(?:https://github\.com/([\w.-]+/[\w.-]+)/issues/)|(?:([\w.-]+/[\w.-]+))?#)([1-9][0-9]{0,9})\b").unwrap()
    });
    // Dependency bots embed other projects' changelogs. Do not resolve their
    // quoted issue numbers or Markdown link labels against the current repo.
    static QUOTED: std::sync::LazyLock<Regex> = std::sync::LazyLock::new(|| {
        Regex::new(r"(?ims)<!--.*?-->|<details\b[^>]*>.*?</details>|^[ \t]*>[^\n]*|~~~.*?~~~|\[[^\]\n]*\]\(").unwrap()
    });
    let text = QUOTED.replace_all(text, " ");
    for m in RE.captures_iter(&text) {
        if let Some(other) = m.get(1).or_else(|| m.get(2))
            && !other.as_str().eq_ignore_ascii_case(repo)
        {
            excluded.insert(format!("跨仓库引用 {}#{}", other.as_str(), &m[3]));
        } else if let Ok(n) = m[3].parse::<i32>() {
            refs.entry(n).or_default().insert(source.into());
        }
    }
}

impl GitHub {
    pub async fn list_release_changes(&self, q: &RangeQuery) -> Result<Value, String> {
        let repo = &q.repository;
        let (base, head) = (&q.base_sha, &q.target_sha);
        page_suffix(q.page)?;
        if !valid_sha(base) || !valid_sha(head) {
            return Err("需要两个完整提交 SHA。".into());
        }
        let path = format!("compare/{base}...{head}?per_page=20&page={}", q.page);
        let response = self.get_resource(repo, &path).await?;
        let linked = has_more(&response);
        let data = decode(response).await?;
        if data["base_commit"]["sha"] != *base
            || !matches!(
                data["status"].as_str(),
                Some("ahead" | "identical" | "behind" | "diverged")
            )
        {
            return Err(INVALID.into());
        }
        let total = data["total_commits"].as_u64().ok_or(INVALID)?;
        let rows = data["commits"]
            .as_array()
            .filter(|a| a.len() <= 20)
            .ok_or(INVALID)?;
        let more = linked || total > q.page as u64 * 20;
        let root = format!("https://github.com/{repo}");
        let mut commits = vec![];
        let mut seen = BTreeSet::new();
        let mut pulls = BTreeMap::new();
        let mut associated = BTreeMap::<i32, BTreeSet<&str>>::new();
        let mut refs = BTreeMap::new();
        let mut issues = vec![];
        let mut missing = BTreeSet::new();
        let mut excluded = BTreeSet::new();
        if rows.len() as u64 != total.saturating_sub((q.page as u64 - 1) * 20).min(20) {
            missing.insert("区间提交数不完整".to_owned());
        }
        if data["status"] == "diverged" || data["status"] == "behind" {
            excluded.insert("基线独有的提交不计入目标变更".to_owned());
        }
        for row in rows {
            let sha = row["sha"]
                .as_str()
                .filter(|s| valid_sha(s))
                .ok_or(INVALID)?;
            if !seen.insert(sha) {
                excluded.insert(format!("重复提交 {sha}"));
                continue;
            }
            let message = row["commit"]["message"].as_str().ok_or(INVALID)?;
            let source = format!("{root}/commit/{sha}");
            references(repo, message, &source, &mut refs, &mut excluded);
            commits.push(json!({"sha":sha,"title":message.lines().next().unwrap_or_default().chars().take(300).collect::<String>(),"source_url":source}));
            let Ok(r) = self
                .read(&format!("repos/{repo}/commits/{sha}/pulls?per_page=100"))
                .await
            else {
                missing.insert(format!("{sha} 未取得关联 PR"));
                continue;
            };
            if has_more(&r) {
                missing.insert(format!("{sha} 关联 PR 未取全"));
            }
            let prs: Vec<Value> = r.json().await.map_err(|_| INVALID)?;
            for pr in prs {
                let number = pr["number"]
                    .as_i64()
                    .and_then(|n| i32::try_from(n).ok())
                    .filter(|n| *n > 0)
                    .ok_or(INVALID)?;
                if !pr["base"]["repo"]["full_name"]
                    .as_str()
                    .is_some_and(|s| s.eq_ignore_ascii_case(repo))
                {
                    excluded.insert(format!("非本仓库 PR #{number}"));
                    continue;
                }
                if pr["merged_at"].is_null() {
                    excluded.insert(format!("未合并 PR #{number}"));
                    continue;
                }
                associated.entry(number).or_default().insert(sha);
                if pr["merge_commit_sha"] != sha {
                    if !pulls.contains_key(&number) {
                        excluded.insert(format!("本页未核实合并提交 PR #{number}"));
                    }
                    continue;
                }
                pr["merged_at"]
                    .as_str()
                    .and_then(|s| s.parse::<jiff::Timestamp>().ok())
                    .ok_or(INVALID)?;
                excluded.remove(&format!("本页未核实合并提交 PR #{number}"));
                let source = format!("{root}/pull/{number}");
                let title = pr["title"].as_str().ok_or(INVALID)?;
                for text in [title, pr["body"].as_str().unwrap_or_default()] {
                    references(repo, text, &source, &mut refs, &mut excluded);
                }
                pulls.insert(number,json!({"number":number,"title":title,"sha":sha,"merged_at":pr["merged_at"],"source_url":source}));
            }
        }
        for (number, pr) in &mut pulls {
            pr["commits"] = json!(associated[number]);
        }
        for (index, (n, sources)) in refs.into_iter().enumerate() {
            if index >= 30 {
                missing.insert("明确引用超过 30 项，未全部核实".into());
                break;
            }
            if pulls.contains_key(&n) {
                excluded.insert(format!("#{n} 是 PR"));
                continue;
            }
            let Ok(r) = self.read(&format!("repos/{repo}/issues/{n}")).await else {
                missing.insert(format!("未取得 Issue #{n}"));
                continue;
            };
            let item = decode(r).await?;
            if item["number"] != n || !item["title"].is_string() {
                return Err(INVALID.into());
            }
            if item.get("pull_request").is_some() {
                excluded.insert(format!("#{n} 是 PR"));
                continue;
            }
            issues.push(json!({"number":n,"title":item["title"],"references":sources,"source_url":format!("{root}/issues/{n}")}));
        }
        Ok(
            json!({"repository":repo,"base_sha":base,"target_sha":head,"source_url":format!("{root}/compare/{base}...{head}"),
            "commits":commits,"total_commits":total,"pulls":pulls.into_values().collect::<Vec<_>>(),"issues":issues,"excluded":excluded,
            "missing":missing,"incomplete":more||!missing.is_empty()||q.page>1,"meta":metadata(q.page,more)}),
        )
    }
}

// This receives only trusted service output, never Markdown or evidence supplied by the model.
pub fn draft(mut evidence: Value) -> Value {
    let mut groups: [Vec<String>; 3] = Default::default();
    let pulls = evidence["pulls"].as_array().unwrap();
    let commits = evidence["commits"].as_array().unwrap();
    let mut covered = BTreeSet::new();
    let link = |c: &Value| {
        format!(
            "[{}]({})",
            &c["sha"].as_str().unwrap()[..8],
            c["source_url"].as_str().unwrap()
        )
    };
    let group = |item: &Value| {
        let lower = item["title"].as_str().unwrap().to_lowercase();
        if lower.starts_with("feat") || lower.starts_with("新增") {
            0
        } else if lower.starts_with("fix") || lower.starts_with("修复") {
            1
        } else {
            2
        }
    };
    for pr in pulls {
        let mut index = group(pr);
        let mut links = vec![format!(
            "[PR #{}]({})",
            pr["number"],
            pr["source_url"].as_str().unwrap()
        )];
        for c in commits
            .iter()
            .filter(|c| pr["commits"].as_array().unwrap().contains(&c["sha"]))
        {
            if index == 2 {
                index = group(c);
            }
            covered.insert(c["sha"].as_str().unwrap());
            links.push(link(c));
        }
        groups[index].push(format!(
            "- {} ({})",
            escape(pr["title"].as_str().unwrap()),
            links.join(", ")
        ));
    }
    for c in commits {
        if !covered.contains(c["sha"].as_str().unwrap()) {
            groups[group(c)].push(format!(
                "- {} ({})",
                escape(c["title"].as_str().unwrap()),
                link(c)
            ));
        }
    }
    let mut md = String::new();
    if evidence["incomplete"] == true {
        md.push_str("> 仅包含本页已核验的变更，发布前请核对缺失项和其他页。\n\n");
    }
    for (heading, items) in ["新增", "修复", "变更"].into_iter().zip(groups) {
        if !items.is_empty() {
            md += &format!("## {heading}\n\n{}\n\n", items.join("\n"));
        }
    }
    if evidence["commits"].as_array().unwrap().is_empty() {
        md += "本页没有提交。\n\n"
    }
    if let Some(items) = evidence["issues"].as_array().filter(|a| !a.is_empty()) {
        md += "## 关联 Issue\n\n";
        for item in items {
            md += &format!(
                "- [#{}]({}) {}\n",
                item["number"],
                item["source_url"].as_str().unwrap(),
                escape(item["title"].as_str().unwrap())
            );
        }
        md += "\n";
    }
    md += &format!("[比较提交]({})", evidence["source_url"].as_str().unwrap());
    evidence["markdown"] = json!(md);
    evidence
}
fn escape(s: &str) -> String {
    s.split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .replace('\\', "\\\\")
        .replace(['[', ']', '<', '>'], " ")
}

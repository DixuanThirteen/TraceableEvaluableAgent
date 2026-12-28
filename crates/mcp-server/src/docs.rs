//! Search only ordinary blobs belonging to the resolved commit. No checkout or script execution.
use super::{
    GitHub, first_page, metadata, page_suffix,
    selection::{path, sha},
};
use regex::Regex;
use serde::Deserialize;
use serde_json::{Value, json};
use std::sync::LazyLock;

const LIMIT: usize = 128 * 1024;
const PAGE: usize = 10;
const BAD: &str = "无法核实仓库树或文件内容。";

// 原文带行号用于复核，命中凭据时整份跳过，避免经上下文或标题回传。
static SENSITIVE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(
        r#"(?ix)PRIVATE\ KEY-----
        |(?:gh[pousr]_|github_pat_|sk-(?:proj-)?)[a-z0-9_-]{20,}
        |(?:AKIA|ASIA)[A-Z0-9]{16}\b
        |bearer[\x20\t]+[a-z0-9._~+/-]{16,}
        |https://open\.feishu\.cn/open-apis/bot/v2/hook/[a-z0-9-]{16,}
        |(?:password|passwd|api[_-]?key|access[_-]?token|client[_-]?secret)["']?\s*[:=]\s*["'][^"'\r\n]{8,}["']"#,
    )
    .unwrap()
});

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct Search {
    repository: String,
    #[schemars(length(min = 1, max = 40))]
    revision: String,
    #[schemars(length(min = 1, max = 128))]
    query: String,
    #[serde(default)]
    #[schemars(length(max = 512))]
    prefix: String,
    #[serde(default = "first_page")]
    #[schemars(range(min = 1, max = 10000))]
    page: i32,
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct Read {
    repository: String,
    #[schemars(length(min = 1, max = 40))]
    revision: String,
    #[schemars(length(min = 1, max = 512))]
    path: String,
    #[schemars(range(min = 1, max = 131072))]
    start_line: i32,
    #[schemars(range(min = 1, max = 131072))]
    end_line: i32,
}

fn safe(p: &str) -> bool {
    p.len() <= 512 && !p.contains(['\\', ':', '%', '?', '#']) && path(p).is_ok()
}

fn doc(p: &str) -> bool {
    let file = p.rsplit('/').next().unwrap();
    (file.starts_with("readme")
        || file.starts_with("contributing")
        || p.split('/')
            .any(|s| matches!(s, "doc" | "docs" | "documentation")))
        && (matches!(file, "readme" | "contributing")
            || matches!(
                file.rsplit('.').next(),
                Some("md" | "mdx" | "txt" | "rst" | "adoc")
            ))
}

fn check(row: &Value) -> Result<(), &'static str> {
    let original = row["path"].as_str().ok_or(BAD)?;
    let p = original.to_ascii_lowercase();
    let f = p.rsplit('/').next().unwrap();
    if !safe(original)
        || p.split('/').any(|s| {
            s.starts_with(".env")
                || matches!(s, ".git" | ".ssh" | ".aws" | "secrets" | "credentials")
        })
        || f.contains("secret")
        || f.contains("credential")
        || f.starts_with("id_rsa")
    {
        return Err("路径或敏感文件受限");
    }
    if row["type"] != "blob" || !matches!(row["mode"].as_str(), Some("100644" | "100755")) {
        return Err("非常规文件");
    }
    if p.split('/').any(|s| {
        matches!(
            s,
            "dist"
                | "build"
                | "target"
                | "node_modules"
                | "vendor"
                | "__pycache__"
                | ".venv"
                | "coverage"
        )
    }) || f.contains(".min.")
        || f.contains(".generated.")
        || f.ends_with(".lock")
        || f == "package-lock.json"
    {
        return Err("生成物");
    }
    if row["size"].as_u64().is_none_or(|n| n > LIMIT as u64) {
        return Err("超过 128 KiB 或大小未知");
    }
    if !doc(&p)
        && !matches!(f, "makefile" | "dockerfile" | "justfile" | "procfile")
        && !matches!(
            f.rsplit('.').next(),
            Some(
                "rs" | "py"
                    | "js"
                    | "mjs"
                    | "cjs"
                    | "jsx"
                    | "ts"
                    | "tsx"
                    | "vue"
                    | "svelte"
                    | "go"
                    | "java"
                    | "kt"
                    | "c"
                    | "cpp"
                    | "h"
                    | "hpp"
                    | "cs"
                    | "rb"
                    | "php"
                    | "swift"
                    | "scala"
                    | "lua"
                    | "dart"
                    | "sh"
                    | "ps1"
                    | "bat"
                    | "cmd"
                    | "json"
                    | "toml"
                    | "ini"
                    | "yaml"
                    | "yml"
                    | "xml"
                    | "html"
                    | "css"
                    | "scss"
                    | "sql"
                    | "gradle"
                    | "kts"
                    | "cfg"
                    | "conf"
                    | "properties"
            )
        )
    {
        return Err("二进制或非允许格式");
    }
    Ok(())
}

async fn bounded(mut r: reqwest::Response, limit: usize) -> Result<Vec<u8>, String> {
    let mut buf = Vec::new();
    while let Some(chunk) = r.chunk().await.map_err(|_| BAD)? {
        if buf.len() + chunk.len() > limit {
            return Err("仓库树或文件过大。".into());
        }
        buf.extend_from_slice(&chunk);
    }
    Ok(buf)
}

struct Snapshot {
    commit: String,
    files: Vec<Value>,
    truncated: bool,
}

impl GitHub {
    async fn docs_tree(&self, repo: &str, rev: &str) -> Result<Snapshot, String> {
        if rev != "HEAD"
            && (!(7..=40).contains(&rev.len()) || !rev.bytes().all(|b| b.is_ascii_hexdigit()))
        {
            return Err("请提供提交 SHA 或 HEAD。".into());
        }
        let (row, _) = self.resolve_commit(repo, rev, "?per_page=1").await?;
        let commit = sha(&row["sha"])?.to_owned();
        let tree = sha(&row["commit"]["tree"]["sha"])?;
        let resp = self
            .read(&format!("repos/{repo}/git/trees/{tree}?recursive=1"))
            .await?;
        let mut data: Value =
            serde_json::from_slice(&bounded(resp, 24 * 1024 * 1024).await?).map_err(|_| BAD)?;
        if data["sha"] != tree {
            return Err(BAD.into());
        }
        Ok(Snapshot {
            commit,
            truncated: data["truncated"].as_bool().ok_or(BAD)?,
            files: std::mem::take(data["tree"].as_array_mut().ok_or(BAD)?),
        })
    }

    async fn text_blob(&self, repo: &str, row: &Value) -> Result<Option<String>, String> {
        check(row)?;
        let id = sha(&row["sha"])?;
        let resp = self
            .read_as(
                &format!("repos/{repo}/git/blobs/{id}"),
                "application/vnd.github.raw+json",
            )
            .await?;
        let bytes = bounded(resp, LIMIT).await?;
        if row["size"] != bytes.len() {
            return Err(BAD.into());
        }
        Ok(String::from_utf8(bytes).ok().filter(|s| {
            !s.contains('\0')
                && !s.starts_with("version https://git-lfs.github.com/")
                && !SENSITIVE.is_match(s)
        }))
    }

    pub async fn read_snapshot(&self, q: Read) -> Result<Value, String> {
        if !safe(&q.path)
            || q.start_line < 1
            || q.end_line < q.start_line
            || q.end_line > LIMIT as i32
            || q.end_line - q.start_line >= 100
        {
            return Err("请核对相对路径与行范围，每次最多 100 行。".into());
        }
        let repo = q.repository;
        let snap = self.docs_tree(&repo, &q.revision).await?;
        let row = snap
            .files
            .iter()
            .find(|r| r["path"] == q.path)
            .ok_or("当前仓库树中未核实该路径。")?;
        let text = self
            .text_blob(&repo, row)
            .await?
            .ok_or("非允许的文本文件。")?;
        let lines: Vec<_> = text.lines().collect();
        let range = lines
            .get(q.start_line as usize - 1..q.end_line as usize)
            .ok_or_else(|| format!("行范围越界，文件共 {} 行。", lines.len()))?;
        if range.iter().map(|s| s.len()).sum::<usize>() > 12000 {
            return Err("内容过长，请缩小行范围。".into());
        }
        let rows: Vec<_> = range
            .iter()
            .enumerate()
            .map(|(i, s)| json!({"number":i+q.start_line as usize,"text":s}))
            .collect();
        let url = format!(
            "https://github.com/{repo}/blob/{}/{}#L{}-L{}",
            snap.commit,
            path(&q.path)?,
            q.start_line,
            q.end_line
        );
        Ok(
            json!({"repository":repo,"sha":snap.commit,"path":q.path,"source_url":url,"lines":rows,"line_count":lines.len(),"incomplete":false,"meta":metadata(1,false)}),
        )
    }

    pub async fn search_snapshot(&self, q: Search, docs: bool) -> Result<Value, String> {
        page_suffix(q.page)?;
        if q.query.trim().is_empty()
            || q.query.chars().count() > 128
            || q.query.chars().any(char::is_control)
            || !q.prefix.is_empty() && !safe(&q.prefix)
        {
            return Err("请检查检索词及仓库路径。".into());
        }
        let repo = q.repository;
        let mut snap = self.docs_tree(&repo, &q.revision).await?;
        let term = q.query.to_lowercase();
        let mut skipped = Vec::new();
        let mut excluded = 0;
        snap.files.retain(|row| {
            let Some(p) = row["path"].as_str() else {
                return false;
            };
            if row["type"] == "tree"
                || !p.starts_with(&q.prefix)
                || doc(&p.to_ascii_lowercase()) != docs
            {
                return false;
            }
            if let Err(reason) = check(row) {
                excluded += 1;
                if skipped.len() < 12 {
                    skipped.push(
                        json!({"path":p.chars().take(180).collect::<String>(),"reason":reason}),
                    )
                }
                return false;
            }
            true
        });
        snap.files.sort_by_cached_key(|r| {
            let p = r["path"].as_str().unwrap().to_lowercase();
            let f = p.rsplit('/').next().unwrap();
            (
                !p.contains(&term),
                !(f.starts_with("readme")
                    || f.starts_with("contributing")
                    || matches!(
                        f,
                        "package.json"
                            | "pyproject.toml"
                            | "cargo.toml"
                            | "makefile"
                            | "main.py"
                            | "main.rs"
                            | "main.go"
                            | "index.ts"
                            | "main.ts"
                    )),
                p.len(),
                p,
            )
        });
        let start = (q.page as usize - 1) * PAGE;
        let more = snap.files.len() > start + PAGE;
        let mut scanned = Vec::new();
        let mut matches = Vec::new();
        let mut clipped = false;
        let base = format!("https://github.com/{repo}/blob/{}/", snap.commit);
        for chunk in snap
            .files
            .iter()
            .skip(start)
            .take(PAGE)
            .collect::<Vec<_>>()
            .chunks(4)
        {
            let mut jobs = tokio::task::JoinSet::new();
            for &row in chunk {
                let (client, repo, row) = (self.clone(), repo.clone(), row.clone());
                jobs.spawn(async move {
                    let text = client.text_blob(&repo, &row).await;
                    (row, text)
                });
            }
            let mut results = Vec::new();
            while let Some(job) = jobs.join_next().await {
                results.push(job.map_err(|_| BAD)?)
            }
            results.sort_by(|a, b| a.0["path"].as_str().cmp(&b.0["path"].as_str()));
            for (row, result) in results {
                let p = row["path"].as_str().ok_or(BAD)?;
                let Some(text) = result? else {
                    excluded += 1;
                    skipped.push(json!({"path":p,"reason":"二进制、敏感内容或非 UTF-8"}));
                    continue;
                };
                scanned.push(json!({"path":p,"lines":text.lines().count()}));
                let mut heading = "";
                let mut count = 0;
                let lines: Vec<_> = text.lines().collect();
                for (i, line) in lines.iter().enumerate() {
                    if docs && line.starts_with('#') {
                        heading = line.trim_start_matches('#').trim()
                    }
                    if !line.to_lowercase().contains(&term)
                        && !(i == 0 && p.to_lowercase().contains(&term))
                    {
                        continue;
                    }
                    if count >= 3 || matches.len() >= 12 {
                        clipped = true;
                        break;
                    }
                    let mut end = i + 1;
                    while docs
                        && end < lines.len()
                        && end < i + 4
                        && !lines[end].trim().is_empty()
                        && !lines[end].starts_with('#')
                    {
                        end += 1
                    }
                    let paragraph = lines[i..end].join("\n");
                    clipped |= paragraph.chars().count() > 600;
                    let url = format!("{base}{}#L{}-L{end}", path(p)?, i + 1);
                    matches.push(json!({"path":p,"section":heading.chars().take(120).collect::<String>(),"start_line":i+1,"end_line":end,"text":paragraph.chars().take(600).collect::<String>(),"source_url":url}));
                    count += 1;
                }
            }
        }
        Ok(
            json!({"repository":repo,"sha":snap.commit,"query":q.query,"prefix":q.prefix,"scope":if docs{"docs"}else{"code"},
           "source_url":format!("https://github.com/{repo}/tree/{}",snap.commit),
           "matches":matches,"scanned":scanned,"eligible":snap.files.len(),"skipped":skipped,"excluded":excluded,
           "tree_truncated":snap.truncated,"incomplete":more || snap.truncated || clipped || excluded>0 || q.page>1,"meta":metadata(q.page,more)}),
        )
    }
}

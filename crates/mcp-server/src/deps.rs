//! Read immutable repository files as data. Never run a package manager or follow URLs in a lock.
mod graph;
mod locks;
mod npm;
mod osv;
use super::{GitHub, PrQuery, first_page, metadata, selection};
pub use osv::AdvisoryQuery;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::BTreeMap;

const INVALID: &str = "清单或锁文件格式无效、过大或不受支持，无法可靠解析依赖。";
const PAGE: usize = 20;

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct InspectQuery {
    repository: String,
    #[schemars(length(min = 7, max = 40))]
    sha: String,
    #[schemars(length(min = 1, max = 1024))]
    manifest_path: String,
    #[serde(default)]
    #[schemars(length(max = 214))]
    package_name: String,
    #[serde(default = "first_page")]
    #[schemars(range(min = 1, max = 10000))]
    page: i32,
}
#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct DiffQuery {
    repository: String,
    #[schemars(length(min = 1, max = 1024))]
    manifest_path: String,
    #[serde(default)]
    #[schemars(length(max = 40))]
    base_sha: String,
    #[serde(default)]
    #[schemars(length(max = 40))]
    head_sha: String,
    #[serde(default)]
    #[schemars(range(min = 0, max = 2147483647))]
    pr_number: i32,
    #[serde(default = "first_page")]
    #[schemars(range(min = 1, max = 10000))]
    page: i32,
}

fn layout(path: &str) -> Result<(&str, String), String> {
    selection::path(path)?;
    if path.contains('\\') {
        return Err(INVALID.into());
    }
    let file = path.rsplit('/').next().unwrap();
    let (ecosystem, lock) = match file {
        "package.json" => ("npm", "package-lock.json"),
        "pyproject.toml" => ("PyPI", "uv.lock"),
        "Cargo.toml" => ("crates.io", "Cargo.lock"),
        _ => {
            return Err(
                "不支持的清单格式，请指定 package.json、pyproject.toml 或 Cargo.toml。".into(),
            );
        }
    };
    Ok((
        ecosystem,
        format!("{}{lock}", &path[..path.len() - file.len()]),
    ))
}

async fn bounded(mut response: reqwest::Response, limit: usize) -> Result<String, String> {
    let mut data = Vec::new();
    while let Some(chunk) = response.chunk().await.map_err(|_| "读取响应失败。")? {
        if data.len() + chunk.len() > limit {
            return Err(INVALID.into());
        }
        data.extend_from_slice(&chunk);
    }
    String::from_utf8(data).map_err(|_| INVALID.into())
}

struct Snapshot {
    rows: BTreeMap<String, graph::Dependency>,
    sources: Value,
}
fn page<T: Serialize>(rows: Vec<T>, number: i32) -> (Value, Value, bool) {
    let start = (number as usize - 1) * PAGE;
    let more = rows.len() > start + PAGE;
    let mut meta = metadata(number, more);
    meta["total"] = json!(rows.len());
    let page = rows.into_iter().skip(start).take(PAGE).collect::<Vec<_>>();
    (json!(page), meta, more)
}
fn valid_sha(s: &str) -> bool {
    (7..=40).contains(&s.len()) && s.bytes().all(|b| b.is_ascii_hexdigit())
}
impl GitHub {
    async fn dependency_sha(&self, repo: &str, reference: &str) -> Result<String, String> {
        if !valid_sha(reference) {
            return Err("请提供 7 到 40 位提交 SHA。".into());
        }
        if reference.len() == 40 {
            return Ok(reference.to_ascii_lowercase());
        }
        let (row, _) = self.resolve_commit(repo, reference, "?per_page=1").await?;
        Ok(selection::sha(&row["sha"])?.to_owned())
    }
    async fn dependency_file(&self, repo: &str, sha: &str, file: &str) -> Result<String, String> {
        let endpoint = format!("repos/{repo}/contents/{}?ref={sha}", selection::path(file)?);
        let response = self
            .read_as(&endpoint, "application/vnd.github.raw+json")
            .await
            .map_err(|e| {
                if e.starts_with("GitHub HTTP 404") {
                    format!("GitHub HTTP 404：缺少文件或版本不可用 {file} @ {sha}")
                } else {
                    e
                }
            })?;
        bounded(response, 4 * 1024 * 1024).await
    }

    async fn snapshot(&self, repo: &str, sha: &str, path: &str) -> Result<Snapshot, String> {
        let (ecosystem, mut lock_path) = layout(path)?;
        let manifest = self.dependency_file(repo, sha, path).await?;
        let mut lock = self.dependency_file(repo, sha, &lock_path).await;
        if ecosystem == "crates.io"
            && lock_path != "Cargo.lock"
            && lock
                .as_ref()
                .is_err_and(|e| e.starts_with("GitHub HTTP 404"))
        {
            lock_path = "Cargo.lock".into();
            lock = self.dependency_file(repo, sha, &lock_path).await;
        }
        let lock = lock?;
        let mut files = vec![path.to_string(), lock_path];
        let graph = if ecosystem == "npm" {
            npm::parse(&manifest, &lock)?
        } else {
            let doc = locks::document(&manifest)?;
            let mut manifests = vec![];
            if ecosystem == "crates.io"
                && let Some(members) = doc["workspace"]["members"].as_array()
            {
                if members.len() > 16 {
                    return Err("工作区过大，请指定成员 Cargo.toml。".into());
                }
                for member in members {
                    let dir = member
                        .as_str()
                        .filter(|m| !m.contains(['*', '?', '[', '\\']))
                        .ok_or(INVALID)?;
                    let file = format!(
                        "{}{dir}/Cargo.toml",
                        path.strip_suffix("Cargo.toml").unwrap()
                    );
                    manifests.push(locks::document(
                        &self.dependency_file(repo, sha, &file).await?,
                    )?);
                    files.push(file);
                }
            }
            if doc.get("package").is_some() || ecosystem == "PyPI" {
                manifests.push(doc);
            }
            if manifests.is_empty() {
                return Err(INVALID.into());
            }
            locks::parse(&manifests, &lock, ecosystem == "PyPI")?
        };
        let sources = files
            .iter()
            .map(|p| {
                Ok(format!(
                    "https://github.com/{repo}/blob/{sha}/{}",
                    selection::path(p)?
                ))
            })
            .collect::<Result<Vec<_>, String>>()?;
        Ok(Snapshot {
            rows: graph.walk()?,
            sources: json!(sources),
        })
    }
    pub async fn inspect_dependencies(&self, q: InspectQuery) -> Result<Value, String> {
        let (eco, _) = layout(&q.manifest_path)?;
        super::page_suffix(q.page)?;
        if q.package_name.len() > 214 || q.package_name.chars().any(char::is_whitespace) {
            return Err("包名无效。".into());
        }
        self.ensure_public(&q.repository).await?;
        let sha = self.dependency_sha(&q.repository, &q.sha).await?;
        let snapshot = self.snapshot(&q.repository, &sha, &q.manifest_path).await?;
        let name = if eco == "PyPI" {
            locks::normalize(&q.package_name)
        } else {
            q.package_name.clone()
        };
        let rows = snapshot
            .rows
            .into_values()
            .filter(|r| {
                if name.is_empty() {
                    r.direct
                } else {
                    r.name == name
                }
            })
            .collect::<Vec<_>>();
        let partial = rows
            .iter()
            .any(|r| r.version.is_none() || r.chains.len() < r.modules.len());
        let (rows, mut meta, more) = page(rows, q.page);
        meta["data_version"] = json!(sha);
        Ok(
            json!({"repository":q.repository,"sha":sha,"manifest_path":q.manifest_path,"ecosystem":eco,
            "package_name":q.package_name,"source_url":snapshot.sources[0],"sources":snapshot.sources,
            "dependencies":rows,"meta":meta,"incomplete":partial||more}),
        )
    }

    pub async fn diff_lockfile(&self, q: DiffQuery) -> Result<Value, String> {
        let (eco, _) = layout(&q.manifest_path)?;
        super::page_suffix(q.page)?;
        let repo = &q.repository;
        let (base, head) = match q.pr_number {
            0 if valid_sha(&q.base_sha) && valid_sha(&q.head_sha) => {
                self.ensure_public(repo).await?;
                (
                    self.dependency_sha(repo, &q.base_sha).await?,
                    self.dependency_sha(repo, &q.head_sha).await?,
                )
            }
            n if n > 0 && q.base_sha.is_empty() && q.head_sha.is_empty() => {
                let (pr, _) = self
                    .overview(PrQuery {
                        repository: repo.clone(),
                        pr_number: n,
                    })
                    .await?;
                (
                    selection::sha(&pr["overview"]["base_sha"])?.to_owned(),
                    selection::sha(&pr["overview"]["head_sha"])?.to_owned(),
                )
            }
            _ => return Err("请指定一个 PR 编号或一对提交 SHA，不能混用。".into()),
        };
        let before = self.snapshot(repo, &base, &q.manifest_path).await?;
        let after = self.snapshot(repo, &head, &q.manifest_path).await?;
        let partial = before
            .rows
            .values()
            .chain(after.rows.values())
            .any(|r| r.version.is_none() || r.chains.len() < r.modules.len());
        let changes = graph::changes(before.rows, after.rows);
        let status = if !changes.is_empty() {
            "changed"
        } else if partial {
            "unknown"
        } else {
            "unchanged"
        };
        let (changes, mut meta, more) = page(changes, q.page);
        meta["data_version"] = json!({"base":base,"head":head});
        Ok(
            json!({"repository":repo,"pr_number":q.pr_number,"manifest_path":q.manifest_path,"ecosystem":eco,
            "base_sha":base,"head_sha":head,"status":status,"changes":changes,
            "source_url":format!("https://github.com/{repo}/compare/{base}...{head}"),
            "sources":{"base":before.sources,"head":after.sources},"meta":meta,"incomplete":partial||more}),
        )
    }
}

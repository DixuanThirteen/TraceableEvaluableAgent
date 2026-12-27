use super::*;
use graph::{Edge, Graph, Node};

pub(super) fn document(text: &str) -> Result<Value, String> {
    toml::from_str(text).map_err(|_| INVALID.into())
}
pub(super) fn normalize(name: &str) -> String {
    name.split(['-', '_', '.'])
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join("-")
        .to_ascii_lowercase()
}

fn declarations(manifest: &Value, uv: bool) -> Result<Vec<(String, String, String)>, String> {
    let mut out = vec![];
    if uv {
        let mut groups = vec![
            ("dependencies", &manifest["project"]["dependencies"]),
            ("dev", &manifest["tool"]["uv"]["dev-dependencies"]),
        ];
        for section in [
            &manifest["dependency-groups"],
            &manifest["project"]["optional-dependencies"],
        ] {
            if let Some(map) = section.as_object() {
                groups.extend(map.iter().map(|(k, v)| (k.as_str(), v)));
            }
        }
        for (group, list) in groups {
            if list.is_null() {
                continue;
            }
            for entry in list.as_array().ok_or(INVALID)? {
                if entry.get("include-group").is_some() {
                    continue;
                }
                let spec = entry.as_str().ok_or(INVALID)?.trim();
                let n = spec
                    .find(|c: char| !c.is_ascii_alphanumeric() && !"-_.".contains(c))
                    .unwrap_or(spec.len());
                if n == 0 {
                    return Err(INVALID.into());
                }
                out.push((
                    normalize(&spec[..n]),
                    spec[n..].trim().to_owned(),
                    group.to_owned(),
                ));
            }
        }
    } else {
        let mut sections = vec![manifest];
        if let Some(map) = manifest["target"].as_object() {
            sections.extend(map.values());
        }
        for section in sections {
            for group in ["dependencies", "build-dependencies", "dev-dependencies"] {
                if let Some(deps) = section.get(group) {
                    for (alias, dep) in deps.as_object().ok_or(INVALID)? {
                        let name = dep["package"].as_str().unwrap_or(alias);
                        let version = dep.as_str().or(dep["version"].as_str()).unwrap_or("");
                        out.push((name.to_owned(), version.to_owned(), group.to_owned()));
                    }
                }
            }
        }
    }
    Ok(out)
}

fn refs(pkg: &Value) -> Result<Vec<(String, Option<&str>)>, String> {
    let mut lists = vec![&pkg["dependencies"]];
    for key in ["dev-dependencies", "optional-dependencies"] {
        if let Some(groups) = pkg[key].as_object() {
            lists.extend(groups.values());
        }
    }
    let mut out = vec![];
    for list in lists {
        if list.is_null() {
            continue;
        }
        for dep in list.as_array().ok_or(INVALID)? {
            if let Some(s) = dep.as_str() {
                let mut parts = s.split_whitespace();
                out.push((
                    parts.next().ok_or(INVALID)?.to_owned(),
                    parts.next().filter(|v| !v.starts_with('(')),
                ));
            } else {
                out.push((
                    normalize(dep["name"].as_str().ok_or(INVALID)?),
                    dep["version"].as_str(),
                ));
            }
        }
    }
    Ok(out)
}

pub(super) fn parse(manifests: &[Value], lock: &str, uv: bool) -> Result<Graph, String> {
    let lock = document(lock)?;
    if !matches!(
        (uv, lock["version"].as_u64()),
        (true, Some(1)) | (false, Some(1..=4))
    ) {
        return Err("不支持的 uv 或 Cargo 锁文件格式。".into());
    }
    let packages = lock["package"].as_array().ok_or(INVALID)?;
    let mut ids: BTreeMap<String, Vec<(String, String)>> = BTreeMap::new();
    let mut graph = Graph::default();
    let mut keys = vec![];
    for pkg in packages {
        let name = pkg["name"].as_str().ok_or(INVALID)?;
        let name = if uv { normalize(name) } else { name.to_owned() };
        let version = pkg["version"].as_str().unwrap_or("");
        if name.is_empty() || name.len() > 214 || version.len() > 128 {
            return Err(INVALID.into());
        }
        let id = format!("{name}@{version}:{}", pkg["source"]);
        if id.len() > 1024 {
            return Err(INVALID.into());
        }
        ids.entry(name.clone())
            .or_default()
            .push((version.to_owned(), id.clone()));
        graph.nodes.insert(
            id.clone(),
            Node {
                name,
                version: (!version.is_empty()).then(|| version.to_owned()),
                edges: vec![],
            },
        );
        keys.push(id);
    }
    let lookup = |name: &str, version: Option<&str>| {
        ids.get(name)
            .into_iter()
            .flatten()
            .filter(|(v, _)| version.is_none_or(|wanted| wanted == v))
            .map(|(_, id)| id.clone())
            .collect::<Vec<_>>()
    };
    for (pkg, id) in packages.iter().zip(&keys) {
        let mut edges = vec![];
        for (name, version) in refs(pkg)? {
            let matches = lookup(&name, version);
            if matches.is_empty() {
                return Err(INVALID.into());
            }
            for id in matches {
                edges.push(Edge {
                    id,
                    range: String::new(),
                    group: String::new(),
                });
            }
        }
        graph.nodes.get_mut(id).unwrap().edges = edges;
    }
    for manifest in manifests {
        let section = if uv { "project" } else { "package" };
        let root = manifest[section]["name"].as_str().ok_or(INVALID)?;
        let root = if uv { normalize(root) } else { root.to_owned() };
        let local = packages.iter().find(|p| {
            p["name"] == root
                && (p["source"].is_null()
                    || p["source"].get("editable").is_some()
                    || p["source"].get("virtual").is_some())
        });
        let direct = local.map(refs).transpose()?.unwrap_or_default();
        for (name, range, group) in declarations(manifest, uv)? {
            let mut matches = vec![];
            for (_, version) in direct.iter().filter(|(n, _)| n == &name) {
                matches.extend(lookup(&name, *version));
            }
            if local.is_none() && lookup(&name, None).len() == 1 {
                matches = lookup(&name, None);
            }
            if matches.is_empty() {
                let id = format!("?{name}");
                graph.nodes.insert(
                    id.clone(),
                    Node {
                        name: name.clone(),
                        ..Default::default()
                    },
                );
                matches.push(id);
            }
            for id in matches {
                let group = if manifests.len() > 1 {
                    format!("{root}/{group}")
                } else {
                    group.clone()
                };
                graph.roots.push(Edge {
                    id,
                    range: range.clone(),
                    group,
                });
            }
        }
    }
    Ok(graph)
}

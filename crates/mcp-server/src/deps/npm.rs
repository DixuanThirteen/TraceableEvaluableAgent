use super::*;
use graph::{Edge, Graph, Node};

fn legacy(
    parent: &str,
    children: &Value,
    packages: &mut BTreeMap<String, Value>,
) -> Result<(), String> {
    for (name, entry) in children.as_object().ok_or(INVALID)? {
        let id = format!("{parent}node_modules/{name}");
        if let Some(deps) = entry.get("dependencies") {
            legacy(&format!("{id}/"), deps, packages)?;
        }
        packages.insert(id,json!({"version":entry["version"],"dependencies":entry.get("requires").cloned().unwrap_or(json!({}))}));
    }
    Ok(())
}

fn resolve(packages: &BTreeMap<String, Value>, mut dir: &str, name: &str) -> String {
    loop {
        let id = if dir.is_empty() {
            format!("node_modules/{name}")
        } else {
            format!("{dir}/node_modules/{name}")
        };
        if let Some(pkg) = packages.get(&id) {
            if pkg["link"] == true
                && let Some(target) = pkg["resolved"].as_str()
            {
                return target.to_string();
            }
            return id;
        }
        if dir.is_empty() {
            return id;
        }
        dir = dir
            .rsplit_once("/node_modules/")
            .map_or("", |(prefix, _)| prefix);
    }
}

fn edges(
    graph: &mut Graph,
    packages: &BTreeMap<String, Value>,
    dir: &str,
    entry: &Value,
) -> Result<Vec<Edge>, String> {
    let mut edges = vec![];
    for group in [
        "dependencies",
        "devDependencies",
        "optionalDependencies",
        "peerDependencies",
    ] {
        if group == "devDependencies" && dir.contains("node_modules/") {
            continue;
        }
        let Some(deps) = entry.get(group) else {
            continue;
        };
        for (name, spec) in deps.as_object().ok_or(INVALID)? {
            if name.is_empty() || name.len() > 214 || name.chars().any(char::is_control) {
                return Err(INVALID.into());
            }
            let id = resolve(packages, dir, name);
            if group == "peerDependencies"
                && entry["peerDependenciesMeta"][name]["optional"] == true
                && !packages.contains_key(&id)
            {
                continue;
            }
            graph.nodes.entry(id.clone()).or_insert_with(|| Node {
                name: name.clone(),
                ..Default::default()
            });
            edges.push(Edge {
                id,
                range: spec.as_str().ok_or(INVALID)?.to_string(),
                group: group.into(),
            });
        }
    }
    Ok(edges)
}

pub(super) fn parse(manifest: &str, lock: &str) -> Result<Graph, String> {
    let parse = |s: &str| {
        serde_json::from_str::<Value>(s.trim_start_matches('\u{feff}')).map_err(|_| INVALID)
    };
    let manifest = parse(manifest)?;
    if !manifest.is_object() {
        return Err(INVALID.into());
    }
    let lock = parse(lock)?;
    let mut packages = BTreeMap::new();
    match lock["lockfileVersion"].as_u64() {
        Some(1) => legacy("", &lock["dependencies"], &mut packages)?,
        Some(2 | 3) => {
            for (id, pkg) in lock["packages"].as_object().ok_or(INVALID)? {
                if !id.is_empty() {
                    packages.insert(id.clone(), pkg.clone());
                }
            }
        }
        _ => return Err("不支持的 npm 锁文件格式。".into()),
    }
    let mut graph = Graph::default();
    for (id, pkg) in &packages {
        if !pkg.is_object() || id.len() > 4096 {
            return Err(INVALID.into());
        }
        if pkg["link"] == true {
            continue;
        }
        let name = pkg["name"]
            .as_str()
            .unwrap_or_else(|| id.rsplit("node_modules/").next().unwrap());
        let version = pkg["version"]
            .as_str()
            .filter(|v| semver::Version::parse(v).is_ok())
            .map(str::to_string);
        let edges = edges(&mut graph, &packages, id, pkg)?;
        graph.nodes.insert(
            id.clone(),
            Node {
                name: name.into(),
                version,
                edges,
            },
        );
    }
    graph.roots = edges(&mut graph, &packages, "", &manifest)?;
    if manifest.get("workspaces").is_some() {
        for (id, pkg) in &packages {
            if pkg["link"] == true && !id.contains("/node_modules/") {
                let target = pkg["resolved"].as_str().ok_or(INVALID)?;
                if packages.contains_key(target) {
                    graph.roots.push(Edge {
                        id: target.into(),
                        range: String::new(),
                        group: "workspaces".into(),
                    });
                }
            }
        }
    }
    Ok(graph)
}

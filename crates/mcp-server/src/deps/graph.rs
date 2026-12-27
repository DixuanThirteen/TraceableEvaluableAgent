use super::*;
use std::collections::{BTreeSet, VecDeque};

#[derive(Default)]
pub(super) struct Graph {
    // A node is an installation location (npm) or a locked package ID (Cargo/uv).
    pub nodes: BTreeMap<String, Node>,
    pub roots: Vec<Edge>,
}
#[derive(Default)]
pub(super) struct Node {
    pub name: String,
    pub version: Option<String>,
    pub edges: Vec<Edge>,
}
pub(super) struct Edge {
    pub id: String,
    pub range: String,
    pub group: String,
}

#[derive(Serialize, Default, PartialEq)]
pub(super) struct Dependency {
    pub name: String,
    pub version: Option<String>,
    pub direct: bool,
    pub declared: BTreeSet<String>,
    pub groups: BTreeSet<String>,
    pub modules: BTreeSet<String>,
    pub chains: Vec<Vec<String>>,
}

impl Graph {
    // One shortest chain per direct importer. Shared subtrees and cycles are visited once
    // per importer, independently of the number of possible paths.
    pub fn walk(&self) -> Result<BTreeMap<String, Dependency>, String> {
        let mut rows = BTreeMap::new();
        let mut budget = 100_000usize;
        for root in &self.roots {
            let module = &self.nodes.get(&root.id).ok_or(INVALID)?.name;
            let mut queue = VecDeque::from([(root, vec![".".to_owned()])]);
            let mut seen = BTreeSet::from([&root.id]);
            while let Some((edge, mut chain)) = queue.pop_front() {
                let node = self.nodes.get(&edge.id).ok_or(INVALID)?;
                if chain.len() > 64
                    || node.name.is_empty()
                    || node.name.len() > 214
                    || node.version.as_ref().is_some_and(|v| v.len() > 128)
                    || edge.range.len() > 512
                {
                    return Err(INVALID.into());
                }
                let row = rows.entry(edge.id.clone()).or_insert_with(|| Dependency {
                    name: node.name.clone(),
                    version: node.version.clone(),
                    ..Default::default()
                });
                if chain.len() == 1 {
                    row.direct = true;
                    row.groups.insert(edge.group.clone());
                }
                if !edge.range.is_empty() {
                    row.declared.insert(declaration(&edge.range));
                }
                chain.push(format!(
                    "{}@{}",
                    node.name,
                    node.version.as_deref().unwrap_or("?")
                ));
                if row.modules.insert(module.clone()) {
                    if row.chains.len() < 8 {
                        row.chains.push(chain.clone());
                    } else if chain.len() == 2 {
                        // Always include the root declaration even for heavily shared packages.
                        row.chains[7] = chain.clone();
                    }
                }
                budget = budget
                    .checked_sub(node.edges.len() + 1)
                    .ok_or("依赖图过大，请缩小清单范围。")?;
                for child in &node.edges {
                    if seen.insert(&child.id) {
                        queue.push_back((child, chain.clone()));
                    } else if !child.range.is_empty()
                        && let Some(visited) = rows.get_mut(&child.id)
                    {
                        visited.declared.insert(declaration(&child.range));
                    }
                }
            }
        }
        Ok(rows)
    }
}

// A URL specifier may contain embedded credentials. It is never a version range.
fn declaration(spec: &str) -> String {
    if spec.contains("://") || spec.contains("git@") {
        "[外部地址已隐藏]".into()
    } else {
        spec.to_owned()
    }
}

fn order(a: &str, b: &str) -> Option<std::cmp::Ordering> {
    if let (Ok(a), Ok(b)) = (semver::Version::parse(a), semver::Version::parse(b)) {
        return Some(a.cmp_precedence(&b));
    }
    // Numeric Python releases can have a variable number of components.
    let parts = |v: &str| {
        v.split('.')
            .map(str::parse::<u64>)
            .collect::<Result<Vec<_>, _>>()
            .ok()
    };
    let (mut a, mut b) = (parts(a)?, parts(b)?);
    let n = a.len().max(b.len());
    a.resize(n, 0);
    b.resize(n, 0);
    Some(a.cmp(&b))
}

pub(super) fn changes(
    mut old: BTreeMap<String, Dependency>,
    mut new: BTreeMap<String, Dependency>,
) -> Vec<Value> {
    let mut output = vec![];
    let mut record = |from: Option<Dependency>, to: Option<Dependency>| {
        let kind = match (&from, &to) {
            (None, Some(_)) => "added",
            (Some(_), None) => "removed",
            (Some(a), Some(b)) if a.version == b.version => {
                if a.direct == b.direct
                    && a.declared == b.declared
                    && a.groups == b.groups
                    && a.modules == b.modules
                {
                    return;
                }
                "changed"
            }
            (Some(a), Some(b)) => match a
                .version
                .as_deref()
                .zip(b.version.as_deref())
                .and_then(|(a, b)| order(a, b))
            {
                Some(std::cmp::Ordering::Less) => "upgraded",
                Some(std::cmp::Ordering::Greater) => "downgraded",
                _ => "changed",
            },
            _ => return,
        };
        let modules: BTreeSet<_> = from.iter().chain(&to).flat_map(|r| &r.modules).collect();
        output.push(json!({"kind":kind,"name":from.as_ref().or(to.as_ref()).unwrap().name,"before":from,"after":to,"affected_modules":modules}));
    };
    // Pair stable locations first, then only unambiguous remaining versions of a name.
    for key in old.keys().cloned().collect::<Vec<_>>() {
        if new.get(&key).is_some_and(|r| r.name == old[&key].name) {
            record(old.remove(&key), new.remove(&key));
        }
    }
    let mut unmatched: BTreeMap<String, (Vec<_>, Vec<_>)> = BTreeMap::new();
    for row in old.into_values() {
        unmatched.entry(row.name.clone()).or_default().0.push(row);
    }
    for row in new.into_values() {
        unmatched.entry(row.name.clone()).or_default().1.push(row);
    }
    for (mut a, mut b) in unmatched.into_values() {
        if a.len() == 1 && b.len() == 1 {
            record(a.pop(), b.pop());
        }
        for r in a {
            record(Some(r), None);
        }
        for r in b {
            record(None, Some(r));
        }
    }
    output.sort_by(|a, b| a["name"].as_str().cmp(&b["name"].as_str()));
    output
}

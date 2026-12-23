use super::Snapshot;

const VARIABLES: [&str; 3] = ["LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY"];

pub(crate) struct Environment {
    pub(super) config: Snapshot,
    pub(super) origin: &'static str,
}

impl Environment {
    // 在创建 WebView 前一次性读取，进程变量与 .env 分开解析，绝不逐字段覆盖。
    pub(crate) fn at_startup() -> Option<Self> {
        let values = VARIABLES.map(std::env::var_os);
        if values.iter().any(Option::is_some) {
            #[cfg(windows)]
            for name in VARIABLES {
                // SAFETY: Windows 支持修改进程环境，且此时尚未启动 Tauri 和其他线程。
                unsafe { std::env::remove_var(name) };
            }
            let [url, model, key] = values;
            return Some(Self {
                config: Snapshot::from_parts(url?.to_str()?, model?.to_str()?, key?.to_str()?)
                    .ok()?,
                origin: "process",
            });
        }
        if tauri::is_dev() {
            let path = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../.env");
            return Some(Self {
                config: from_dotenv(&std::fs::read_to_string(path).ok()?)?,
                origin: "dotenv",
            });
        }
        None
    }
}

// 仅读取示例文件中的三项字面量，避免把 .env 中的凭据注入 Vite、构建工具或子进程。
fn from_dotenv(text: &str) -> Option<Snapshot> {
    let mut values = [None; 3];
    for line in text.trim_start_matches('\u{feff}').lines() {
        let line = line.trim();
        let Some((name, value)) = line.strip_prefix("export ").unwrap_or(line).split_once('=')
        else {
            continue;
        };
        let Some(index) = VARIABLES.iter().position(|k| *k == name.trim()) else {
            continue;
        };
        let value = value.trim();
        values[index] = Some(match value.chars().next()? {
            quote @ ('\'' | '"' | '\x60') => value[1..].split_once(quote)?.0,
            _ => value.split('#').next()?.trim(),
        });
    }
    let [url, model, key] = values;
    Snapshot::from_parts(url?, model?, key?).ok()
}

#[test]
fn reads_only_complete_dotenv_sets() {
    let sample = "LLM_BASE_URL=https://local.test/v1\nLLM_MODEL=\"model\" # comment\n";
    assert!(from_dotenv(sample).is_none());
    let snapshot = from_dotenv(&format!("{sample}LLM_API_KEY='test-key#01'")).unwrap();
    assert_eq!(snapshot.model, "model");
    assert!(snapshot.api_key == "test-key#01");
}

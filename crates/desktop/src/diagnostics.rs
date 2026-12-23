//! 仅从编译信息与本地文件存在性构造诊断。完整数据目录只出现在本机界面。
use crate::bridge::Agent;
use serde::Serialize;
use std::{env::consts, fs::File, io::Write, path::Path};
use tauri::{AppHandle, Manager, State};
use uuid::Uuid;

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct Diagnostics {
    os: &'static str,
    arch: &'static str,
    mode: &'static str,
    agent_available: bool,
    mcp_available: bool,
    history_exists: bool,
}

// 导出仅序列化这个白名单，避免后续关于页增加的本机信息被连带导出。
#[derive(Serialize)]
struct Report {
    name: &'static str,
    version: &'static str,
    diagnostics: Diagnostics,
}

impl Report {
    fn collect(agent: &Agent) -> Self {
        let (runtime, mcp) = agent.runtime_files();
        Self {
            name: "TraceableEvaluableAgent",
            version: env!("CARGO_PKG_VERSION"),
            diagnostics: Diagnostics {
                os: consts::OS,
                arch: consts::ARCH,
                mode: match agent {
                    Agent::Development { .. } => "development",
                    Agent::Installed { .. } => "installed",
                },
                agent_available: runtime.is_file(),
                mcp_available: mcp.is_file(),
                history_exists: agent.data_dir().join("history.sqlite3").is_file(),
            },
        }
    }

    fn export(&self, downloads: &Path, id: Uuid) -> Result<String, &'static str> {
        let bytes = serde_json::to_vec_pretty(self).map_err(|_| "无法生成诊断信息。")?;
        let path = downloads.join(format!("TraceAgent-diagnostics-{id}.json"));
        // 即使重名也不覆盖文件。错误只给出处理建议，避免回显系统路径。
        let mut file =
            File::create_new(&path).map_err(|_| "无法创建诊断文件，请检查下载目录及写入权限。")?;
        if file
            .write_all(&bytes)
            .and_then(|_| file.sync_all())
            .is_err()
        {
            drop(file);
            let _ = std::fs::remove_file(&path);
            return Err("无法写入诊断文件，请检查下载目录剩余空间。");
        }
        Ok(path.to_string_lossy().into_owned())
    }
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct AppInfo {
    #[serde(flatten)]
    report: Report,
    data_dir: String,
}

impl AppInfo {
    fn collect(agent: &Agent) -> Self {
        Self {
            report: Report::collect(agent),
            data_dir: agent.data_dir().to_string_lossy().into_owned(),
        }
    }
}

#[tauri::command]
pub(crate) fn get_app_info(agent: State<'_, Agent>) -> AppInfo {
    AppInfo::collect(&agent)
}

#[tauri::command]
pub(crate) async fn export_diagnostics(
    app: AppHandle,
    agent: State<'_, Agent>,
) -> Result<String, &'static str> {
    let downloads = app
        .path()
        .download_dir()
        .map_err(|_| "无法定位下载目录。")?;
    Report::collect(&agent).export(&downloads, Uuid::new_v4())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use std::{fs, path::PathBuf};

    struct TempDir(PathBuf);

    impl TempDir {
        fn new() -> Self {
            let dir = std::env::temp_dir().join(format!("诊断测试-{}", Uuid::new_v4()));
            fs::create_dir(&dir).unwrap();
            Self(dir)
        }
    }

    impl Drop for TempDir {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn long_unicode_data_path_is_local_only_and_no_files_are_created_on_read() {
        let root = TempDir::new();
        let data = root.0.join("含空格的 用户资料/".repeat(32));
        let agent = Agent::Development { data: data.clone() };
        let view = json!(AppInfo::collect(&agent));
        assert_eq!(view["dataDir"], data.to_string_lossy().as_ref());
        assert_eq!(view["diagnostics"]["mode"], "development");
        assert_eq!(view["diagnostics"]["historyExists"], false);
        assert!(!data.exists());
        let export = Report::collect(&agent)
            .export(&root.0, Uuid::new_v4())
            .unwrap();
        assert!(!fs::read_to_string(export).unwrap().contains("用户资料"));
    }

    #[test]
    fn export_contains_only_runtime_flags_and_build_information() {
        let root = TempDir::new();
        let data = root.0.join("test-account");
        fs::create_dir(&data).unwrap();
        fs::write(data.join("history.sqlite3"), "private question").unwrap();
        fs::write(data.join("model-profiles.json"), "secret-api-key").unwrap();
        let resources = root.0.join("应用 安装目录");
        fs::create_dir_all(resources.join("runtime/agent")).unwrap();
        fs::write(resources.join("runtime/agent/traceable-agent.exe"), []).unwrap();
        let agent = Agent::Installed {
            data,
            resources: resources.clone(),
        };
        let report = Report::collect(&agent);
        let file = report.export(&root.0, Uuid::new_v4()).unwrap();
        assert_eq!(Path::new(&file).parent(), Some(root.0.as_path()));
        let exported: serde_json::Value = serde_json::from_slice(&fs::read(file).unwrap()).unwrap();
        assert_eq!(
            exported,
            json!({
                "name": "TraceableEvaluableAgent",
                "version": env!("CARGO_PKG_VERSION"),
                "diagnostics": {
                    "os": consts::OS, "arch": consts::ARCH, "mode": "installed",
                    "agentAvailable": true, "mcpAvailable": false, "historyExists": true
                }
            })
        );
        fs::write(resources.join("runtime/traceable-mcp-server.exe"), []).unwrap();
        assert!(Report::collect(&agent).diagnostics.mcp_available);
    }

    #[test]
    fn collisions_preserve_existing_files_and_errors_omit_private_paths() {
        let root = TempDir::new();
        let report = Report::collect(&Agent::Development {
            data: root.0.clone(),
        });
        let id = Uuid::new_v4();
        let first = report.export(&root.0, id).unwrap();
        fs::write(&first, "user-owned").unwrap();
        assert!(report.export(&root.0, id).is_err());
        assert_eq!(fs::read_to_string(first).unwrap(), "user-owned");
        let error = report
            .export(&root.0.join("private-directory"), id)
            .unwrap_err();
        assert!(!error.contains("private-directory"));
        assert!(!error.contains(&*root.0.to_string_lossy()));
    }
}

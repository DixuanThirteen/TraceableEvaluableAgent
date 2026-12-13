use std::{path::Path, process::Command}; //两个标准库，path（文件系统路径的借用引用） 和 command（创建子进程的构建器）
use std::{io::Write, process::Stdio}; //

// 定义返回给前端的数据结构
#[derive(serde::Serialize)]
struct AppInfo {
    name: String,
    version: String,
}

// 将这个函数声明为 Tauri 命令
#[tauri::command]
fn get_app_info() -> AppInfo {
    AppInfo {
        name: "TraceableEvaluableAgent".to_string(),
        version: env!("CARGO_PKG_VERSION").to_string(),
    }
}

// LLM回复结构
#[derive(serde::Deserialize, serde::Serialize)]
struct LlmReply {
    answer: String,
}

// 运行llm,得到llm返回
fn run_llm(prompt: String) -> Result<LlmReply, String> {
    // 脚本路径
    let app_dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../app");
    let python = app_dir.join(".venv/Scripts/python.exe");
    let script = app_dir.join("src/traceable_agent/llm_chat.py");

    // 用户输入的提示词
    let request = serde_json::json!({ "prompt": prompt }).to_string();

    // python进程调用
    let mut child = Command::new(&python)
        .args(["-I", "-X", "utf8"])
        .arg(script)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|error| format!("无法启动 Python：{error}"))?;

    let mut stdin = child.stdin.take().ok_or("无法打开 Python 的标准输入")?;
    let write_result = stdin.write_all(request.as_bytes());
    drop(stdin);

    let output = child
        .wait_with_output()
        .map_err(|error| format!("等待 Python 回复时出错：{error}"))?;

    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        return Err(format!("Python 调用失败：{}", stderr.trim()));
    }

    write_result.map_err(|error| format!("无法把问题发给 Python：{error}"))?;

    serde_json::from_slice(&output.stdout)
        .map_err(|error| format!("无法解析 Python 返回的答案：{error}"))
}

// ask_llm函数调用声明为tauri命令
#[tauri::command]
async fn ask_llm(prompt: String) -> Result<LlmReply, String> {
    tauri::async_runtime::spawn_blocking(move || run_llm(prompt))
        .await
        .map_err(|error| format!("模型后台任务失败：{error}"))?
}


fn main() {
    tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![get_app_info, ask_llm])   //注册前端可调用的命令
        .run(tauri::generate_context!())
        .expect("启动桌面应用失败");
}

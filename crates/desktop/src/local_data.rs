use crate::bridge::Agent;
use serde_json::{Value, json};
use tauri::State;

#[cfg(windows)]
fn choose_source(window: tauri::WebviewWindow) -> Result<Option<String>, String> {
    use windows_sys::Win32::UI::Controls::Dialogs::{
        CommDlgExtendedError, GetOpenFileNameW, OFN_FILEMUSTEXIST, OFN_NOCHANGEDIR,
        OFN_PATHMUSTEXIST, OPENFILENAMEW,
    };

    let mut buffer = vec![0u16; 32768];
    let mut dialog = OPENFILENAMEW {
        lStructSize: size_of::<OPENFILENAMEW>() as u32,
        hwndOwner: window.hwnd().map_err(|_| "无法获取当前窗口。")?.0,
        lpstrFilter: windows_sys::w!("SQLite 历史库\0*.sqlite3;*.sqlite;*.db\0"),
        lpstrTitle: windows_sys::w!("选择要导入的历史库"),
        lpstrFile: buffer.as_mut_ptr(),
        nMaxFile: buffer.len() as u32,
        Flags: OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST | OFN_NOCHANGEDIR,
        ..Default::default()
    };
    // 所有指针在同步系统对话框返回前保持有效，文件名缓冲区以 UTF-16 单元计长。
    if unsafe { GetOpenFileNameW(&mut dialog) } == 0 {
        return if unsafe { CommDlgExtendedError() } == 0 {
            Ok(None)
        } else {
            Err("无法打开文件选择窗口。".into())
        };
    }
    let end = buffer
        .iter()
        .position(|&c| c == 0)
        .ok_or("文件路径过长。")?;
    Ok(Some(
        String::from_utf16(&buffer[..end]).map_err(|_| "文件路径无效。")?,
    ))
}

#[tauri::command]
pub async fn save_changelog(
    window: tauri::WebviewWindow,
    markdown: String,
) -> Result<bool, String> {
    #[cfg(windows)]
    {
        tauri::async_runtime::spawn_blocking(move || {
            use windows_sys::Win32::UI::Controls::Dialogs::{
                CommDlgExtendedError, GetSaveFileNameW, OFN_NOCHANGEDIR, OFN_OVERWRITEPROMPT,
                OFN_PATHMUSTEXIST, OPENFILENAMEW,
            };
            let mut buffer = vec![0u16; 32768];
            for (slot, c) in buffer.iter_mut().zip("CHANGELOG.md".encode_utf16()) {
                *slot = c;
            }
            let mut dialog = OPENFILENAMEW {
                lStructSize: size_of::<OPENFILENAMEW>() as u32,
                hwndOwner: window.hwnd().map_err(|_| "无法获取当前窗口。")?.0,
                lpstrFilter: windows_sys::w!("Markdown\0*.md\0"),
                lpstrDefExt: windows_sys::w!("md"),
                lpstrTitle: windows_sys::w!("保存发布说明"),
                lpstrFile: buffer.as_mut_ptr(),
                nMaxFile: buffer.len() as u32,
                Flags: OFN_OVERWRITEPROMPT | OFN_PATHMUSTEXIST | OFN_NOCHANGEDIR,
                ..Default::default()
            };
            // Buffer and owner remain valid throughout the blocking native dialog.
            if unsafe { GetSaveFileNameW(&mut dialog) } == 0 {
                return if unsafe { CommDlgExtendedError() } == 0 {
                    Ok(false)
                } else {
                    Err("无法打开保存窗口。".into())
                };
            }
            let end = buffer
                .iter()
                .position(|&c| c == 0)
                .ok_or("文件路径过长。")?;
            let path = String::from_utf16(&buffer[..end]).map_err(|_| "文件路径无效。")?;
            if !path.to_lowercase().ends_with(".md") {
                return Err("请使用 .md 文件扩展名。".into());
            }
            std::fs::write(path, markdown).map_err(|_| "无法保存发布说明。")?;
            Ok(true)
        })
        .await
        .map_err(|_| "无法保存发布说明。")?
    }
    #[cfg(not(windows))]
    {
        let _ = (window, markdown);
        Err("请在 Windows 桌面版中保存。".into())
    }
}

#[tauri::command]
pub async fn manage_data(
    agent: State<'_, Agent>,
    window: tauri::WebviewWindow,
    mut request: Value,
) -> Result<Value, String> {
    let fields = request.as_object_mut().ok_or("数据操作无效。")?;
    fields.insert("action".into(), json!("local_data"));
    fields.remove("source");
    if fields.get("operation") == Some(&json!("import")) {
        if !matches!(
            fields.get("policy").and_then(Value::as_str),
            Some("abort" | "skip")
        ) {
            return Err("请选择冲突处理方式。".into());
        }
        #[cfg(windows)]
        {
            let file = tauri::async_runtime::spawn_blocking(move || choose_source(window))
                .await
                .map_err(|_| "无法选择历史库。")??;
            let Some(path) = file else {
                return Ok(json!({"cancelled":true}));
            };
            fields.insert("source".into(), json!(path));
        }
        #[cfg(not(windows))]
        {
            let _ = window;
            return Err("请在 Windows 桌面版中选择历史库。".into());
        }
    }
    agent.read(request).await
}

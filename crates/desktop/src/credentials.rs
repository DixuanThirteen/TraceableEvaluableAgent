// 仅由桌面端生成凭据引用。前端只能操作配置 ID，不能指定或枚举 Windows 凭据。
pub(crate) trait Vault: Send + Sync {
    fn get(&self, target: &str) -> Result<Option<String>, String>;
    fn put(&self, target: &str, key: &str) -> Result<(), String>;
    fn remove(&self, target: &str) -> Result<(), String>;
}

pub(crate) struct WindowsVault;

#[cfg(windows)]
mod windows {
    use super::{Vault, WindowsVault};
    use windows_sys::Win32::{
        Foundation::{ERROR_NOT_FOUND, GetLastError},
        Security::Credentials::{
            CRED_MAX_CREDENTIAL_BLOB_SIZE, CRED_PERSIST_LOCAL_MACHINE, CRED_TYPE_GENERIC,
            CREDENTIALW, CredDeleteW, CredFree, CredReadW, CredWriteW,
        },
    };

    fn target_name(target: &str) -> Result<Vec<u16>, String> {
        if target.is_empty() || target.contains('\0') {
            return Err("凭据引用无效。".into());
        }
        Ok(target.encode_utf16().chain([0]).collect())
    }

    impl Vault for WindowsVault {
        fn get(&self, target: &str) -> Result<Option<String>, String> {
            let name = target_name(target)?;
            let mut raw = std::ptr::null_mut();
            // SAFETY: name 是有效的宽字符串，raw 接收 Windows 分配的整块缓冲区。
            // 成功时只在 CredFree 前按系统给出的长度访问其中的通用凭据。
            unsafe {
                if CredReadW(name.as_ptr(), CRED_TYPE_GENERIC, 0, &mut raw) == 0 {
                    return if GetLastError() == ERROR_NOT_FOUND {
                        Ok(None)
                    } else {
                        Err("无法读取 Windows 凭据管理器。".into())
                    };
                }
                let blob = (*raw).CredentialBlob;
                let size = (*raw).CredentialBlobSize;
                let key = if blob.is_null() || size == 0 || size > CRED_MAX_CREDENTIAL_BLOB_SIZE {
                    None
                } else {
                    std::str::from_utf8(std::slice::from_raw_parts(blob, size as usize))
                        .ok()
                        .map(str::to_owned)
                };
                CredFree(raw.cast());
                key.map(Some)
                    .ok_or_else(|| "本机凭据损坏，请重新设置密钥。".into())
            }
        }

        fn put(&self, target: &str, key: &str) -> Result<(), String> {
            if key.is_empty() || key.len() > CRED_MAX_CREDENTIAL_BLOB_SIZE as usize {
                return Err("密钥长度超出 Windows 凭据管理器允许的范围。".into());
            }
            let mut name = target_name(target)?;
            // 通用凭据允许自定义二进制内容，按 UTF-8 存储，不含结尾 NUL。
            let credential = CREDENTIALW {
                Type: CRED_TYPE_GENERIC,
                TargetName: name.as_mut_ptr(),
                CredentialBlob: key.as_ptr().cast_mut(),
                CredentialBlobSize: key.len() as u32,
                Persist: CRED_PERSIST_LOCAL_MACHINE,
                ..Default::default()
            };
            // SAFETY: CredWriteW 仅读取输入，name 和 key 在同步调用期间均存活。
            if unsafe { CredWriteW(&credential, 0) } == 0 {
                return Err("无法写入 Windows 凭据管理器，可改为仅本次使用。".into());
            }
            Ok(())
        }

        fn remove(&self, target: &str) -> Result<(), String> {
            let name = target_name(target)?;
            // SAFETY: name 在整个调用期间有效，读取错误码前没有调用其他系统函数。
            unsafe {
                if CredDeleteW(name.as_ptr(), CRED_TYPE_GENERIC, 0) == 0
                    && GetLastError() != ERROR_NOT_FOUND
                {
                    return Err("无法从 Windows 凭据管理器清除密钥。".into());
                }
            }
            Ok(())
        }
    }

    #[cfg(test)]
    mod tests {
        use super::*;

        #[test]
        fn rejects_truncated_references_and_oversized_keys_before_access() {
            assert!(target_name("a\0b").is_err());
            let oversized = "x".repeat(CRED_MAX_CREDENTIAL_BLOB_SIZE as usize + 1);
            let error = WindowsVault.put("", &oversized).unwrap_err();
            assert!(!error.contains(&oversized));
        }

        #[test]
        #[ignore = "writes a temporary test entry in the current user's Windows credential manager"]
        fn windows_vault_round_trip() {
            use std::time::{SystemTime, UNIX_EPOCH};

            struct Cleanup(String);
            impl Drop for Cleanup {
                fn drop(&mut self) {
                    let _ = WindowsVault.remove(&self.0);
                }
            }

            let nonce = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos();
            let name = format!(
                "TraceableEvaluableAgent/test/model/{}-{nonce}",
                std::process::id()
            );
            assert!(WindowsVault.get(&name).unwrap().is_none());
            let cleanup = Cleanup(name);
            let target = &cleanup.0;
            for key in ["synthetic-one", "测试-synthetic-two"] {
                WindowsVault.put(target, key).unwrap();
                assert!(WindowsVault.get(target).unwrap().as_deref() == Some(key));
            }
            WindowsVault.remove(target).unwrap();
            assert!(WindowsVault.get(target).unwrap().is_none());
            WindowsVault.remove(target).unwrap();
        }
    }
}

#[cfg(not(windows))]
impl Vault for WindowsVault {
    fn get(&self, _: &str) -> Result<Option<String>, String> {
        Ok(None)
    }

    fn put(&self, _: &str, _: &str) -> Result<(), String> {
        Err("仅 Windows 支持本机保存密钥，请选择仅本次使用。".into())
    }

    fn remove(&self, _: &str) -> Result<(), String> {
        Err("仅 Windows 支持清除本机凭据。".into())
    }
}

//! GitHub 独立凭据。令牌只交给固定 GitHub HTTP 客户端和当前 PR 子进程。
pub(crate) mod login;
use crate::credentials::{Vault, WindowsVault};
use serde::Serialize;
use std::sync::Mutex;
use tauri::State;
use traceable_mcp_server::GitHub;

pub(crate) struct Access {
    vault: Box<dyn Vault>,
    session: Mutex<Option<String>>,
    login: login::Pending,
}

#[derive(Serialize)]
#[serde(rename_all = "lowercase")]
pub(crate) enum Mode {
    Anonymous,
    Local,
    Session,
}

fn target() -> &'static str {
    if tauri::is_dev() {
        "TraceableEvaluableAgent/dev/github/api.github.com"
    } else {
        "TraceableEvaluableAgent/installed/github/api.github.com"
    }
}

impl Default for Access {
    fn default() -> Self {
        Self {
            vault: Box::new(WindowsVault),
            session: Mutex::default(),
            login: login::Pending::default(),
        }
    }
}

impl Access {
    fn current(&self) -> Result<(Mode, Option<String>), String> {
        let session = self.session.lock().map_err(|_| "无法读取 GitHub 设置。")?;
        if let Some(key) = session.as_ref() {
            return Ok((Mode::Session, Some(key.clone())));
        }
        match self.vault.get(target())? {
            Some(key) => Ok((Mode::Local, Some(key))),
            None => Ok((Mode::Anonymous, None)),
        }
    }

    pub(crate) fn token(&self) -> Result<Option<String>, String> {
        self.current().map(|(_, token)| token)
    }

    pub(crate) fn client(&self) -> Result<GitHub, String> {
        match self.token()? {
            Some(key) => GitHub::with_token(&key),
            None => GitHub::new(),
        }
        .map_err(str::to_owned)
    }

    fn save(&self, token: Option<String>, local: bool) -> Result<Mode, String> {
        let mut session = self.session.lock().map_err(|_| "无法修改 GitHub 设置。")?;
        if let Some(key) = &token {
            GitHub::with_token(key)?;
            if local {
                self.vault.put(target(), key)?;
                *session = None;
                return Ok(Mode::Local);
            }
        }
        // 切换到会话模式时撤销旧令牌，避免重启后静默恢复旧身份。
        self.vault.remove(target())?;
        *session = token;
        Ok(if session.is_some() {
            Mode::Session
        } else {
            Mode::Anonymous
        })
    }
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct Settings {
    mode: Mode,
    device_flow: bool,
}

#[tauri::command]
pub(crate) fn get_github_settings(access: State<'_, Access>) -> Result<Settings, String> {
    Ok(Settings {
        mode: access.current()?.0,
        device_flow: login::client_id().is_some(),
    })
}

#[tauri::command]
pub(crate) fn save_github_token(
    access: State<'_, Access>,
    token: Option<String>,
    local: bool,
) -> Result<Mode, String> {
    access.login.cancel(None);
    access.save(token, local)
}

#[tauri::command]
pub(crate) async fn check_github_connection(
    access: State<'_, Access>,
    token: Option<String>,
) -> Result<&'static str, String> {
    let token = match token {
        Some(key) => Some(key),
        None => access.token()?,
    };
    let client = match &token {
        Some(key) => GitHub::with_token(key)?,
        None => GitHub::new()?,
    };
    let missing = client.check_read().await?;
    Ok(if token.is_none() {
        "anonymous"
    } else if missing {
        "restricted"
    } else {
        "pending"
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[derive(Default)]
    pub(super) struct MockVault(Mutex<Option<String>>);
    impl Vault for MockVault {
        fn get(&self, name: &str) -> Result<Option<String>, String> {
            assert_eq!(name, target());
            Ok(self.0.lock().unwrap().clone())
        }
        fn put(&self, name: &str, value: &str) -> Result<(), String> {
            assert!(name.contains("/github/"));
            *self.0.lock().unwrap() = Some(value.into());
            Ok(())
        }
        fn remove(&self, name: &str) -> Result<(), String> {
            assert_eq!(name, target());
            *self.0.lock().unwrap() = None;
            Ok(())
        }
    }

    #[test]
    fn credentials_replace_without_resurrecting_old_identity() {
        let access = Access {
            vault: Box::new(MockVault::default()),
            session: Mutex::default(),
            login: login::Pending::default(),
        };
        assert!(matches!(access.current().unwrap(), (Mode::Anonymous, None)));
        access.save(Some("local-key".into()), true).unwrap();
        assert!(matches!(access.current().unwrap(), (Mode::Local, Some(_))));
        assert!(access.save(Some("invalid key".into()), true).is_err());
        assert!(access.token().unwrap().as_deref() == Some("local-key"));
        access.save(Some("session-key".into()), false).unwrap();
        assert!(access.vault.get(target()).unwrap().is_none());
        assert!(access.token().unwrap().as_deref() == Some("session-key"));
        assert!(matches!(
            access.current().unwrap(),
            (Mode::Session, Some(_))
        ));
        access.save(None, false).unwrap();
        assert!(access.token().unwrap().is_none());
    }
}

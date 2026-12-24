//! 个人令牌只在 GitHub 页面创建。OAuth 设备授权的密钥和令牌始终留在 Rust 进程。
use super::{Access, Mode};
use reqwest::Client;
use serde::Deserialize;
use std::{sync::Mutex, time::Duration};
use tauri::{State, ipc::Channel};
use tokio::{
    sync::oneshot,
    time::{sleep, timeout},
};

const TOKEN_PAGE: &str =
    "https://github.com/settings/personal-access-tokens/new?name=TraceableEvaluableAgent";
const VERIFY: &str = "https://github.com/login/device";
const CODE: &str = "https://github.com/login/device/code";
const TOKEN: &str = "https://github.com/login/oauth/access_token";
const FAILED: &str = "GitHub 授权失败，请检查网络和应用配置，或手动创建令牌。";
const EXPIRED: &str = "GitHub 授权码已过期，请重新授权。";
const CANCELLED: &str = "已取消 GitHub 授权。";
const DISABLED: &str =
    "GitHub 应用尚未启用 Device Flow。请联系应用所有者启用，或使用「创建令牌」。";
// OAuth App 公开标识，可由独立发行版在编译时覆盖。桌面端无需 Client Secret。
const DEFAULT_CLIENT_ID: &str = "Ov23lisoVmtN2HaGnjqz";

pub(super) fn client_id() -> Option<&'static str> {
    option_env!("TRACEABLE_GITHUB_CLIENT_ID")
        .or(Some(DEFAULT_CLIENT_ID))
        .map(str::trim)
        .filter(|id| !id.is_empty())
}

fn open(url: &'static str) -> Result<(), String> {
    #[cfg(windows)]
    return crate::windows::open(url);
    #[cfg(not(windows))]
    {
        let _ = url;
        Err("仅 Windows 桌面版支持打开浏览器。".into())
    }
}

#[tauri::command]
pub(crate) fn open_github_token_page() -> Result<(), String> {
    open(TOKEN_PAGE)
}

#[derive(Default)]
pub(super) struct Pending(Mutex<Option<(String, oneshot::Sender<()>)>>);

impl Pending {
    fn begin(&self, id: &str) -> Result<oneshot::Receiver<()>, String> {
        let mut slot = self.0.lock().map_err(|_| FAILED)?;
        if slot.is_some() {
            return Err("已有 GitHub 授权正在进行。".into());
        }
        let (tx, rx) = oneshot::channel();
        *slot = Some((id.to_owned(), tx));
        Ok(rx)
    }

    pub(super) fn cancel(&self, id: Option<&str>) {
        if let Ok(mut slot) = self.0.lock()
            && slot
                .as_ref()
                .is_some_and(|(active, _)| id.is_none_or(|id| id == active))
        {
            // 丢弃发送端，同时中止等待与进行中的网络请求。
            slot.take();
        }
    }

    fn finish(
        &self,
        id: &str,
        save: impl FnOnce() -> Result<Mode, String>,
    ) -> Result<Mode, String> {
        let mut slot = self.0.lock().map_err(|_| FAILED)?;
        if !slot.as_ref().is_some_and(|(active, _)| active == id) {
            return Err(CANCELLED.into());
        }
        slot.take();
        save()
    }
}

#[derive(Deserialize)]
struct Challenge {
    device_code: String,
    user_code: String,
    verification_uri: String,
    expires_in: u64,
    interval: u64,
}

#[derive(Deserialize)]
struct Response {
    error: Option<String>,
    access_token: Option<String>,
    token_type: Option<String>,
    scope: Option<String>,
    interval: Option<u64>,
}

impl Response {
    fn resolve(self, interval: &mut u64) -> Result<Option<String>, String> {
        match self.error.as_deref() {
            Some("authorization_pending") => Ok(None),
            Some("slow_down") => {
                *interval = (*interval + 5)
                    .max(self.interval.unwrap_or_default())
                    .min(900);
                Ok(None)
            }
            Some("expired_token") => Err(EXPIRED.into()),
            Some("access_denied") => Err("GitHub 授权已被拒绝，原设置未更改。".into()),
            Some("device_flow_disabled") => Err(DISABLED.into()),
            None if self
                .token_type
                .as_deref()
                .is_some_and(|t| t.eq_ignore_ascii_case("bearer"))
                && self.scope.as_deref() == Some("") =>
            {
                self.access_token
                    .filter(|s| !s.is_empty())
                    .map(Some)
                    .ok_or_else(|| FAILED.into())
            }
            _ => Err(FAILED.into()),
        }
    }
}

async fn post<T: serde::de::DeserializeOwned>(
    client: &Client,
    endpoint: &'static str,
    fields: &[(&str, &str)],
) -> Result<T, String> {
    let body = form_urlencoded::Serializer::new(String::new())
        .extend_pairs(fields)
        .finish();
    let response = client
        .post(endpoint)
        .header("Accept", "application/json")
        .header("Content-Type", "application/x-www-form-urlencoded")
        .body(body)
        .send()
        .await
        .map_err(|_| FAILED)?;
    let status = response.status();
    decode(status, response.json().await.map_err(|_| FAILED)?)
}

fn decode<T: serde::de::DeserializeOwned>(
    status: reqwest::StatusCode,
    data: serde_json::Value,
) -> Result<T, String> {
    // GitHub 在申请设备码时会以 HTTP 400 返回错误，不能先丢掉响应体。
    let error = data.get("error").and_then(|v| v.as_str());
    if error == Some("device_flow_disabled") {
        return Err(DISABLED.into());
    }
    if !status.is_success() && !(status == reqwest::StatusCode::BAD_REQUEST && error.is_some()) {
        return Err(FAILED.into());
    }
    serde_json::from_value(data).map_err(|_| FAILED.into())
}

async fn authorize(client_id: &str, on_code: Channel<String>) -> Result<String, String> {
    let client = Client::builder()
        .https_only(true)
        .redirect(reqwest::redirect::Policy::none())
        .timeout(Duration::from_secs(15))
        .user_agent("TraceableEvaluableAgent")
        .build()
        .map_err(|_| FAILED)?;
    // 不申请额外 scope，只需公开信息的读取权限。
    let code: Challenge = post(&client, CODE, &[("client_id", client_id)]).await?;
    if code.verification_uri != VERIFY
        || code.device_code.is_empty()
        || !(1..=900).contains(&code.expires_in)
        || !(1..=code.expires_in).contains(&code.interval)
        || !(4..=32).contains(&code.user_code.len())
        || !code
            .user_code
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || c == b'-')
    {
        return Err(FAILED.into());
    }
    on_code.send(code.user_code).map_err(|_| CANCELLED)?;

    let mut interval = code.interval;
    timeout(Duration::from_secs(code.expires_in), async {
        loop {
            sleep(Duration::from_secs(interval)).await;
            let reply: Response = post(
                &client,
                TOKEN,
                &[
                    ("client_id", client_id),
                    ("device_code", &code.device_code),
                    ("grant_type", "urn:ietf:params:oauth:grant-type:device_code"),
                ],
            )
            .await?;
            if let Some(token) = reply.resolve(&mut interval)? {
                return Ok(token);
            }
        }
    })
    .await
    .map_err(|_| EXPIRED)?
}

#[tauri::command]
pub(crate) async fn authorize_github(
    access: State<'_, Access>,
    id: String,
    local: bool,
    on_code: Channel<String>,
) -> Result<Mode, String> {
    let client_id = client_id().ok_or(FAILED)?;
    let cancelled = access.login.begin(&id)?;
    let result = tokio::select! {
        biased;
        _ = cancelled => return Err(CANCELLED.into()),
        result = authorize(client_id, on_code) => result,
    };
    access
        .login
        .finish(&id, || access.save(Some(result?), local))
}

#[tauri::command]
pub(crate) fn open_github_device_page(access: State<'_, Access>, id: String) -> Result<(), String> {
    // 先在应用内显示短码，再由用户主动切换到浏览器。
    let slot = access.login.0.lock().map_err(|_| FAILED)?;
    if !slot.as_ref().is_some_and(|(active, _)| *active == id) {
        return Err(EXPIRED.into());
    }
    open(VERIFY)
}

#[tauri::command]
pub(crate) fn cancel_github_login(access: State<'_, Access>, id: String) {
    access.login.cancel(Some(&id));
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[cfg(all(windows, not(feature = "custom-protocol")))]
    #[test]
    #[ignore = "需要本地 Vite 服务和用户在浏览器中确认"]
    fn live_device_flow() -> Result<(), String> {
        use tauri::Manager;
        if std::env::var("TRACEABLE_LIVE_GITHUB").as_deref() != Ok("1") {
            return Err("请显式开启真实 GitHub 授权验收。".into());
        }
        let access = Access {
            vault: Box::new(crate::github::tests::MockVault::default()),
            session: Mutex::default(),
            login: Pending::default(),
        };
        // 使用开发版相同的 WebView、授权组件和 IPC。测试页只在本地 Vite 服务中提供。
        let mut context = tauri::generate_context!();
        let window = &mut context.config_mut().app.windows[0];
        window.url = tauri::WebviewUrl::App("tests/github-login.html".into());
        window.title = "GitHub 授权验收 · 仅本次测试".into();
        window.width = 640.;
        window.height = 440.;
        let app = tauri::Builder::default()
            .any_thread()
            .manage(access)
            .invoke_handler(tauri::generate_handler![
                super::authorize_github,
                super::open_github_device_page,
                super::cancel_github_login,
            ])
            .build(context)
            .map_err(|_| "无法启动授权验收窗口")?;
        let handle = app.handle().clone();
        app.run_return(|_, _| {});
        let access = handle.state::<Access>();
        access.login.cancel(None);
        if !matches!(access.current()?.0, Mode::Session) {
            return Err("本次测试未完成 GitHub 授权。".into());
        }
        tauri::async_runtime::block_on(async {
            let client = access.client()?;
            let restricted = client.check_read().await?;
            client.get_pull_request("vuejs/core", 16684).await?;
            println!("公开 PR 列表与详情读取通过，GitHub 明确缺少写入范围 = {restricted}。");
            access.save(None, false)?;
            assert!(access.token()?.is_none());
            Ok(())
        })
    }

    #[test]
    fn github_errors_are_sanitized_before_reaching_the_window() {
        use reqwest::StatusCode;
        let disabled = json!({"error":"device_flow_disabled","error_description":"private"});
        assert_eq!(
            decode::<Challenge>(StatusCode::BAD_REQUEST, disabled)
                .err()
                .as_deref(),
            Some(DISABLED)
        );
        let unexpected = json!({"access_token":"example","token_type":"bearer","scope":""});
        assert!(decode::<Response>(StatusCode::BAD_REQUEST, unexpected).is_err());
        let wait = json!({"error":"authorization_pending"});
        let reply = decode::<Response>(StatusCode::BAD_REQUEST, wait).unwrap();
        assert!(reply.resolve(&mut 5).unwrap().is_none());
    }

    #[test]
    fn polling_respects_backoff_and_only_accepts_public_access() {
        let mut seconds = 5;
        let mut resolve = |v| {
            serde_json::from_value::<Response>(v)
                .unwrap()
                .resolve(&mut seconds)
        };
        assert!(
            resolve(json!({"error":"authorization_pending"}))
                .unwrap()
                .is_none()
        );
        assert!(
            resolve(json!({"error":"slow_down","interval":13}))
                .unwrap()
                .is_none()
        );
        assert!(resolve(json!({"error":"access_denied"})).is_err());
        assert!(resolve(json!({"error":"expired_token"})).is_err());
        assert!(
            resolve(json!({"access_token":"example","token_type":"bearer","scope":"repo"}))
                .is_err()
        );
        assert_eq!(
            resolve(json!({"access_token":"example","token_type":"bearer","scope":""}))
                .unwrap()
                .as_deref(),
            Some("example")
        );
        assert_eq!(seconds, 13);
    }

    #[test]
    fn only_the_active_login_may_save_once() {
        let login = Pending::default();
        let mut first = login.begin("one").unwrap();
        assert!(login.begin("other").is_err());
        login.cancel(Some("one"));
        assert!(matches!(
            first.try_recv(),
            Err(oneshot::error::TryRecvError::Closed)
        ));
        let _next = login.begin("two").unwrap();
        login.cancel(Some("one"));
        assert!(login.finish("one", || panic!("late save")).is_err());
        assert!(login.finish("two", || Ok(Mode::Session)).is_ok());
        assert!(login.finish("two", || panic!("duplicate save")).is_err());
    }
}

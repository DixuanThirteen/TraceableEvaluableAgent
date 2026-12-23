use std::{net::IpAddr, time::Duration};

use reqwest::{Client, Url, redirect};
use serde::Deserialize;
use unicode_general_category::{GeneralCategory as Category, get_general_category};

const INVALID_URL: &str =
    "请填写有效的 HTTPS 服务地址。本机回环地址可使用 HTTP，地址不能包含账号、密码、查询或片段。";

pub(super) fn normalize(value: &str) -> Result<String, String> {
    let value = value.trim();
    let authority = value
        .split_once("://")
        .and_then(|(_, rest)| rest.split('/').next());
    if value.len() > 2048
        || value.contains(['\\', '?', '#'])
        || value.chars().any(|c| c.is_control() || c.is_whitespace())
        || authority.is_none_or(|s| s.is_empty() || s.contains('@'))
    {
        return Err(INVALID_URL.into());
    }
    let url = Url::parse(value).map_err(|_| INVALID_URL)?;
    let host = url.host_str().ok_or(INVALID_URL)?;
    let local = host == "localhost"
        || host
            .trim_matches(['[', ']'])
            .parse::<IpAddr>()
            .is_ok_and(|ip| ip.is_loopback());
    if url.port() == Some(0) || !(url.scheme() == "https" || url.scheme() == "http" && local) {
        return Err(INVALID_URL.into());
    }
    let normalized = url.as_str().trim_end_matches('/');
    if normalized.len() > 2048 {
        return Err(INVALID_URL.into());
    }
    Ok(normalized.to_owned())
}

pub(super) fn valid_label(value: &str, max: usize) -> bool {
    !value.is_empty() && value.chars().count() <= max && !value.contains(char::is_control)
}

// 与 Python str.isprintable 一致，排除 Unicode C、Z 类，保留普通空格。
pub(super) fn valid_model(value: &str) -> bool {
    !value.is_empty()
        && value.chars().count() <= 256
        && value.chars().all(|ch| {
            ch == ' '
                || !matches!(
                    get_general_category(ch),
                    Category::Control
                        | Category::Format
                        | Category::Unassigned
                        | Category::PrivateUse
                        | Category::Surrogate
                        | Category::SpaceSeparator
                        | Category::LineSeparator
                        | Category::ParagraphSeparator
                )
        })
}

pub(super) fn validate_key(key: &str) -> Result<(), String> {
    if key.is_empty() || key.len() > 2560 || !key.bytes().all(|b| b.is_ascii_graphic()) {
        return Err("请填写有效的 API Key，不能包含空格或非 ASCII 字符。".into());
    }
    Ok(())
}

// 仅列出 ID。服务可能在错误正文等任意字段中回显请求信息。
#[derive(Deserialize)]
struct ModelsResponse {
    data: Vec<Model>,
}

#[derive(Deserialize)]
struct Model {
    id: String,
}

pub(super) async fn list_ids(base_url: &str, key: &str) -> Result<Vec<String>, String> {
    let error = "获取模型列表失败，请检查服务地址和网络，或手动填写模型 ID。";
    let mut client = Client::builder()
        .timeout(Duration::from_secs(15))
        .redirect(redirect::Policy::none());
    if base_url.starts_with("http://") {
        client = client.no_proxy(); // HTTP 仅允许本机服务。
    }
    let mut response = client
        .build()
        .map_err(|_| error)?
        .get(format!("{base_url}/models"))
        .bearer_auth(key)
        .send()
        .await
        .map_err(|_| error)?;
    if !response.status().is_success() {
        return Err(format!(
            "服务返回 HTTP {}，请核对地址和密钥，或手动填写模型 ID。",
            response.status().as_u16()
        ));
    }
    let mut body = Vec::new();
    while let Some(bytes) = response.chunk().await.map_err(|_| error)? {
        if body.len() + bytes.len() > 4 * 1024 * 1024 {
            return Err("服务返回的列表过大，请手动填写模型 ID。".into());
        }
        body.extend_from_slice(&bytes);
    }
    let result: ModelsResponse = serde_json::from_slice(&body)
        .map_err(|_| "服务没有返回兼容的模型列表，请手动填写模型 ID。")?;
    let mut ids: Vec<_> = result
        .data
        .into_iter()
        .map(|m| m.id.trim().to_owned())
        .filter(|id| {
            valid_model(id)
                && !super::exposes_key(id, key)
                && !id.contains(&format!("Bearer {key}"))
        })
        .collect();
    ids.sort_unstable();
    ids.dedup();
    Ok(ids)
}

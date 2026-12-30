//! Associate each outbound request with its enclosing MCP call, including HTTP errors.
//! Never export the URL, headers, or response body.
use reqwest::{RequestBuilder, Response};
use rmcp::model::CallToolResult;
use serde_json::json;
use std::{cell::RefCell, time::Instant};

tokio::task_local! {
    static REQUESTS: RefCell<Vec<serde_json::Value>>;
}

pub(crate) trait MeasuredRequest {
    async fn measured_send(self) -> reqwest::Result<Response>;
}
impl MeasuredRequest for RequestBuilder {
    async fn measured_send(self) -> reqwest::Result<Response> {
        let start = Instant::now();
        let response = self.send().await;
        let _ = REQUESTS.try_with(|requests| {
            let mut requests = requests.borrow_mut();
            let seq = requests.len() + 1;
            requests.push(json!({
                "seq":seq,
                "ms":start.elapsed().as_millis(),
                "status":response.as_ref().ok().map(|r|r.status().as_u16())
            }));
        });
        response
    }
}

pub async fn measure(task: impl Future<Output = CallToolResult>) -> CallToolResult {
    REQUESTS
        .scope(RefCell::default(), async {
            let mut result = task.await;
            let requests = REQUESTS.with(RefCell::take);
            result.meta = serde_json::from_value(json!({"traceable/http":requests})).ok();
            result
        })
        .await
}

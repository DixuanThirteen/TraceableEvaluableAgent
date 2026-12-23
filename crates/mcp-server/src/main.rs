// 本地 MCP 服务通过标准输入输出交换协议消息，工具清单只包含下方注册的只读方法。
use std::sync::{Arc, Mutex};

use rmcp::{
    ServerHandler, ServiceExt,
    handler::server::wrapper::Parameters,
    model::{CallToolResult, ContentBlock, Implementation, ServerCapabilities, ServerConfig},
    tool, tool_handler, tool_router,
};
use traceable_mcp_server::{GitHub, PrQuery, VerifiedPull};

#[derive(Clone)]
struct Tools {
    github: GitHub,
    // 每个任务启动独立服务。只保留一次可复用的 PR 核验结果，评论仍然实时查询。
    verified: Arc<Mutex<Option<VerifiedPull>>>,
}

// 将 GitHub 查询失败作为 MCP 工具错误返回，便于 Agent 保存具体的失败原因。
fn tool_result(result: Result<serde_json::Value, String>) -> CallToolResult {
    match result {
        Ok(data) => CallToolResult::structured(data),
        Err(message) => CallToolResult::error(vec![ContentBlock::text(message)]),
    }
}

#[tool_handler]
impl ServerHandler for Tools {
    fn get_info(&self) -> ServerConfig {
        let info = Implementation::new(env!("CARGO_PKG_NAME"), env!("CARGO_PKG_VERSION"));
        ServerConfig::new(ServerCapabilities::builder().enable_tools().build())
            .with_server_info(info)
    }
}

#[tool_router]
impl Tools {
    #[tool(
        description = "查询一个公开 GitHub PR 的概况，包括标题、描述、作者、草稿与合并状态、分支、时间以及提交、改动和评论数量。",
        annotations(read_only_hint = true)
    )]
    async fn get_pr_overview(&self, Parameters(query): Parameters<PrQuery>) -> CallToolResult {
        let result = self.github.overview(query).await.map(|(data, verified)| {
            if let Ok(mut previous) = self.verified.lock() {
                *previous = Some(verified);
            }
            data
        });
        tool_result(result)
    }

    #[tool(
        description = "查询指定公开 GitHub 仓库中一个 PR 的变更文件、改动类型和重命名前的路径，最多返回前 100 个文件。",
        annotations(read_only_hint = true)
    )]
    async fn list_pr_files(&self, Parameters(query): Parameters<PrQuery>) -> CallToolResult {
        tool_result(self.github.files(query).await)
    }

    #[tool(
        description = "查询一个公开 GitHub PR 主讨论区的评论、作者、时间和原文链接，最多前 50 条。仅含主讨论区，不含代码行评论或评审结论。",
        annotations(read_only_hint = true)
    )]
    async fn list_pr_comments(&self, Parameters(query): Parameters<PrQuery>) -> CallToolResult {
        // 取出后立即释放锁，网络请求期间无需持锁。未取到时由客户端重新核验。
        let verified = self.verified.lock().ok().and_then(|mut slot| slot.take());
        tool_result(self.github.comments(query, verified).await)
    }
}

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    use tokio::io::{AsyncBufReadExt, BufReader, stdin, stdout};
    let mut input = BufReader::new(stdin());
    let github = if std::env::args().nth(1).as_deref() == Some("--github-stdin") {
        // 先消费仅本机使用的凭据帧，再把同一个缓冲区交给 MCP，避免遗失初始化消息。
        let mut line = String::new();
        input.read_line(&mut line).await?;
        let frame: serde_json::Value = serde_json::from_str(&line).map_err(|_| "无效的凭据帧")?;
        if frame["method"] != "local/github" {
            return Err("缺少 GitHub 凭据".into());
        }
        GitHub::with_token(
            frame["params"]["token"]
                .as_str()
                .ok_or("缺少 GitHub 凭据")?,
        )?
    } else {
        GitHub::new()?
    };
    Tools {
        github,
        verified: Arc::default(),
    }
    .serve((input, stdout()))
    .await?
    .waiting()
    .await?;
    Ok(())
}

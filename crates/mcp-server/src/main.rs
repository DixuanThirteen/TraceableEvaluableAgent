use rmcp::{
    ServerHandler, ServiceExt,
    handler::server::wrapper::Parameters,
    model::{CallToolResult, ContentBlock, Implementation, ServerCapabilities, ServerConfig},
    tool, tool_handler, tool_router, transport,
};
use traceable_mcp_server::{GitHub, PrQuery};

#[derive(Clone)]
struct Tools(GitHub);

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
        description = "查询指定公开 GitHub 仓库中一个 PR 的变更文件、改动类型和重命名前的路径，最多返回前 100 个文件。",
        annotations(read_only_hint = true)
    )]
    async fn list_pr_files(&self, Parameters(query): Parameters<PrQuery>) -> CallToolResult {
        match self.0.files(query).await {
            Ok(result) => CallToolResult::structured(result),
            Err(message) => CallToolResult::error(vec![ContentBlock::text(message)]),
        }
    }
}

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    Tools(GitHub::new()?)
        .serve(transport::stdio())
        .await?
        .waiting()
        .await?;
    Ok(())
}

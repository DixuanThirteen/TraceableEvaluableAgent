use super::*;
use traceable_mcp_server::docs::{Read, Search};

pub struct Knowledge {
    pub github: GitHub,
}

#[tool_handler]
impl ServerHandler for Knowledge {
    fn get_info(&self) -> ServerConfig {
        ServerConfig::new(ServerCapabilities::builder().enable_tools().build()).with_server_info(
            Implementation::new("traceable-docs", env!("CARGO_PKG_VERSION")),
        )
    }
}

#[tool_router]
impl Knowledge {
    #[tool(
        description = "在固定提交的 README、贡献指南及文档中检索段落。",
        annotations(read_only_hint = true)
    )]
    async fn search_docs(&self, Parameters(q): Parameters<Search>) -> CallToolResult {
        traceable_mcp_server::meter::measure(async {
            tool_result(self.github.search_snapshot(q, true).await)
        })
        .await
    }
    #[tool(
        description = "在固定提交的源码与配置中检索符号、脚本、路径或关键词。",
        annotations(read_only_hint = true)
    )]
    async fn search_code(&self, Parameters(q): Parameters<Search>) -> CallToolResult {
        traceable_mcp_server::meter::measure(async {
            tool_result(self.github.search_snapshot(q, false).await)
        })
        .await
    }
    #[tool(
        description = "核验仓库树后读取固定提交的指定文件行段。",
        annotations(read_only_hint = true)
    )]
    async fn read_repo_file(&self, Parameters(q): Parameters<Read>) -> CallToolResult {
        traceable_mcp_server::meter::measure(async {
            tool_result(self.github.read_snapshot(q).await)
        })
        .await
    }
}

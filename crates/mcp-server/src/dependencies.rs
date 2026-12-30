use super::*;
use traceable_mcp_server::deps::{AdvisoryQuery, DiffQuery, InspectQuery};

pub struct Dependencies {
    pub github: GitHub,
}

#[tool_handler]
impl ServerHandler for Dependencies {
    fn get_info(&self) -> ServerConfig {
        ServerConfig::new(ServerCapabilities::builder().enable_tools().build()).with_server_info(
            Implementation::new("traceable-deps", env!("CARGO_PKG_VERSION")),
        )
    }
}

#[tool_router]
impl Dependencies {
    #[tool(
        description = "按提交和清单读取直接依赖，按包名追溯各锁定版本的引入路径。",
        annotations(read_only_hint = true)
    )]
    async fn inspect_dependencies(
        &self,
        Parameters(q): Parameters<InspectQuery>,
    ) -> CallToolResult {
        traceable_mcp_server::meter::measure(async {
            tool_result(self.github.inspect_dependencies(q).await)
        })
        .await
    }
    #[tool(
        description = "比较两个提交或一个 PR 两端的清单和锁定版本。",
        annotations(read_only_hint = true)
    )]
    async fn diff_lockfile(&self, Parameters(q): Parameters<DiffQuery>) -> CallToolResult {
        traceable_mcp_server::meter::measure(async {
            tool_result(self.github.diff_lockfile(q).await)
        })
        .await
    }
    #[tool(
        description = "按生态、包名和精确版本查询 OSV 公告。未检出不能证明安全。",
        annotations(read_only_hint = true)
    )]
    async fn check_vulnerabilities(
        &self,
        Parameters(q): Parameters<AdvisoryQuery>,
    ) -> CallToolResult {
        traceable_mcp_server::meter::measure(async {
            tool_result(self.github.check_vulnerabilities(q).await)
        })
        .await
    }
}

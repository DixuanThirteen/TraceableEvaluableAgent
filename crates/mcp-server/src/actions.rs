use super::*;
use rmcp::{RoleServer, handler::server::router::tool::ToolRouter, service::RequestContext};
use traceable_mcp_server::ci::{Approval, JobsQuery, LogQuery, RerunQuery, RunsQuery};

pub struct Actions {
    github: GitHub,
    approval: Option<Approval>,
    tool_router: ToolRouter<Self>,
}
#[tool_handler(router = self.tool_router)]
impl ServerHandler for Actions {
    fn get_info(&self) -> ServerConfig {
        ServerConfig::new(ServerCapabilities::builder().enable_tools().build()).with_server_info(
            Implementation::new("traceable-ci", env!("CARGO_PKG_VERSION")),
        )
    }
}
#[tool_router]
impl Actions {
    pub fn new(github: GitHub, approval: Option<Approval>) -> Self {
        let mut tool_router = Self::tool_router();
        if approval.is_none() {
            tool_router.remove_route("rerun_job");
        }
        Self {
            github,
            approval,
            tool_router,
        }
    }
    #[tool(
        description = "按提交、分支、工作流、状态查询 Actions 运行。",
        annotations(read_only_hint = true)
    )]
    async fn list_runs(&self, Parameters(q): Parameters<RunsQuery>) -> CallToolResult {
        traceable_mcp_server::meter::measure(async { tool_result(self.github.list_runs(q).await) })
            .await
    }
    #[tool(
        description = "按运行及尝试号查询作业、步骤和检查注释。",
        annotations(read_only_hint = true)
    )]
    async fn list_run_jobs(&self, Parameters(q): Parameters<JobsQuery>) -> CallToolResult {
        traceable_mcp_server::meter::measure(async {
            tool_result(self.github.list_run_jobs(q).await)
        })
        .await
    }
    #[tool(
        description = "按作业和步骤查询有限的脱敏日志片段。",
        annotations(read_only_hint = true)
    )]
    async fn get_job_log_excerpt(&self, Parameters(q): Parameters<LogQuery>) -> CallToolResult {
        traceable_mcp_server::meter::measure(async {
            tool_result(self.github.get_job_log_excerpt(q).await)
        })
        .await
    }
    #[tool(
        description = "仅重跑已单独批准的失败作业及依赖它的作业。",
        annotations(
            read_only_hint = false,
            destructive_hint = true,
            idempotent_hint = false
        )
    )]
    async fn rerun_job(
        &self,
        Parameters(q): Parameters<RerunQuery>,
        ctx: RequestContext<RoleServer>,
    ) -> CallToolResult {
        traceable_mcp_server::meter::measure(async {
            let Some(approval) = &self.approval else {
                return tool_result(Err("只读模式禁止写入。".into()));
            };
            tool_result(
                self.github
                    .rerun_job(q, approval, serde_json::json!(ctx.meta), || {
                        ctx.ct.is_cancelled()
                    })
                    .await,
            )
        })
        .await
    }
}

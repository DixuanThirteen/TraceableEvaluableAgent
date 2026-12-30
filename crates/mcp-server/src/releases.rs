use super::*;
use rmcp::{RoleServer, handler::server::router::tool::ToolRouter, service::RequestContext};
use serde_json::Value;
use traceable_mcp_server::{
    ci::Approval,
    release::{CreateQuery, ListQuery, RangeQuery, draft},
};

pub struct Releases {
    github: GitHub,
    approval: Option<Approval>,
    cache: Mutex<Option<(RangeQuery, Value)>>,
    tool_router: ToolRouter<Self>,
}

#[tool_handler(router=self.tool_router)]
impl ServerHandler for Releases {
    fn get_info(&self) -> ServerConfig {
        ServerConfig::new(ServerCapabilities::builder().enable_tools().build()).with_server_info(
            Implementation::new("traceable-release", env!("CARGO_PKG_VERSION")),
        )
    }
}
#[tool_router]
impl Releases {
    pub fn new(github: GitHub, approval: Option<Approval>) -> Self {
        let mut tool_router = Self::tool_router();
        if approval.is_none() {
            tool_router.remove_route("create_release");
        }
        Self {
            github,
            approval,
            cache: Mutex::default(),
            tool_router,
        }
    }
    #[tool(
        description = "查询版本与标签，核实首次发布和提交。",
        annotations(read_only_hint = true)
    )]
    async fn list_releases(&self, Parameters(q): Parameters<ListQuery>) -> CallToolResult {
        traceable_mcp_server::meter::measure(async {
            tool_result(self.github.list_releases(q).await)
        })
        .await
    }
    #[tool(
        description = "核对两个提交间的变更、合并 PR 和明确引用的 Issue。",
        annotations(read_only_hint = true)
    )]
    async fn list_release_changes(&self, Parameters(q): Parameters<RangeQuery>) -> CallToolResult {
        traceable_mcp_server::meter::measure(async {
            let result = self.github.list_release_changes(&q).await;
            if let Ok(data) = &result
                && let Ok(mut slot) = self.cache.lock()
            {
                *slot = Some((q, data.clone()));
            }
            tool_result(result)
        })
        .await
    }
    #[tool(
        description = "从已核实的区间证据生成分组 Markdown 草稿。",
        annotations(read_only_hint = true)
    )]
    async fn draft_changelog(&self, Parameters(q): Parameters<RangeQuery>) -> CallToolResult {
        traceable_mcp_server::meter::measure(async {
            let cached = self
                .cache
                .lock()
                .ok()
                .and_then(|mut slot| slot.take())
                .filter(|(query, _)| query == &q);
            let data = match cached {
                Some((_, data)) => Ok(data),
                None => self.github.list_release_changes(&q).await,
            };
            tool_result(data.map(draft))
        })
        .await
    }
    #[tool(
        description = "只按一次性批准的最终内容创建 GitHub Release 并回查。",
        annotations(
            read_only_hint = false,
            destructive_hint = true,
            idempotent_hint = false
        )
    )]
    async fn create_release(
        &self,
        Parameters(q): Parameters<CreateQuery>,
        ctx: RequestContext<RoleServer>,
    ) -> CallToolResult {
        traceable_mcp_server::meter::measure(async {
            let Some(approval) = &self.approval else {
                return tool_result(Err("只读模式禁止写入。".into()));
            };
            tool_result(
                self.github
                    .create_release(q, approval, serde_json::json!(ctx.meta), || {
                        ctx.ct.is_cancelled()
                    })
                    .await,
            )
        })
        .await
    }
}

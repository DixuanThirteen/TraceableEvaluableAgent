mod actions;
mod dependencies;
mod knowledge;
mod releases;
use std::sync::{Arc, Mutex};

use rmcp::{
    ServerHandler, ServiceExt,
    handler::server::wrapper::Parameters,
    model::{CallToolResult, ContentBlock, Implementation, ServerCapabilities, ServerConfig},
    tool, tool_handler, tool_router,
};
use traceable_mcp_server::{
    CommentQuery, CommitQuery, FileQuery, GitHub, HistoryQuery, IssueQuery, PrQuery, SearchQuery,
    VerifiedPull,
};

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
        description = "查询一个公开 GitHub PR 的概况，包括标题、描述、作者、草稿与合并状态、分支及两端 SHA、时间以及提交、改动和评论数量。",
        annotations(read_only_hint = true)
    )]
    async fn get_pr_overview(&self, Parameters(query): Parameters<PrQuery>) -> CallToolResult {
        traceable_mcp_server::meter::measure(async {
            let result = self.github.overview(query).await.map(|(data, verified)| {
                if let Ok(mut previous) = self.verified.lock() {
                    *previous = Some(verified);
                }
                data
            });
            tool_result(result)
        })
        .await
    }

    #[tool(
        description = "查询指定公开 GitHub 仓库中一个 PR 的变更文件、改动类型、重命名前的路径、增删行数、受限差异和目录统计，每页 100 个文件。",
        annotations(read_only_hint = true)
    )]
    async fn list_pr_files(&self, Parameters(query): Parameters<FileQuery>) -> CallToolResult {
        traceable_mcp_server::meter::measure(async { tool_result(self.github.files(query).await) })
            .await
    }

    #[tool(
        description = "按范围查询 PR 主讨论区 discussion（默认）、评审 reviews 或行内讨论 inline，含作者、时间和原文链接，每页 50 条。",
        annotations(read_only_hint = true)
    )]
    async fn list_pr_comments(
        &self,
        Parameters(query): Parameters<CommentQuery>,
    ) -> CallToolResult {
        traceable_mcp_server::meter::measure(async {
            // 取出后立即释放锁，网络请求期间无需持锁。未取到时由客户端重新核验。
            let verified = self.verified.lock().ok().and_then(|mut slot| slot.take());
            tool_result(self.github.comments(query, verified).await)
        })
        .await
    }

    #[tool(
        description = "搜索本仓库 Issue 或 PR，按类型、状态、作者、标签、关键词、搜索范围和创建时间筛选，每页 20 条。",
        annotations(read_only_hint = true)
    )]
    async fn search_work_items(
        &self,
        Parameters(query): Parameters<SearchQuery>,
    ) -> CallToolResult {
        traceable_mcp_server::meter::measure(async {
            tool_result(self.github.search_work_items(query).await)
        })
        .await
    }

    #[tool(
        description = "读取指定 Issue 的正文、标签、经办人、讨论及时间线明确引用它的 PR，跨仓库只列出处。",
        annotations(read_only_hint = true)
    )]
    async fn get_issue(&self, Parameters(query): Parameters<IssueQuery>) -> CallToolResult {
        traceable_mcp_server::meter::measure(async { tool_result(self.github.issue(query).await) })
            .await
    }

    #[tool(
        description = "按 7 到 40 位 SHA 查询提交说明、作者、父提交和变更路径。短 SHA 不明确时请提供完整 SHA。",
        annotations(read_only_hint = true)
    )]
    async fn get_commit(&self, Parameters(query): Parameters<CommitQuery>) -> CallToolResult {
        traceable_mcp_server::meter::measure(async { tool_result(self.github.commit(query).await) })
            .await
    }

    #[tool(
        description = "按版本、仓库内路径和历史时间范围查询提交及贡献者证据。按本页提交数建议最多三名评审候选人，实际评审请查 PR。",
        annotations(read_only_hint = true)
    )]
    async fn list_path_commits(
        &self,
        Parameters(query): Parameters<HistoryQuery>,
    ) -> CallToolResult {
        traceable_mcp_server::meter::measure(async {
            tool_result(self.github.path_commits(query).await)
        })
        .await
    }
}

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    use tokio::io::{AsyncBufReadExt, BufReader, stdin, stdout};
    let mut input = BufReader::new(stdin());
    let ci = std::env::args().nth(1).as_deref() == Some("--ci");
    let github = if std::env::args().any(|a| a == "--github-stdin") {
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
    if std::env::args().nth(1).as_deref() == Some("--deps") {
        dependencies::Dependencies { github }
            .serve((input, stdout()))
            .await?
            .waiting()
            .await?;
        return Ok(());
    }
    if std::env::args().nth(1).as_deref() == Some("--docs") {
        knowledge::Knowledge { github }
            .serve((input, stdout()))
            .await?
            .waiting()
            .await?;
        return Ok(());
    }
    let release = std::env::args().nth(1).as_deref() == Some("--release");
    if ci || release {
        let approval = if std::env::args().any(|a| a == "--approval-stdin") {
            let mut line = String::new();
            input.read_line(&mut line).await?;
            let frame: serde_json::Value = serde_json::from_str(&line).map_err(|_| "无效审批帧")?;
            if frame["method"] != "local/approval" {
                return Err("缺少审批帧".into());
            }
            Some(
                frame["params"]["key"]
                    .as_str()
                    .and_then(traceable_mcp_server::ci::Approval::new)
                    .ok_or("无效审批帧")?,
            )
        } else {
            None
        };
        if release {
            releases::Releases::new(github, approval)
                .serve((input, stdout()))
                .await?
                .waiting()
                .await?;
            return Ok(());
        }
        actions::Actions::new(github, approval)
            .serve((input, stdout()))
            .await?
            .waiting()
            .await?;
        return Ok(());
    }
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

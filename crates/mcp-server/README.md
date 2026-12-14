# MCP 工具服务

在仓库根目录运行 `cargo build --locked -p traceable-mcp-server`。Python Agent 会启动构建好的程序，使用 MCP stdio 完成初始化、工具发现和调用。标准输出仅用于协议消息。

当前提供一个只读工具 `list_pr_files`。参数为会话绑定的 `repository`（`owner/repo`）和正整数 `pr_number`（最大 2147483647）。服务匿名请求 [GitHub PR 文件接口](https://docs.github.com/en/rest/pulls/pulls#list-pull-requests-files)，不发送 GitHub 凭据、不自动重试或跟随重定向。

桌面端复用 `src/github.rs` 的只读客户端，通过 Tauri 命令 `list_pull_requests` 分页加载 PR，或通过 `get_pull_request` 查找指定编号。这两个命令仅供桌面选择框使用，不会注册为模型工具。

成功时，`structuredContent` 和 JSON 文本均包含仓库、编号、PR 链接 `source_url`、`files` 与 `incomplete`。文件记录保留 `filename`、`status` 和可用时的 `previous_filename`。只请求第一页，最多 100 个文件，GitHub 返回下一页链接时标记 `incomplete=true`。工具失败时返回 `isError=true` 和可读原因。

运行 `cargo test --locked -p traceable-mcp-server` 可离线验证参数边界、文件解析、分页识别和错误转换。集成测试可在调试构建中将 `TRACEABLE_GITHUB_API` 设为 `http://127.0.0.1:<port>`，指向本机模拟服务。正式构建始终使用 GitHub API。

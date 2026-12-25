# 代码仓库 MCP 服务

v0.2.0 提供七个只读工具。在仓库根目录运行 `cargo build --locked -p traceable-mcp-server` 和 `uv sync --locked --project app`，再运行 `uv run --locked --project app traceable-agent tools` 检查本机清单。完整示例见[使用指南](../../docs/使用指南.md#从-issue-追到变更和评审人)。

Windows 调试构建的 stdio 入口为 `target/debug/traceable-mcp-server.exe`。标准输出只传 MCP 协议消息。客户端先初始化，再通过 `tools/list` 查看参数定义，通过 `tools/call` 调用。应用内置清单另列出版本、结果字段、幂等性、常见错误与重试建议。两种模式均无写入工具。

## 参数与证据

所有工具需要 `repository`，格式为 `owner/repo`。由调用程序绑定仓库。PR 和 Issue 编号均为 1 到 2147483647 的整数。除 R01 外，均可传 `page`，从 1 开始，默认 1。

| 工具 | 其他参数 | 返回内容及限制 |
| --- | --- | --- |
| R01 `get_pr_overview` | `pr_number` | `overview` 含标题、作者、状态、合并人、分支、仓库、两端 SHA、时间和数量。正文上限 6,000 字符。源仓库删除后可为 null |
| R02 `list_pr_files` | `pr_number` | `files` 含路径、变更类型、原路径、增删行数及可用的 `patch`。每页 100 项，最多 30 页。每文件最多 800 字符，每页共 12,000 字符。`meta.directories` 按新路径统计 |
| R03 `list_pr_comments` | `pr_number`，`scope` 默认 `discussion`，另可选 `reviews` 或 `inline` | `comments` 含范围、作者、时间、正文和原文链接。评审含 `state`，行内讨论含 `path`、`line`、`original_line`。每页 50 条，最多 10,000 页 |
| R04 `search_work_items` | 可选 `kind`、`state`、`author`、`label`、`keyword`、`scope`、`since`、`until` | `items` 返回类型、标题、编号、状态、时间和来源。`filters` 保留条件，`total_count` 为 GitHub 报告总数。每页 20 条，最多 50 页 |
| R05 `get_issue` | `issue_number` | `issue` 含正文、标签、经办人、讨论、`linked_prs` 和 `external_sources`。正文最多 6,000 字符，每页 50 条评论和 100 条时间线事件，最多 10,000 页 |
| R06 `get_commit` | `sha`，7–40 位十六进制 | `commit` 含完整 SHA、说明、日期、作者、父提交和路径。说明最多 6,000 字符，每页 100 个文件，最多 30 页。短 SHA 无法确认时改用完整 SHA |
| R07 `list_path_commits` | `revision`、`path`，可选 `since`、`until`、`per_page` | `sample` 记录固定版本、路径、时间和样本数。`commits` 每条说明最多 300 字符。每页 1–50 条，默认 20，最多 10,000 页 |

- R03 与 R05 每条评论最多 1,500 字符，每页正文共 14,000 字符。正文截断后仍保留作者、时间和链接。R03 先确认 PR 身份，主讨论、评审和行内评论各自分页。未提交的评审不会作为公开证据。
- R04 的 `kind` 可选 all、issue、pr，`state` 可选 all、open、closed、merged，检索位置 `scope` 可选 all、title、body、comments，三者默认 all。作者、标签、关键词上限分别为 39、50、120 字符。R04 的时间条件限定创建时间，R07 限定提交历史，均用带时区的 ISO 8601 时间。
- R05 只接受时间线中明确交叉引用的同仓库 PR。其他已确认公开的仓库只提供链接，不跟随查询。R07 根据本页提交统计 `contributors`，从中选取最多三名候选人，排除无关联账号、ghost 和以 `[bot]` 结尾的账号。每名候选人附路径和 SHA。实际评审以 R03 为准。
- R07 的 `revision` 接受分支、标签或 SHA，`path` 为相对文件或目录路径。二者非空且各不超过 1,024 字节。翻页时传入第一次得到的 `sample.revision_sha`，避免分支变化导致样本漂移。

## 结果与错误

核对 `structuredContent` 中的 `repository`、`source_url`、`incomplete` 和工具结果。对象身份由 PR 编号、Issue 编号、提交 SHA 或各列表条目的标识给出。`meta` 记录服务版本、抓取时间、页码和下一页。`data_version` 依对象记录 SHA、更新时间或 GitHub 的 ETag / Last-Modified，服务端未提供版本标识时可为空。无需跟随响应中的分页链接。

有下一页、查询后续页、正文被截断、检索未完成或条目数与预期不符时，`incomplete` 可能为真。`meta.next_page` 为空只表示不能继续翻页，不能证明正文已完整返回。工具失败时检查 `isError` 和错误说明。

服务默认匿名读取公开仓库，不自动重试或跟随重定向。桌面端授权后，Agent 用 `--github-stdin` 启动独立子进程，在 MCP 初始化前传入本机凭据帧。令牌仅用于固定 GitHub API，读取前检查仓库公开性。遇到 403 或 429 请检查权限或额度，额度耗尽时根据提示等待恢复。

## 复验

[验收记录](../../docs/development/代码仓库服务验收.md)包含复验命令和真实公开样例。仅调试构建支持将 `TRACEABLE_GITHUB_API` 指向 `http://127.0.0.1:<port>`。正式构建和携带令牌的客户端始终访问 GitHub。

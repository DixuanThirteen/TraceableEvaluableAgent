# MCP 工具服务

在仓库根目录运行 `cargo build --locked -p traceable-mcp-server`。Python Agent 会启动构建好的程序，使用 MCP stdio 完成初始化、工具发现和调用。标准输出仅用于协议消息。

## 只读工具

三个工具共用参数 `repository`（会话绑定的 `owner/repo`）和正整数 `pr_number`（最大 2147483647）。服务默认匿名读取公开数据，不自动重试或跟随重定向。

桌面版配置 GitHub 凭据后，Agent 以 `--github-stdin` 启动独立子进程。首帧仅用于传递该次查询的令牌，随后进入标准 MCP 初始化。令牌不会放进工具定义、工具参数、启动参数或环境变量。携带令牌的客户端固定访问 `https://api.github.com`，忽略调试地址。每次获取 PR 资源前会额外读取仓库元数据，只有确认仓库公开才继续。

| 工具 | 示例问题 | 结果字段与范围 |
| --- | --- | --- |
| `get_pr_overview` | PR #42 的目标分支是什么，合并了吗？ | `overview` 包含[PR 概况](https://docs.github.com/en/rest/pulls/pulls#get-a-pull-request)，包括标题、描述、作者、状态、草稿标记、分支与仓库、创建与更新时间、合并时间和操作者、提交数、变更文件数、增删行数和主讨论区评论数。描述最多 6000 个字符。 |
| `list_pr_files` | PR #42 改了哪些文件？ | `files` 包含[变更文件](https://docs.github.com/en/rest/pulls/pulls#list-pull-requests-files)的路径 `filename`、类型 `status` 和可用时的旧路径 `previous_filename`，最多前 100 个文件。 |
| `list_pr_comments` | PR #42 主讨论区里大家说了什么？ | `comments` 包含[主讨论区评论](https://docs.github.com/en/rest/issues/comments#list-issue-comments)的 ID、作者、正文、创建与更新时间和原文链接。最多前 50 条，每条正文最多 1500 个字符，正文合计最多 14000 个字符。 |

主讨论区不包含代码行评论和评审结论。空正文统一返回空字符串，缺失的作者显示为 `ghost`。源仓库已删除时 `head_repo` 为 `null`，没有合并人时 `merged_by` 为 `null`。

## 输出与测试

单独查询评论时，服务先确认编号对应 PR，再读取主讨论区。同一次任务先查概况再查同一个 PR 的评论时，可复用一次已通过的仓库和编号核验，直接实时读取评论。若 GitHub 返回 HTTP 403 或 429 且响应头表明请求额度已用尽，服务会提示稍后重试。响应头提供有效的恢复时间时，提示中会显示北京时间（UTC+8）。

成功时，`structuredContent` 和 JSON 文本均包含 `repository`、`pr_number`、PR 链接 `source_url`、`incomplete` 和上表对应的结果字段。评论另含定位至 `#issuecomment-{id}` 的独立链接。当列表有下一页、正文被截断或返回的评论数少于 PR 记录的数量时，`incomplete=true`。工具失败时返回 `isError=true` 和可读原因。

桌面端复用 `src/github.rs` 的只读客户端，通过 Tauri 命令 `list_pull_requests` 分页加载 PR，或通过 `get_pull_request` 查找指定编号。这两个命令仅供桌面选择框使用，不会注册为模型工具。

运行 `cargo test --locked -p traceable-mcp-server` 可离线验证参数边界、概况与评论、文件解析、分页识别和错误转换。集成测试可在调试构建中将 `TRACEABLE_GITHUB_API` 设为 `http://127.0.0.1:<port>`，指向本机模拟服务。正式构建始终使用 GitHub API。

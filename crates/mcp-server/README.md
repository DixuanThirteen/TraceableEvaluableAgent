# 代码仓库 MCP 服务

v0.2.4 开发版的 Rust 服务提供七个仓库工具、四个 CI 工具、三个[依赖与漏洞查询工具](../../docs/使用指南.md#查询依赖变化与漏洞公告)、四个发布工具和三个[文档与代码检索工具](../../docs/使用指南.md#仓库上手问答)。通知服务由独立的 Python MCP 进程提供。在仓库根目录运行 `cargo build --locked -p traceable-mcp-server` 和 `uv sync --locked --project app`，再运行 `uv run --locked --project app traceable-agent tools` 检查本机清单。完整示例见[使用指南](../../docs/使用指南.md#从-issue-追到变更和评审人)。

Windows 调试构建的 stdio 入口为 `target/debug/traceable-mcp-server.exe`。标准输出只传 MCP 协议消息。客户端先初始化，再通过 `tools/list` 查看参数定义，通过 `tools/call` 调用。应用内置清单另列出版本、结果字段、幂等性、常见错误与重试建议。默认只读。完整模式额外提供需要单次审批的重跑、创建发布、发送消息、创建提醒和取消提醒工具。

使用 `--docs` 启动检索服务。`search_docs` 和 `search_code` 需要 repository、revision、query，可以用 prefix 限定路径，用 page 分页。`read_repo_file` 需要 repository、revision、path、start_line 和 end_line。首次调用可将 revision 设为 HEAD，继续查询时使用首次返回的完整提交 SHA。

## 参数与证据

所有工具需要 `repository`，格式为 `owner/repo`。由调用程序绑定仓库。PR 和 Issue 编号均为 1 到 2147483647 的整数。R02–R07 可传 `page`，从 1 开始，默认 1。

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

使用同一可执行文件的 `--ci` 参数启动独立的 `traceable-ci` 服务。它与仓库服务共享 GitHub 客户端及公开仓库校验。桌面和 CLI 通过 Agent 绑定仓库，模型不能提交令牌、批准或运行模式。

| 工具 | 业务参数 | 返回与范围 |
| --- | --- | --- |
| C01 `list_runs` | 可选 `head_sha`、`branch`、`workflow`（文件名或数字 ID 字符串）、`status`、`page` | `runs` 含运行 ID、尝试号、SHA、状态、结论及工作流和尝试链接，每页 20 条 |
| C02 `list_run_jobs` | `run_id`、`attempt`（默认 0 取最新）、`failed_only`、`page` | `run` 和 `jobs`，按指定尝试分页后过滤，每页 20 条，每个作业最多 100 个步骤，每页最多为 4 个作业各查 10 条注释 |
| C03 `get_job_log_excerpt` | `job_id`、`step`、`context`（0–10，默认 3） | `log` 含行号、脱敏片段及可用状态。只向允许的 HTTPS 存储域发起一次无令牌下载。不会保存临时地址 |
| C04 `rerun_job` | 模型只提交 `job_id`，Agent 绑定已选运行、尝试、SHA 与仓库 | 仅完整模式启用。服务核销一次性审批并复核最新状态，201 仅表示受理。Agent 保存回执并通过 C02 只读回查，禁止自动重发 |

详见[排查和重跑 GitHub Actions](../../docs/使用指南.md#排查和重跑-github-actions)。

仓库服务默认匿名读取公开仓库，不自动重试或跟随重定向。桌面端授权后，Agent 用 `--github-stdin` 启动独立子进程，在 MCP 初始化前传入本机凭据帧。令牌仅用于固定 GitHub API，读取前检查仓库公开性。遇到 403 或 429 请检查权限或额度，额度耗尽时根据提示等待恢复。

## 版本发布

发布服务通过 `--release` 启动。桌面端可选「版本区间」，例如选择 v0.2.1 到 v0.2.2，询问「这两个版本之间合并了哪些 PR？生成分组发布说明」。选择单个提交后可以要求「为该提交创建 GitHub 远端草稿，标签为 v1.0-test」。

| 工具 | 业务参数 | 返回与范围 |
| --- | --- | --- |
| L01 `list_releases` | 可选 `tag`、`page` | 每页 10 条。按发布时间识别首次发布，草稿不计入。最多核对 1,000 条可见记录，超出时标记未知并阻止创建。 |
| L02 `list_release_changes` | 完整 `base_sha`、`target_sha`，可选 `page` | 每页 20 个提交，按本页合并提交去重 PR，核实最多 30 个明确引用的编号。排除项、缺失项和来源单独列出。 |
| L03 `draft_changelog` | 与 L02 相同 | 按本页证据生成 Markdown。可编辑、复制、另存为 .md。未取全时草稿会提示核对其他页和缺失数据。 |
| L04 `create_release` | `tag`、`target_sha`、`title`、`body`、`visibility`，新标签标志 `create_tag` 由程序绑定 | 支持远端草稿 `draft`、预发布 `prerelease` 和正式发布 `published`。需要完整模式、Contents 写权限和单次确认。 |

先用 L01 核对拟发布标签。已有同名发布或标签指向其他提交时停止。审批框中编辑正文后，点击「更新预览，暂不发布」，核对新预览后再决定是否允许本次写入。创建后按远端 ID 回查正文、状态、链接和目标。结果不明时先去 GitHub 核对，禁止自动重发。

## 复验

仅调试构建支持将 `TRACEABLE_GITHUB_API` 指向 `http://127.0.0.1:<port>`。正式构建和携带令牌的客户端始终访问 GitHub。

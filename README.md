# TraceableEvaluableAgent

Windows 桌面工作台和命令行都能查询公开 GitHub PR。模型根据问题选择只读工具并提取 PR 编号，Python 核对编号并绑定仓库，Rust MCP 服务实时读取 GitHub，模型再根据结果回答。两个入口共用本机 SQLite 执行记录。

| 可以问什么 | 工具 | 可核对的证据 |
| --- | --- | --- |
| 来源和目标分支分别是什么？已合并吗？ | `get_pr_overview` | 标题、描述、作者、状态、仓库、分支、合并者与时间、改动统计 |
| 改了哪些文件？有重命名吗？ | `list_pr_files` | 文件路径、变更类型、重命名前的路径 |
| 谁参与了主讨论区？提了什么建议？ | `list_pr_comments` | 评论作者、时间、正文和原文链接，不包含行内评论和评审结论 |

可以在同一问题里组合两种查询，例如“目标分支是什么，改了哪些文件？”。桌面右上角的“PR 工具”显示本机 MCP 服务提供的工具、参数与示例，打开清单无需访问 GitHub 或模型服务。可查阅[三项工具的实际查询记录](docs/development/PR三工具验收.md)。

## 在 Windows 上运行

在仓库根目录打开 PowerShell。命令行需要 Python 3.14、uv、Rust stable MSVC 工具链、C++ Build Tools 和 Windows SDK。首次安装依赖需要网络。

```powershell
cargo build --locked -p traceable-mcp-server
uv sync --locked --project app
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

仅在根目录 `.env` 中填写以下三项。`.env.example` 会提交到 Git，请保持示例值为空。请使用支持 Chat Completions 工具调用的兼容模型。

| 变量 | 内容 |
| --- | --- |
| `LLM_API_KEY` | 模型服务的 API 密钥 |
| `LLM_BASE_URL` | 服务的 API 根地址，按提供方要求包含版本路径，如 `/v1` |
| `LLM_MODEL` | 模型标识符 |

```powershell
uv run --locked --project app --env-file .env traceable-agent query --repo octocat/Hello-World "PR #11914 改了哪些文件？"
uv run --locked --project app --env-file .env traceable-agent query --repo vuejs/core "PR #16684 合并到了哪个分支？主讨论区有哪些评论？"
```

也可以用 PowerShell 的 `$env:变量名` 设置这三项，去掉命令中的 `--env-file .env`。程序只读取进程环境。GitHub 查询采用匿名只读访问，无需 GitHub 令牌。请勿在问题里粘贴密钥。

- 每次查询通过 `--repo owner/repo` 选择会话。同一仓库复用会话。模型只提供 `pr_number`，不能更改仓库。模型服务会接收当前问题、工具定义及查询结果。
- 问题中提供一个编号，例如 `PR #11914`、`PR 11914` 或对应的 GitHub PR 链接。缺号、多号和模型编号不符时均不调用 GitHub。
- 最多返回 100 个文件、50 条主讨论区评论。PR 描述最多 6000 字符，单条评论最多 1500 字符，评论正文合计最多 14000 字符。出现“结果不完整”时可打开 GitHub 来源查看全文。
- GitHub 匿名额度耗尽时，程序会依据服务端提供的时间提示何时重试。如果第二次查询失败，仍可在结果里核对第一次取得的证据。
- 单次提交的总预算为 60 秒，最多执行两次工具，重复调用也计入。可用 Ctrl+C 取消。失败时可按任务 ID 查看已完成的步骤。

## 启动桌面开发版

先按上文构建 MCP 服务、同步 Python 环境并配置模型。桌面版还需 Node.js 24、npm 和 WebView2。首次运行或更新前端依赖后，在仓库根目录执行 `npm.cmd --prefix web ci`。

双击 [scripts/start-desktop.cmd](scripts/start-desktop.cmd)，或在仓库根目录运行以下命令。首次编译可能需要几分钟。

```powershell
.\scripts\start-desktop.cmd
```

脚本会读取本地 `.env`（如有），并通过 Tauri 启动 Vite。两者共用 [tauri.conf.json](crates/desktop/tauri.conf.json) 中的 `build.devUrl`。如本机端口冲突，请将此处的端口改为空闲端口，然后重启开发版。

### 在聊天中添加 PR

点击侧栏“新聊天”即可直接提问。要查询 PR，点击输入框左下角的 **＋ → 添加 PR**，填入公开仓库名并选择编号，或在仓库栏粘贴完整 GitHub PR 链接或 `vuejs/core#16684`。点击“添加到聊天”，再输入问题并按回车，无需重复编号。发送前可以点击附件更换 PR，或点击 × 移除。

每条消息可以附加一个 PR。发送带附件的问题会发起一次独立的实时查询，可以取消或查看执行记录。要查询最新状态或补查其他内容，点结果卡片上的 **再查此 PR**，输入新问题后发送。

不带附件时可以直接追问。模型会收到当前会话最近 12 轮内的问题、回答和成功的 PR 查询证据（每次查询最多 6000 个字符），这一轮不会重新访问 GitHub。

会话保存在本机 `data/local/history.sqlite3`。侧栏“历史会话”按最近活动排序，点击即可继续。新聊天从空白上下文开始。旧版未保存的单轮问答无法恢复。

### 选择 PR 和核对结果

1. 在聊天的“添加 PR”弹窗中填写公开仓库名（如 `octocat/Hello-World`），展开“PR 编号”。列表按创建时间从新到旧显示开放、已合并和已关闭的 PR，每页 50 条。点击“加载更多”可继续浏览。
2. 按编号或标题筛选已加载的 PR。要找更早的 PR，可输入完整编号（如 `11914`）并按回车。浏览和选择 PR 时，桌面端直接读取 GitHub，不调用模型或写入查询历史。
3. 点击“添加到聊天”，输入问题（如“改了哪些文件？”），无需再写编号。切换 PR 会保留草稿。点击发送或按回车提交，运行中可点击停止按钮取消查询。
4. 按模型实际调用的工具查看“概况”“变更文件”或“主讨论区”。文件超过 5 个时可按新旧路径筛选。点击来源链接可打开 GitHub，点击“评论原文”可定位到对应评论。
5. 点击结果卡片中的“执行记录”，展开各步请求、参数、结果和耗时。

## 查看历史

在桌面右上角选择 **PR 工具 → 查询记录**，可查看最近 50 条本机任务，包括聊天、旧版独立查询和命令行记录。打开记录只读取本地数据，不会重新请求模型或 GitHub，也不会改变聊天草稿。点击刷新按钮可更新列表或当前任务状态。

以下命令无需模型配置或网络。先查看最近 20 条任务，再用首列的完整 ID 查询单条记录。

```powershell
uv run --locked --project app traceable-agent history
$taskId = Read-Host "输入任务 ID"
uv run --locked --project app traceable-agent show $taskId
```

执行记录默认位于 `data/local/history.sqlite3`。可在子命令前加 `--database 路径` 指定其他数据库。记录包含提问、模型请求和回复、工具实际参数、结果或错误、步骤耗时与终态。意外退出后，下一次打开数据库会检查遗留的运行中任务并标记中断。根目录 `.env` 及 `data/local/` 已被 Git 忽略。

## 开发检查

先按上文构建 Rust 工具。Python 集成测试使用真实 MCP 子进程及本机模拟 HTTP 服务，无需外部凭据。

```powershell
cargo fmt --all -- --check
cargo clippy --locked --workspace --all-targets
cargo test --locked --workspace
cargo test --locked -p traceable-desktop -- --ignored
npm.cmd --prefix web test
npm.cmd --prefix web run build
uv run --locked --project app ruff check app
uv run --locked --project app black --check app/src app/tests
uv run --locked --project app pytest -q app/tests
```

[命令行验收记录](docs/development/命令行查询验收.md) · [桌面查询验收记录](docs/development/桌面查询验收.md) · [Python 应用](app/README.md) · [Rust MCP 服务](crates/mcp-server/README.md) · [项目章程](docs/development/项目章程.md) · [里程碑计划](docs/development/里程碑计划与风险清单.md)

# TraceableEvaluableAgent

命令行已支持查询单个 GitHub 公开仓库中一个 PR 的变更文件。模型选择工具并提取 PR 编号，Python 核对编号并注入会话绑定的仓库，Rust 工具通过 MCP stdio 返回 GitHub 文件列表及来源。执行记录保存在本地 SQLite。

这是[实施计划](docs/development/技术方案与工程规范.md)的第一步。当前 Vue / Tauri 桌面原型仍使用单轮对话，下一步接入同一套查询与历史功能。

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
```

也可以用 PowerShell 的 `$env:变量名` 设置这三项，去掉命令中的 `--env-file .env`。程序只读取进程环境。GitHub 查询采用匿名只读访问，无需 GitHub 令牌。请勿在问题里粘贴密钥。

- 每次查询通过 `--repo owner/repo` 选择会话。同一仓库复用会话。模型只提供 `pr_number`，不能更改仓库。模型服务会接收当前问题、工具定义及查询结果。
- 问题中提供一个编号，例如 `PR #11914`、`PR 11914` 或对应的 GitHub PR 链接。缺号、多号和模型编号不符时均不调用 GitHub。
- 文件列表、改动类型、重命名前的路径和 PR 链接来自工具。出现“结果不完整”时，程序只取了前 100 个文件，可打开来源链接核对其余变更。
- 单次提交的总预算为 60 秒，最多执行两次工具，重复调用也计入。可用 Ctrl+C 取消。失败时可按任务 ID 查看已完成的步骤。

## 启动桌面开发版

桌面窗口目前支持模型问答。PR 查询和历史记录请使用上面的命令行入口。Windows 上还需 Node.js 24、npm 和 WebView2。首次运行时在仓库根目录执行 `npm.cmd --prefix web ci` 安装前端依赖。

双击 [scripts/start-desktop.cmd](scripts/start-desktop.cmd)，或在仓库根目录运行以下命令。首次编译可能需要几分钟。

```powershell
.\scripts\start-desktop.cmd
```

脚本会读取本地 `.env`（如有），并通过 Tauri 启动 Vite。两者共用 [tauri.conf.json](crates/desktop/tauri.conf.json) 中的 `build.devUrl`。如本机端口冲突，请将此处的端口改为空闲端口，然后重启开发版。

## 查看历史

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
uv run --locked --project app ruff check app
uv run --locked --project app black --check app/src app/tests
uv run --locked --project app pytest -q app/tests
```

[命令行验收记录](docs/development/命令行查询验收.md) · [Python 应用](app/README.md) · [Rust MCP 服务](crates/mcp-server/README.md) · [项目章程](docs/development/项目章程.md) · [里程碑计划](docs/development/里程碑计划与风险清单.md)

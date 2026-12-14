# TraceableEvaluableAgent

Windows 桌面工作台和命令行都能查询公开 GitHub PR 的变更文件。模型选择工具并提取 PR 编号，Python 核对编号并注入会话绑定的仓库，Rust 工具通过 MCP stdio 返回 GitHub 文件列表及来源。两个入口共用本地 SQLite 执行记录。

桌面开发版支持实时进度、取消、结果核对和历史查询。原有单轮聊天仍可从“模型问答”进入。可查阅[桌面查询验收记录](docs/development/桌面查询验收.md)。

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

先按上文构建 MCP 服务、同步 Python 环境并配置模型。桌面版还需 Node.js 24、npm 和 WebView2。首次运行或更新前端依赖后，在仓库根目录执行 `npm.cmd --prefix web ci`。

双击 [scripts/start-desktop.cmd](scripts/start-desktop.cmd)，或在仓库根目录运行以下命令。首次编译可能需要几分钟。

```powershell
.\scripts\start-desktop.cmd
```

脚本会读取本地 `.env`（如有），并通过 Tauri 启动 Vite。两者共用 [tauri.conf.json](crates/desktop/tauri.conf.json) 中的 `build.devUrl`。如本机端口冲突，请将此处的端口改为空闲端口，然后重启开发版。

1. 进入“PR 查询”，填写公开仓库名（如 `octocat/Hello-World`），展开“PR 编号”。列表按创建时间从新到旧显示开放、已合并和已关闭的 PR，每页 50 条。点击“加载更多”可继续浏览。
2. 按编号或标题筛选已加载的 PR。要找更早的 PR，可输入完整编号（如 `11914`）并按回车。浏览和选择 PR 时，桌面端直接读取 GitHub，不调用模型或写入查询历史。
3. “查询问题”默认为空。选中 PR 后，直接输入问题（如“改了哪些文件？”），无需再写编号。切换 PR 会保留你输入的内容。点击“查询”或在问题框按回车提交，运行中可点击“取消”。
4. 在“变更文件”中核对文件路径和改动类型。点击来源链接可在浏览器打开 GitHub。文件超过 5 个时可按新旧路径筛选。
5. 点击“执行记录”展开各步请求、参数、结果和耗时。侧栏显示最近 50 次查询，点击记录即可查看，不会重新调用模型。使用命令行查询后可点击侧栏刷新。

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
cargo test --locked -p traceable-desktop -- --ignored
npm.cmd --prefix web test
npm.cmd --prefix web run build
uv run --locked --project app ruff check app
uv run --locked --project app black --check app/src app/tests
uv run --locked --project app pytest -q app/tests
```

[命令行验收记录](docs/development/命令行查询验收.md) · [Python 应用](app/README.md) · [Rust MCP 服务](crates/mcp-server/README.md) · [项目章程](docs/development/项目章程.md) · [里程碑计划](docs/development/里程碑计划与风险清单.md)

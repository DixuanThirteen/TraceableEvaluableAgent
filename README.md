# TraceableEvaluableAgent

Windows 桌面工作台和命令行都能查询公开 GitHub PR。模型根据问题选择只读工具并提取 PR 编号，Python 核对编号并绑定仓库，Rust MCP 服务实时读取 GitHub，模型再根据结果回答。执行记录保存在本机 SQLite。

| 可以问什么 | 工具 | 可核对的证据 |
| --- | --- | --- |
| 来源和目标分支分别是什么？已合并吗？ | `get_pr_overview` | 标题、描述、作者、状态、仓库、分支、合并者与时间、改动统计 |
| 改了哪些文件？有重命名吗？ | `list_pr_files` | 文件路径、变更类型、重命名前的路径 |
| 谁参与了主讨论区？提了什么建议？ | `list_pr_comments` | 评论作者、时间、正文和原文链接，不包含行内评论和评审结论 |

可以在同一问题里组合两种查询，例如“目标分支是什么，改了哪些文件？”。桌面右上角的“PR 工具”显示本机 MCP 服务提供的工具、参数与示例，打开清单无需访问 GitHub 或模型服务。可查阅[三项工具的实际查询记录](docs/development/PR三工具验收.md)。

## 在桌面端配置模型

使用当前源码启动或重新构建的桌面版，点击左下角 **设置 → 模型配置 → 新增配置**。首次打开且缺少配置时，也能从聊天区的「设置模型」直接进入表单。此时仍可浏览历史会话、PR 工具清单和查询记录。

切换设置分类时会保留正在填写的模型配置，关闭窗口会丢弃未保存的表单。外观选项会即时保存。

1. 填写显示名和兼容 Chat Completions 的服务地址，按服务要求保留版本路径，例如 `https://api.example.com/v1`。核对下方的域名和端口。仅本机回环服务允许使用 HTTP。
2. 填写 API Key。可以直接输入模型 ID，也可以点击「获取列表」，向当前地址的 `/models` 接口请求可选模型。服务不支持列表时仍可手填。
3. 默认思考强度建议选「跟随模型默认」。确认服务支持 `reasoning_effort` 后，可从[当前模型的档位](#调整当前会话的思考强度)中选择。查询 PR 还需要模型支持工具调用。
4. 选择「仅本次使用」或「在本机保存」，点击 **保存并使用**。前者退出后保留配置，重启需要重新填写密钥。后者将密钥存入当前用户的 Windows 凭据管理器。普通配置文件 `model-profiles.json` 与历史库同目录，只记录密钥引用。

设置中可编辑、切换、清除密钥或删除配置。编辑同一服务时，密钥留空表示保留，填新值表示替换。更换地址、端口或路径需要重新填写。清除密钥后，已选配置暂停使用，不会换用其他密钥。普通聊天与 PR 查询在提交时确定整套配置，切换只影响后续消息。若不希望将已有对话上下文交给新服务，请先新建聊天。

未选用配置时，桌面端可使用启动环境提供的完整一组 `LLM_BASE_URL`、`LLM_MODEL`、`LLM_API_KEY`，界面显示「环境变量」。开发版仅在三项进程变量都未设置时尝试读取仓库根目录的 `.env`，此时标注「开发目录 .env」。安装版不读取源码目录。命令行继续单独使用环境变量。

### 检查模型连接

在模型卡片或编辑表单中点击 **检查连接**。也可以直接检测开发环境配置。界面依次显示服务可达、模型回复、工具调用、检测时间和总耗时。真实服务最多收到两次模型请求，可能产生费用。检测只使用固定的短问题和临时函数定义，不读取当前聊天或仓库，也不会写入历史。编辑草稿可直接修正重试，保存后才用于聊天。

### 设置 GitHub

在 **设置 → GitHub** 中可匿名读取公开 PR，也可以输入个人访问令牌。点击 **检查连接** 测试当前令牌或新输入的令牌，点击 **保存令牌** 后，后续 PR 选择和查询才会使用新令牌。默认仅本次使用，勾选本机保存会写入 Windows 凭据管理器。切换到仅本次使用会删除原本机令牌，清除令牌后恢复匿名读取。

检测仅向 GitHub 读取公开样例仓库的 PR 列表。界面分别说明读取、Actions 重跑、创建发布的权限状态。无法确认目标仓库写权限时显示「待验证」。检测不会尝试写入。模型和 GitHub 的最近检测结果保留至应用退出。向量检索、通知服务暂时仅提供独立的状态页。详见[连接检测与外部服务验收](docs/development/连接检测与外部服务验收.md)。

### 外观与诊断

打开 **设置 → 外观**，可选浅色、深色或跟随系统，调整 12–20 px 界面字号和紧凑、标准、宽松三档密度。点击「恢复默认」会回到跟随系统、14 px、标准密度。设置保存在当前桌面应用的本机存储中。使用 `Ctrl + 加号`、`Ctrl + 减号` 缩放整个页面，`Ctrl + 0` 还原缩放。

窄窗口下从左上角展开侧栏。聚焦设置分类后用 ↑、↓ 切换，Home、End 跳到首尾。按 Esc 退出当前编辑或关闭弹窗。长代码、变更文件和用量表格可用 Tab 聚焦，再用方向键滚动。

打开 **设置 → 关于** 查看版本、数据目录和运行文件状态。「导出脱敏诊断」会在系统下载目录新建 JSON 文件，仅包含应用名称与版本、系统与架构、运行模式和文件是否存在。目录路径、密钥、模型配置和聊天内容均不会写入文件。详见[外观与可用性验收](docs/development/外观与可用性验收.md)。

## Windows 安装原型

使用 x64 安装程序 `TraceableEvaluableAgent_0.1.3_x64-setup.exe`，按向导安装到当前用户目录。从开始菜单打开应用即可查看「PR 工具」和本机查询记录。安装包内含 Vue 界面、Python Agent 与 Rust MCP 服务，不需要克隆仓库或另装 Python、Node.js、Rust。若机器缺少 WebView2 运行时，安装时需要联网下载。当前原型未做代码签名。

安装版使用 `%LOCALAPPDATA%\com.traceableevaluableagent.desktop\history.sqlite3`，与开发版分开。安装包不含模型密钥。2026-12-23 重新构建的 v0.1.3 已包含设置窗口，首次启动可直接在「设置 → 模型配置」中填写服务信息、检查连接并保存。Windows 11 标题栏与侧栏共用主题背景，最左侧按钮用于展开或收起侧栏。

12 月 15 日的同版本旧包没有设置窗口。如仍在使用旧包，可按下方方式一次性传入环境变量。两个安装程序的文件名相同，可用验收记录中的 SHA-256 区分。

在新的 PowerShell 窗口中运行以下命令。若自定义了安装目录，请同步修改第一行。密钥输入时不回显，不会保存到命令历史。

```powershell
$app = Join-Path $env:LOCALAPPDATA 'TraceableEvaluableAgent\TraceableEvaluableAgent.exe'
$env:LLM_BASE_URL = Read-Host '模型 API 根地址'
$env:LLM_MODEL = Read-Host '模型标识符'
$key = Read-Host '模型 API 密钥' -AsSecureString
try {
    $env:LLM_API_KEY = [System.Net.NetworkCredential]::new('', $key).Password
    Start-Process -FilePath $app
} finally {
    Remove-Item Env:LLM_API_KEY -ErrorAction SilentlyContinue
    $key.Dispose()
}
```

从源码生成安装程序，见 [Windows 构建与复测](scripts/README.md)。[安装原型验收记录](docs/development/Windows安装原型验收.md)包含本次构建的 SHA-256 和测试范围。最终版还需在干净 Windows 环境复验。

## 在 Windows 上运行开发版

在仓库根目录打开 PowerShell。命令行需要 Python 3.14、uv、Rust stable MSVC 工具链、C++ Build Tools 和 Windows SDK。首次安装依赖需要网络。

```powershell
cargo build --locked -p traceable-mcp-server
uv sync --locked --project app
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

如需运行下面的命令行示例，在根目录 `.env` 中填写以下三项。只用桌面版时可跳过这一步，直接[启动桌面开发版](#启动桌面开发版)。`.env.example` 会提交到 Git，请保持示例值为空。

| 变量 | 内容 |
| --- | --- |
| `LLM_API_KEY` | 模型服务的 API 密钥 |
| `LLM_BASE_URL` | 服务的 API 根地址，按提供方要求包含版本路径，如 `/v1` |
| `LLM_MODEL` | 模型标识符 |

```powershell
uv run --locked --project app --env-file .env traceable-agent query --repo octocat/Hello-World "PR #11914 改了哪些文件？"
uv run --locked --project app --env-file .env traceable-agent query --repo vuejs/core "PR #16684 合并到了哪个分支？主讨论区有哪些评论？"
```

也可以用 PowerShell 的 `$env:变量名` 设置这三项，去掉命令中的 `--env-file .env`。命令行只读取进程环境。GitHub 查询采用匿名只读访问，无需 GitHub 令牌。请勿在问题里粘贴密钥。

- 每次查询通过 `--repo owner/repo` 选择会话。同一仓库复用会话。模型只提供 `pr_number`，不能更改仓库。模型服务会接收当前问题、工具定义及查询结果。
- 问题中提供一个编号，例如 `PR #11914`、`PR 11914` 或对应的 GitHub PR 链接。缺号、多号和模型编号不符时均不调用 GitHub。
- 最多返回 100 个文件、50 条主讨论区评论。PR 描述最多 6000 字符，单条评论最多 1500 字符，评论正文合计最多 14000 字符。出现“结果不完整”时可打开 GitHub 来源查看全文。
- GitHub 匿名额度耗尽时，程序会依据服务端提供的时间提示何时重试。如果第二次查询失败，仍可在结果里核对第一次取得的证据。
- 每次查询最多执行两次工具，重复调用也计入。任务总预算默认 60 秒，单次模型请求超时设为超过 45 秒时，任务总预算相应延长到该超时值加 15 秒。可用 Ctrl+C 取消。失败时可按任务 ID 查看已完成的步骤。

### 固定一批问题的模型配置

`experiment` 读取一次环境配置，为整批 PR 问题固定模型和参数。省略 `--thinking` 时跟随模型默认。聊天中的临时设置不会影响这批任务。以下示例会请求真实模型和 GitHub，可能产生费用。

```powershell
uv run --locked --project app --env-file .env traceable-agent experiment --repo vuejs/core --thinking low "PR #16684 的目标分支是什么？" "PR #16684 合并了吗？"
```

## 启动桌面开发版

先按上文构建 MCP 服务、同步 Python 环境。桌面版还需 Node.js 24、npm 和 WebView2。首次运行或更新前端依赖后，在仓库根目录执行 `npm.cmd --prefix web ci`。

双击 [scripts/start-desktop.cmd](scripts/start-desktop.cmd)，或在仓库根目录运行以下命令。首次编译可能需要几分钟。

```powershell
.\scripts\start-desktop.cmd
```

脚本通过 Tauri 启动 Vite。两者共用 [tauri.conf.json](crates/desktop/tauri.conf.json) 中的 `build.devUrl`。如本机端口冲突，请将此处的端口改为空闲端口，然后重启开发版。

### 调整当前会话的思考强度

点击输入框右下角的模型名，或按 `Ctrl+Shift+M` 打开滑杆。拖动、点击刻度或使用方向键调节。按 Enter 确认并返回输入框，按 Esc 撤销本次调节。点击弹层内的模型名可打开模型配置。

| 模型 ID | 从左至右的档位 |
| --- | --- |
| 包含 `deepseek`，忽略大小写 | Low、High、Max |
| 其他 | Low、Medium、High、XHigh、Ultra |

右上角的重置按钮恢复「跟随模型默认」，请求中会省略思考参数。根据 [DeepSeek 思考模式说明](https://api-docs.deepseek.com/zh-cn/guides/thinking_mode/)，其默认档位显示为 High，旧配置中的 Medium 也按 High 读取。支持关闭的模型另有「关闭思考」选项。若服务拒绝指定的思考方式，可点击「使用模型默认重试」。

选择只影响当前会话之后的普通问答和 PR 查询。切换到其他会话再回来，仍会保留这次选择。切换模型配置、修改默认强度或重启应用后，恢复使用配置中的默认强度。

### 设置模型能力和生成参数

在 **设置 → 模型配置** 中新增或编辑配置。展开「模型能力」，按实际服务支持的范围勾选档位、关闭思考和采样选项，选择工具调用条件。初始档位根据模型 ID 预设，未联网探测。聊天滑杆会隐藏未勾选的档位。添加 PR 后，若当前设置与工具调用冲突，发送前会提示原因。

「高级选项」可设置单次请求超时（默认 45 秒）、最大输出量、温度、Top P 和上下文长度。留空的生成参数由服务决定。同时填写输出量和上下文长度时，输出量必须更小。应用按 UTF-8 字节保守估算输入量，预留指定输出量，必要时移除最早的完整历史问答。若当前问题和工具证据仍放不下，会提示调整预算。

展开普通回复下方的用量摘要或 PR 的「执行记录」，可查看本次配置及各次调用返回的模型和 token 用量。服务未报告的用量标为「未知」。测试步骤见[思考方式与生成参数验收](docs/development/思考方式与生成参数验收.md)。

### 在聊天中添加 PR

点击侧栏“新聊天”即可直接提问。要查询 PR，点击输入框左下角的 **＋ → 添加 PR**，填入公开仓库名并选择编号，或在仓库栏粘贴完整 GitHub PR 链接或 `vuejs/core#16684`。点击“添加到聊天”，再输入问题并按回车，无需重复编号。发送前可以点击附件更换 PR，或点击 × 移除。

每条消息可以附加一个 PR。发送带附件的问题会发起一次独立的实时查询，可以取消或查看执行记录。要查询最新状态或补查其他内容，点结果卡片上的 **再查此 PR**，输入新问题后发送。

不带附件时可以直接追问。模型会收到当前会话最近 12 轮内的问题、回答和成功的 PR 查询证据（每次查询最多 6000 个字符），这一轮不会重新访问 GitHub。

开发版会话保存在本机 `data/local/history.sqlite3`。侧栏“历史会话”按最近活动排序，点击即可继续。新聊天从空白上下文开始。旧版未保存的单轮问答无法恢复。

### 选择 PR 和核对结果

1. 在聊天的“添加 PR”弹窗中填写公开仓库名（如 `octocat/Hello-World`），展开“PR 编号”。列表按创建时间从新到旧显示开放、已合并和已关闭的 PR，每页 50 条。点击“加载更多”可继续浏览。
2. 按编号或标题筛选已加载的 PR。要找更早的 PR，可输入完整编号（如 `11914`）并按回车。浏览和选择 PR 时，桌面端直接读取 GitHub，不调用模型或写入查询历史。
3. 点击“添加到聊天”，输入问题（如“改了哪些文件？”），无需再写编号。切换 PR 会保留草稿。点击发送或按回车提交，运行中可点击停止按钮取消查询。
4. 按模型实际调用的工具查看“概况”“变更文件”或“主讨论区”。文件超过 5 个时可按新旧路径筛选。点击来源链接可打开 GitHub，点击“评论原文”可定位到对应评论。
5. 点击结果卡片中的“执行记录”，展开各步请求、参数、结果和耗时。

## 查看历史

在桌面右上角选择 **PR 工具 → 查询记录**，可查看当前数据库最近 50 条任务。开发版默认与命令行共用数据库，安装版使用独立数据库。打开记录只读取本地数据，不会重新请求模型或 GitHub，也不会改变聊天草稿。点击刷新按钮可更新列表或当前任务状态。

以下命令无需模型配置或网络。先查看最近 20 条任务，再用首列的完整 ID 查询单条记录。

```powershell
uv run --locked --project app traceable-agent history
$taskId = Read-Host "输入任务 ID"
uv run --locked --project app traceable-agent show $taskId
```

执行记录默认位于 `data/local/history.sqlite3`。可在子命令前加 `--database 路径` 指定其他数据库。记录包含提问、模型请求和回复、工具实际参数、结果或错误、步骤耗时与终态。意外退出后，下一次打开数据库会检查遗留的运行中任务并标记中断。根目录 `.env` 及 `data/local/` 已被 Git 忽略。

## 开发检查

先按上文构建 Rust 工具。Python 集成测试使用真实 MCP 子进程及本机模拟 HTTP 服务，无需外部凭据。Rust 的 `--ignored` 检查包含 Windows 凭据管理器实测，会写入并清理唯一命名的临时测试条目。详见[模型配置验收](docs/development/模型配置验收.md)。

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

[命令行验收记录](docs/development/命令行查询验收.md) · [桌面查询验收记录](docs/development/桌面查询验收.md) · [Python 应用](app/README.md) · [Rust MCP 服务](crates/mcp-server/README.md)

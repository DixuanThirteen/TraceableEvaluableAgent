# Tauri 桌面端

开发启动方法见[根目录 README](../../README.md#启动桌面开发版)。安装版由 [Windows 构建脚本](../../scripts/README.md) 使用 [安装配置](tauri.installer.conf.json) 构建。资源映射只在打包时合入，首次开发或测试无需提前生成安装资源。

- `main.rs` 注册问答、会话列表、会话详情、内置工具清单、PR 选择与查询、逐项审批、取消、查询历史和打开来源等命令。打开来源时会重新校验仓库与编号，构造 GitHub PR 页面地址。查看评论原文时只允许附加由正整数 ID 构造的评论锚点。
- `bridge.rs` 在开发版使用 `app/.venv` 的 Python。安装版从资源目录启动 `runtime/agent/traceable-agent.exe`，普通聊天加 `chat` 参数，其他请求无参数。壳将 `runtime/traceable-mcp-server.exe` 的绝对路径和用户数据目录分别通过 `TRACEABLE_MCP_SERVER` 与 `TRACEABLE_AGENT_DATA_DIR` 传给 Agent。每个请求使用单独的子进程，通过标准输入输出交换 JSON。查询进度经 Tauri Channel 传给 Vue，最终结果直接返回。查询时只允许一个活动任务，历史读取独立执行。
- `models.rs` 管理配置和选择状态，`models/endpoint.rs` 校验地址并按需获取模型列表，`models/environment.rs` 读取完整启动配置，`models/generation.rs` 校验思考方式、工具调用条件和生成参数。普通问答、PR 查询与手动模型检测通过标准输入传递模型快照。子进程按允许清单继承系统变量。
- `github.rs` 管理 GitHub 独立凭据、手动连接检测和只读客户端。开发版与安装版使用不同的凭据目标。只有 PR 查询的 Agent 进程会收到本次任务的 GitHub 令牌。
- `credentials.rs` 封装 Windows 凭据管理器。凭据引用与运行环境、用途、配置 ID 和完整服务地址绑定。会话密钥仅在桌面进程内保管。配置读写和新任务获取快照共用文件锁，网络请求期间释放锁。
- `diagnostics.rs` 为「关于」提供 `get_app_info` 和 `export_diagnostics`。前者返回本机数据目录，后者只序列化应用和构建信息、运行模式与文件存在状态，在系统下载目录独占创建新文件。诊断不发起网络请求，也不读取凭据或历史内容。
- `windows.rs` 使用 Windows Job Object 管理 Python 和下游进程。正常取消通过控制消息请求 Python 保存终态。桌面非正常退出时，下一次读取历史会检查并恢复中断任务。

运行 `cargo test --locked -p traceable-desktop -- --include-ignored` 可额外验证真实 Python 子进程、模型切换、取消及断开流程，并在 Windows 凭据管理器中读写和删除一项临时测试凭据。需先按 README 安装 Python 依赖并构建调试版 MCP。

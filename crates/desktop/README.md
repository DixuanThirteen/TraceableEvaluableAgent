# Tauri 桌面开发版

启动方法见[根目录 README](../../README.md#启动桌面开发版)。当前开发版依赖本地 Python 虚拟环境和调试版 MCP 可执行文件，尚未启用安装包。

- `main.rs` 注册问答、会话列表、会话详情、PR 工具清单、PR 选择与查询、取消、查询历史和打开来源等命令。打开来源时会重新校验仓库与编号，构造 GitHub PR 页面地址。查看评论原文时只允许附加由正整数 ID 构造的评论锚点。
- `bridge.rs` 启动 `python -I -X utf8 -m traceable_agent.desktop`。每个请求使用单独的子进程，标准输入输出按行交换 JSON。查询进度经 Tauri Channel 传给 Vue，最终结果直接返回。查询时只允许一个活动任务，历史读取独立执行。
- `windows.rs` 使用 Windows Job Object 管理 Python 和下游进程。正常取消通过控制消息请求 Python 保存终态。桌面非正常退出时，下一次读取历史会检查并恢复中断任务。

运行 `cargo test --locked -p traceable-desktop -- --include-ignored` 可额外验证真实 Python 子进程的取消和断开流程，需先按 README 安装 Python 依赖。

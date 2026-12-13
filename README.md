# TraceableEvaluableAgent

一个本地运行的研发效能 Agent 桌面应用。用户围绕选定的 GitHub 仓库提问，模型选择工具，本地程序检查并执行工具调用，返回带来源证据的结果，并保存可追溯、可评测的执行记录。

当前阶段：已完成基础开发环境验收和项目目录初始化。仓库尚未包含可运行应用、依赖清单或构建命令。

## 技术方向

| 部分 | 技术与职责 |
| --- | --- |
| 桌面壳 | Tauri 2 / Rust，管理窗口和本地子进程 |
| 前端 | Vue 3 / TypeScript / Vite，展示会话、执行事件、结果和评测信息 |
| 本地应用服务与 Agent | Python，管理会话、模型调用、执行控制和评测 |
| 工具服务 | Rust，使用标准 MCP 和本地 stdio，首版一个服务进程 |
| 存储 | SQLite 和本地文件 |
| 外部访问 | GitHub API 和 LLM API |

界面与 Python 之间采用本地 HTTP 还是进程通信，仍需原型验证。框架依赖、版本和打包方式在后续初始化对应模块时确定。

## 目录结构

```text
TraceableEvaluableAgent/
├── crates/
│   ├── desktop/              # Tauri 桌面壳
│   │   └── src/
│   └── mcp-server/           # 一个 Rust MCP 工具服务
│       └── src/
├── app/                      # Python 应用服务、Agent 与评测
│   ├── src/
│   │   └── traceable_agent/
│   └── tests/
├── web/                      # Vue 前端
│   ├── src/
│   └── public/
├── data/
│   ├── tasks/                # 开发任务和正式评测任务
│   ├── tools/                # 工具描述实验材料
│   ├── fixtures/             # 脱敏的测试与回放样本
│   └── experiments/          # 整理后的实验配置与结果
├── scripts/                  # 开发、检查和打包脚本
└── docs/
    ├── development/          # 环境、架构决策和开发说明
    ├── preliminary/          # 已有前期材料，沿用原有 Git 忽略规则
    └── reports/              # 已有毕业设计报告材料
```

空目录通过 `.gitkeep` 保留。各模块的 README 说明职责；后续随实际代码增加内部目录。

## 首个功能与边界

首个功能是查询指定仓库、指定 PR 修改了哪些文件：模型选择查询工具，本地 MCP 服务查询 GitHub，返回文件列表和来源链接，并保存最基本的执行记录。

首版仅查询、分析和生成本地草稿。重跑 CI、发布 Release、发送外部消息等写操作延后。首版不需要 Docker、独立数据库服务器、向量库或 GPU。

## 开发准备

Windows 开发环境需要 Git、Node.js/npm、Python、Rust stable MSVC 工具链、C++ Build Tools、Windows SDK 和 WebView2；使用 uv 管理 Python 项目环境，Rust 使用 rustfmt 和 Clippy。

本次仅初始化目录。后续为各模块添加依赖清单与锁文件，再提供经过验证的安装、启动和检查命令。`Cargo.lock`、`uv.lock` 及选定前端包管理器的锁文件应纳入版本管理。

真实 API 密钥不进入源码、任务集或日志。本地 `.env` 文件及 `data/local/` 已被忽略；后者仅预留给开发期间的本地数据，不决定最终桌面应用的数据目录。供提交的配置示例只填写占位值。

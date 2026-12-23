# Vue 桌面工作台

从[启动脚本](../scripts/start-desktop.cmd)运行 Tauri 开发版，窗口依赖原生 Tauri 命令。Vite 从桌面配置读取本机地址和端口。

- `src/App.vue` 管理新聊天和历史会话。`src/useChats.ts` 根据当次消息的附件选择普通问答或 PR 查询，`src/components/ChatView.vue` 展示对话与查询结果。
- `src/main.ts` 在挂载界面前调用 `src/appearance.ts` 读取本机偏好并监听系统配色。新页面沿用 `src/theme.css` 中的文字、背景、焦点、状态、代码块与图表变量，字号随根字号缩放，列表间距使用 `--row-space` 或 `--space`。
- `src/components/ModelSettingsDialog.vue` 管理分类导航和编辑焦点。`AppearanceSettings.vue` 修改外观，`AboutSettings.vue` 展示本机状态并调用桌面端导出脱敏诊断。
- `src/components/PullRequestPicker.vue` 通过 `src/usePullRequests.ts` 分页读取公开仓库的 PR，支持按编号查找和按标题筛选。表单将所选编号与手写问题分别提交给 Tauri，桌面端在调用 Python 前组合两者。
- `src/useQueries.ts` 处理聊天中的 PR 任务提交、进度和取消。`src/components/QueryHistory.vue` 与 `src/useQueryHistory.ts` 负责“PR 工具 → 查询记录”的本机只读回放，独立于聊天草稿和附件。
- `src/components/RepositoryField.vue` 支持粘贴 GitHub PR 链接或 `owner/repo#编号`。选择 PR 或打开历史时不会自动提问。`PrToolCatalog.vue` 从本机 MCP 服务读取三种工具说明。
- `src/query.ts` 核对仓库、编号、概况、变更文件和主讨论区评论及来源。`components/QueryResult.vue` 分别显示模型摘要、各项工具证据和执行记录。历史会话及旧查询标记为“历史回放”。

在项目根目录运行 `npm.cmd --prefix web test` 执行 Vitest，运行 `npm.cmd --prefix web run build` 做类型检查和生产构建。

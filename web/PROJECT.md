# Vue 桌面工作台

从[启动脚本](../scripts/start-desktop.cmd)运行 Tauri 开发版，窗口依赖原生 Tauri 命令。Vite 从桌面配置读取本机地址和端口。

- `src/App.vue` 管理查询表单、侧栏、历史和进度，保留独立的“模型问答”入口。
- `src/components/PullRequestPicker.vue` 通过 `src/usePullRequests.ts` 分页读取公开仓库的 PR，支持按编号查找和按标题筛选。表单将所选编号与手写问题分别提交给 Tauri，桌面端在调用 Python 前组合两者。
- `src/useQueries.ts` 处理任务提交、取消和异步选择，防止迟到的历史响应覆盖新选择。
- `src/query.ts` 从工具事件核对仓库、编号、来源及文件字段。`components/QueryResult.vue` 分别显示模型摘要、工具证据和执行记录。

在项目根目录运行 `npm.cmd --prefix web test` 执行 Vitest，运行 `npm.cmd --prefix web run build` 做类型检查和生产构建。

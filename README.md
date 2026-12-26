# TraceableEvaluableAgent

**从 GitHub Issue 追到 PR 和提交，用原始记录核对每个结论。**

TraceableEvaluableAgent 是一款面向公开 GitHub 仓库的 AI 助手，提供 Windows 桌面端和命令行。你可以用它了解一次拉取请求（Pull Request，简称 PR）改了什么，也可以复查模型查了哪些数据、用了多长时间，以及回答是否与查询结果一致。

**[下载 v0.2.1 Windows x64 安装包](https://github.com/DixuanThirteen/TraceableEvaluableAgent/releases/download/v0.2.1/TraceableEvaluableAgent_0.2.1_x64-setup.exe)** · [发布说明](https://github.com/DixuanThirteen/TraceableEvaluableAgent/releases/tag/v0.2.1) · [SHA-256 校验文件](https://github.com/DixuanThirteen/TraceableEvaluableAgent/releases/download/v0.2.1/SHA256SUMS.txt) · [使用指南](docs/使用指南.md) · [代码仓库服务验收](docs/development/代码仓库服务验收.md)

**v0.2.1 正式版**内置 7 个只读仓库工具和 4 个 GitHub Actions 工具。在桌面端点击 **＋**，绑定公开仓库或选定对象后直接提问。模型可自动查询 PR、搜索工作项、读取 Issue、查看提交和路径历史。[查看桌面提问示例](docs/使用指南.md#在桌面端使用七个仓库工具)。命令行可按 PR 或 CI 运行 ID 提问。

## 一次 PR 查询

假设你正在整理新版本的发布说明，想确认搜索功能是否已经合并，以及这次改动涉及哪些文件。选中对应的 PR 后，可以直接提问。

> 这个 PR 合并到了哪个分支？改了几个文件，有重命名吗？

助手会分别查询 PR 概况和变更文件。下图的示例中，`feat/search` 已合并到 `main`，共改动 3 个文件。其中一个测试文件从 `tests/find.test.ts` 重命名为 `tests/search.test.ts`。

![深色主题下的 PR 查询结果，包含回答摘要、已核对事实和三个文件的变更类型](docs/images/pr-query.png)

*两张截图均来自 v0.1.5 桌面界面，仓库、会话和查询结果使用示例数据。*

## 七个只读仓库工具

| 想解决的问题 | 工具 | 可核对的证据 |
| --- | --- | --- |
| PR 从哪个分支合入？ | `get_pr_overview` | 标题、说明、合并状态、来源和目标分支及两端 SHA |
| 哪些目录改动最多？ | `list_pr_files` | 路径、旧路径、增删行数、差异片段和本页目录统计 |
| 谁批准了 PR？哪些代码行有讨论？ | `list_pr_comments` | 分别查询主讨论、评审和行内讨论，定位原文和行号 |
| 有哪些待处理的问题？ | `search_work_items` | 按类型、状态、作者、标签、关键词及创建时间筛选 Issue 和 PR |
| 哪个 PR 引用了这条 Issue？ | `get_issue` | 正文、标签、经办人、讨论和时间线中的明确关联 |
| 某次提交改了什么？ | `get_commit` | 完整 SHA、作者、说明、父提交和变更路径 |
| 谁熟悉这个文件？ | `list_path_commits` | 固定版本和路径，依据历史提交列出贡献者和评审候选人 |

### 从一条 Issue 核对评审人

以 [cli/cli 的 Issue #15390](https://github.com/cli/cli/issues/15390) 为例，时间线指向 [PR #15407](https://github.com/cli/cli/pull/15407)。两个变更文件都在 `pkg/cmd/auth/shared/gitcredentials` 目录下。

- **谁实际批准了 PR？** [评审原文](https://github.com/cli/cli/pull/15407#pullrequestreview-6444708084)显示批准人是 `BagToad`。
- **还有谁熟悉相关代码？** 在 PR 的目标版本上查 `helper_config.go`，可以找到 `williammartin` 的[历史提交](https://github.com/cli/cli/commit/e07a26d81cc879f27690a0a431d16833564cd1bf)。这条记录支持把他列为评审候选人。

[复制示例，逐步复查这条证据链](docs/使用指南.md#从-issue-追到变更和评审人)。直接调用仓库服务无需配置模型，也不会修改 GitHub 数据。

## 如何核对回答

结果卡把模型生成的**回答摘要**和工具返回的证据分开展示。点击「来源」或带步骤编号的「定位」按钮，可核对原始工具结果。

**v0.2.1 正式版**新增[GitHub Actions 排查与重跑](docs/使用指南.md#排查和重跑-github-actions)。可从 PR、提交、分支或 CI 运行查询作业、检查注释和脱敏日志。重跑失败作业需要完整模式、对应仓库的 Actions 写权限和单次审批。

桌面端在回答上方逐条显示查询进度。点击「思考路径」或「工具调用」可分别收起和展开。下图为 v0.2.0 的「执行记录」界面，供对照。

以刚才的文件重命名为例，可以在执行记录中核对两件事。

- **查的是哪个 PR？** 第 9 步调用了 `list_pr_files`，参数里记录了仓库 `demo/atlas` 和 PR 编号 `42`。
- **文件名真的变了吗？** 第 10 步保存了返回的文件列表，可以逐项对照原路径、新路径和变更类型。

![浅色主题下的执行记录，筛选出两次工具调用并展开第 9 步的仓库和 PR 编号](docs/images/query-trace.png)

如果某一步失败，已经取得的证据仍可查看。遇到内容截断或数据不完整时，结果卡会提示需要进一步核对的地方。

## 继续追问与回看

- **基于已有证据追问**　在同一会话里接着问「刚才那个测试文件原来叫什么？」，可以沿用上一次的查询结果。
- **重新查询**　PR 有了新提交时，可以重新从 GitHub 获取数据，并保留之前的记录供对照。
- **管理历史**　按关键词搜索会话，按仓库或任务状态筛选，也可以置顶、归档和导出历史数据。

## 比较模型表现

在命令行中，可以固定模型和生成参数，批量运行同一组 PR 问题。换一个模型再运行一遍，就能对照两次的工具选择、返回证据、回答和耗时，判断差异出在哪一步。

会话和执行记录保存在本机，回看历史无需再次调用模型。发起新问题时，所选模型服务会收到问题、相关上下文和工具结果。

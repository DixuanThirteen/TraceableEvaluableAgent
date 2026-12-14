# PR 三项只读工具验证记录

2026-12-14，在 Windows 开发版 v0.1.1 验证。打开桌面右上角的“PR 工具”，可以核对本机 MCP 服务提供的 `get_pr_overview`、`list_pr_files`、`list_pr_comments` 及参数说明。点击清单只启动本机服务。

## 真实查询

下表使用本机配置的模型和 GitHub 公开接口。任务 ID 对应本机 `data/local/history.sqlite3`，数据库未纳入 Git。可按 [README](../../README.md#查看历史) 的方法读取原始事件。GitHub 当前状态可能随时间变化。

| 公开 PR 与问题 | 观察到的结果 | 本机任务 ID |
| --- | --- | --- |
| [octocat/Hello-World #11913](https://github.com/octocat/Hello-World/pull/11913) 的来源和目标分支是什么，是否已合并，改动了哪些文件？ | 模型调用概况和文件两个工具。从 `sprashant9933/Hello-World` 的 `feature/fork-practice` 指向 `octocat/Hello-World` 的 `master`，当时尚未合并，新增 `ForkPractice.txt`。桌面历史可以切换两组证据和 10 步执行记录。 | `c8b252bdc661460f9257a3fe9e577596` |
| [vuejs/core #16684](https://github.com/vuejs/core/pull/16684) 合并到了哪个分支，主讨论区有哪些评论？ | 首次查询收到 HTTP 403，任务标为失败。保留的概况显示 `perf/vapor-delegated-event-owner` 合并到 `minor`，合并者为 `edison1105`，评论计数为 3。此记录没有取得评论正文。 | `805d16cf6f4544fab5a0615ae1a749ca` |

## 同一公开 PR 的三项查询

匿名额度恢复后，针对 [vuejs/core #16684](https://github.com/vuejs/core/pull/16684) 分别提问，三次请求均成功。以下工具名来自执行记录，仓库和编号均与所选 PR 一致。

| 提问 | 模型所选工具与证据 | 本机任务 ID |
| --- | --- | --- |
| 从哪个分支合并到了哪里？谁合并的？ | 桌面调用 `get_pr_overview`，合并者为 `edison1105`，从 `perf/vapor-delegated-event-owner` 合并到 `minor`。 | `af10cfc2d5a840cdb2ed3cf7ac3b9f0a` |
| 改了哪些文件？请简短概括。 | 命令行调用 `list_pr_files`，取得 [9 个修改文件](https://github.com/vuejs/core/pull/16684/files)，其中 5 个属于 `compiler-vapor`，4 个属于 `runtime-vapor`。 | `a66ddea432344f60b0f8efcc66bcec7c` |
| 主讨论区有哪些评论？请用一句话概括。 | 命令行调用 `list_pr_comments`，取得 [CodeRabbit](https://github.com/vuejs/core/pull/16684#issuecomment-7691957020)、[pkg-pr-new](https://github.com/vuejs/core/pull/16684#issuecomment-7691970767) 和 [GitHub Actions](https://github.com/vuejs/core/pull/16684#issuecomment-7691985029) 的 3 条评论。每条保存了前 1500 个字符，桌面回放提示内容不完整，可展开已保存的正文。 | `0661d7f03f1f4442a9ea8a43ecf2af53` |

最后重试首次失败的复合问题，任务 `fc19340a82014847a05532ab2346c4af` 在 5.73 秒内成功返回概况和评论两组证据。原来的失败记录仍可单独打开。

## 桌面与回归检查

后续将桌面查询入口统一到聊天的“＋ → 添加 PR”。移除独立查询页后，已在桌面“PR 工具 → 查询记录”重新打开上表的复合查询并核对证据和执行记录。下文有关独立页面的操作仅记录当时的验证过程。

- 在新聊天的“添加 PR”中粘贴 `vuejs/core#16684`。首轮任务 `978be6412b5e41d5bfa69b0b59e1cf74` 调用概况和文件工具，按问题要求仅回答目标分支 `minor` 和文件数 9。第二轮不带附件追问来源分支和一条文件路径，模型给出 `perf/vapor-delegated-event-owner` 和 `packages/runtime-vapor/src/index.ts`。这两个值均与首轮工具证据一致，未出现在首轮回答里。核对 SQLite 确认第二轮没有产生新的 PR 任务。
- 粘贴完整的 GitHub PR 链接，仓库栏与编号同步更新，问题框保持空白。点击示例问题只填入文字。
- 打开旧版文件查询会话，结果带有“历史回放”标记。点“再查此 PR”后原来的 `octocat/Hello-World#11914` 出现在输入框上方，可移除，未自动发送。
- 本机模拟接口覆盖普通 Issue 拦截、空讨论区、正文与分页截断、匿名额度提示、评论原文链接校验，以及复合查询中第二步失败时保留已有结果。
- Python 153 项、Rust 21 项、前端 103 项测试通过。Rust 测试包含启动真实 Python 子进程的取消与断开检查。Ruff、Black、rustfmt、Clippy、前端类型检查与构建通过。
- 本次验证使用开发版。未验收安装包、断网演示或模型对照实验。

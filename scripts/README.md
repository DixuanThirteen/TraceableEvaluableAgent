# 开发脚本

Windows 下双击 `start-desktop.cmd` 启动 Tauri 开发版，或在项目根目录运行 `.\scripts\start-desktop.cmd`。脚本会定位桌面工程并启动前端和桌面进程。模型可在侧栏设置。开发版由 Rust 桌面壳读取已有模型配置或完整环境，不再由 Node 加载仓库根目录的 `.env`。

[verify_a2.py](verify_a2.py) 使用临时数据库核验普通问答和公开 PR 查询。仅显式传入 `--live` 才会发出真实请求，可能产生费用。命令及核验结果见[思考方式与生成参数验收](../docs/development/思考方式与生成参数验收.md)。

依赖安装与配置见[启动桌面开发版](../docs/使用指南.md#启动桌面开发版)。开发服务器仅监听本机地址。启动失败时窗口会保留错误输出。

## 构建 Windows x64 安装包

在 Windows x64 上准备 Python 3.14、uv、Rust stable MSVC、C++ Build Tools、Windows SDK、Node.js 24 和 npm。首次构建要联网下载依赖和 Tauri 的 NSIS 工具。构建无需任何模型凭据。

```powershell
npm.cmd --prefix web ci
.\scripts\build-windows.cmd
```

安装程序生成在 `target/release/bundle/nsis/`。运行方法见 [Windows 安装与升级](../docs/使用指南.md#windows-安装与升级)。请分发该目录里的安装程序，桌面主程序单独复制会缺少运行资源。

脚本在 `target/packaging/venv` 创建独立环境，按 `app/uv.lock` 的运行依赖和 `packaging` 组构建 Agent。PyInstaller 以目录模式保留管道通信，入口为 [desktop_entry.py](desktop_entry.py)。再编译发行版 MCP，通过 [Tauri 安装配置](../crates/desktop/tauri.installer.conf.json) 仅映射这两项资源。前端由 Tauri 构建并嵌入主程序。开发目录、模型配置和本地历史无需复制。

## GitHub 浏览器授权

桌面端已内置项目 OAuth App 的公开 Client ID。应用所有者需在 [GitHub OAuth Apps](https://github.com/settings/developers) 打开对应应用，勾选 **Enable Device Flow** 并保存。仅修改这个开关无需重新打包。若 GitHub 返回 `device_flow_disabled`，请检查该开关和所选应用是否正确。参见 [GitHub 设备授权文档](https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/authorizing-oauth-apps#device-flow)。

独立发行版可在启动开发构建或打包前设置构建进程环境变量 `TRACEABLE_GITHUB_CLIENT_ID`，用自己的 OAuth App 公开标识覆盖默认值。该变量未设置时使用项目默认值，显式传入空字符串时隐藏浏览器授权入口。修改该变量后需重新构建。不要填写 Client Secret、个人令牌或密钥。两种构建都支持匿名读取和[手动创建个人令牌](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens#pre-filling-fine-grained-personal-access-token-details-using-url-parameters)。

授权只向 GitHub 请求公开信息，不申请额外 scope。GitHub 页面由系统默认浏览器打开。设备码与 OAuth 访问令牌均由 Rust 后端处理，前端只收到用户短码和保存状态。

### Windows 真实账号验收

在仓库根目录运行 `npm.cmd --prefix web run dev`，确认项目的 Vite 开发服务已启动。再从仓库根目录打开独立 PowerShell 会话。以下专项测试使用桌面端同一套授权弹窗和独立的内存凭据存储，不读取或替换已保存的 GitHub 令牌。

```powershell
$env:TRACEABLE_LIVE_GITHUB = '1'
try {
    cargo test --locked -p traceable-desktop github::login::tests::live_device_flow -- --ignored --exact --nocapture
} finally {
    Remove-Item Env:TRACEABLE_LIVE_GITHUB
}
```

在弹窗中点击「复制并打开 GitHub」，仅在 `https://github.com/login/device` 粘贴短码，核对应用、账号和权限后确认。看到已授权提示后关闭测试窗口。测试会检查公开 PR 列表及 `vuejs/core#16684` 详情，然后清空测试会话。清空本地会话不会撤销 GitHub 账号上的应用授权。

## 复测安装后的程序

测试从源码仓库运行，需要[开发环境](../docs/使用指南.md#在-windows-上运行开发版)和已构建的前端。将下方第一行替换为实际安装目录。两项测试使用临时数据库和本机模拟模型，不会发送在线请求。结束后可关闭该 PowerShell 窗口。

```powershell
$env:TRACEABLE_TEST_RESOURCE_DIR = Join-Path $env:LOCALAPPDATA 'TraceableEvaluableAgent'
cargo test --locked -p traceable-desktop --features custom-protocol installed_agent -- --ignored
uv run --locked --project app pytest -q app/tests/test_cli.py -k installed_chat
```

- Rust 测试从指定目录启动 Agent 和 MCP，读取三项工具，在收到模型请求进度后分别发出取消与断开信号，另起进程复查终态和事件。
- Python 测试通过安装版普通聊天入口发出中文问题，再用查询入口读回对话。检查只有一次本机模型请求，测试密钥未写入历史。

"""独立启动内置 MCP 服务。界面和 Agent 都从同一次核验的结果构建清单。"""

import asyncio
import json
import secrets
from collections import Counter
from contextlib import asynccontextmanager

from . import observation
from .approval import execute_write
from .catalog import QueryError, reconcile


def startup_timeout(service):
    # 通知子进程还需冷启动 Python、加载 MCP SDK。清单复核仍单独限时。
    return 20 if service.id == "notify" else 5


async def discover(session):
    tools = []
    cursor = None
    # 防止跨页重名、循环游标和异常服务持续占用任务时间。
    async with asyncio.timeout(5):
        for _ in range(16):
            page = await session.list_tools(cursor)
            tools.extend(page.tools)
            cursor = page.nextCursor
            if cursor is None:
                return tools
    raise QueryError("工具清单分页异常。")


class Registry:
    def __init__(self):
        self.modules = []
        self.tools = {}
        self._connections = {}
        self._revisions = Counter()
        self._verified = {}

    def register(self, service, specs, issues, connection=None, version=None):
        self.modules.append(
            {
                "id": service.id,
                "module": service.module,
                "issues": issues,
                "tools": [t.entry(version) for t in specs.values()],
            }
        )
        for name, tool in specs.items():
            self.tools[name] = tool
            self._connections[name] = connection

    async def call_tool(self, name, arguments, *, before_call=None):
        tool = self.tools.get(name)
        if not tool or not tool.read_only:
            raise QueryError("工具不可用或需要单独审批。")
        await self.recheck(tool)
        session, _ = self._connections[name]
        if before_call:
            before_call()
        try:
            response = await session.call_tool(name, arguments)
            observation.capture_http(response)
            return response
        except Exception:  # noqa: BLE001 - 服务异常中可能含有凭据。
            raise QueryError("工具服务连接中断，请在内置工具中重新连接。") from None

    async def recheck(self, tool):
        if self.tools.get(tool.name) is not tool:
            raise QueryError("所选工具已不可用。")
        session, _ = self._connections[tool.name]
        revision = self._revisions[session]
        # 服务不一定发送变更通知。每次派发前都重新拉取，分页期间收到变更则作废。
        try:
            valid, _ = reconcile([tool], await discover(session), set())
        except Exception:  # noqa: BLE001 - 不将服务原始错误传入历史。
            for name, connection in self._connections.items():
                if connection[0] is session:
                    self.tools.pop(name, None)
            raise QueryError("工具服务已断开或无法核验，请重新连接。") from None
        if (
            not valid
            or revision != self._revisions[session]
            or revision != self._verified.get(tool.name, revision)
            or self.tools.get(tool.name) is not tool
        ):
            self.tools.pop(tool.name, None)
            raise QueryError("工具已断开或声明变化，本次批准已失效。")
        self._verified[tool.name] = revision

    async def write(self, run, tool, arguments, number, identifier):
        async def dispatch(op):
            session, key = self._connections[op.name]
            if not key:
                raise QueryError("此服务未启用写入。")
            try:
                response = await session.call_tool(
                    op.name, json.loads(op.arguments), meta=op.proof(key)
                )
            except Exception:  # noqa: BLE001 - 发送后无法确认结果，一律冻结重试。
                return None
            observation.capture_http(response)
            return None if response.isError else response.structuredContent

        return await execute_write(
            run, self, tool, arguments, number, identifier, dispatch
        )


async def _serve(
    service, expected, conflicts, token, ready, closing, registry, stdio_client
):
    from mcp import ClientSession, StdioServerParameters
    from mcp.shared.message import SessionMessage
    from mcp.types import (
        JSONRPCMessage,
        JSONRPCNotification,
        ToolListChangedNotification,
    )

    async def on_message(message):
        if isinstance(getattr(message, "root", None), ToolListChangedNotification):
            registry._revisions[session] += 1

    key = secrets.token_bytes(32) if any(not t.read_only for t in expected) else None
    args = list(service.args)
    if token:
        args.append("--github-stdin")
    if key:
        args.append("--approval-stdin")
    params = StdioServerParameters(command=str(service.executable), args=args)
    try:
        if not service.executable.is_file():
            raise QueryError("找不到本机 MCP 工具服务，请检查安装文件或重新构建。")
        async with stdio_client(params) as streams, ClientSession(
            *streams, message_handler=on_message
        ) as session:
            async with asyncio.timeout(startup_timeout(service)):
                # SDK 环境白名单不含应用密钥。启动帧只发给对应的本机服务。
                for method, fields in (
                    ("local/github", {"token": token} if token else None),
                    ("local/approval", {"key": key.hex()} if key else None),
                ):
                    if fields:
                        frame = JSONRPCNotification(
                            jsonrpc="2.0", method=method, params=fields
                        )
                        await streams[1].send(SessionMessage(JSONRPCMessage(frame)))
                info = await session.initialize()
                if (
                    info.serverInfo.name != service.server
                    or not info.capabilities.tools
                ):
                    ready.set_result(({}, ["服务标识或工具能力不匹配"], None))
                    return
                specs, issues = reconcile(expected, await discover(session), conflicts)
            ready.set_result((specs, issues, (session, key), info.serverInfo.version))
            await closing.wait()
    except Exception as error:  # noqa: BLE001 - 单个 MCP 子进程异常必须隔离。
        if not ready.done():
            reason = (
                str(error)
                if isinstance(error, QueryError)
                else "服务断开、超时或清单格式异常，请重新连接。"
            )
            ready.set_result(({}, [reason], None))
        elif not closing.is_set():
            for tool in expected:
                registry.tools.pop(tool.name, None)


@asynccontextmanager
async def open_registry(services, *, full=False, github_token=None):
    # SDK 首次导入是同步操作。在启动各服务的连接计时前完成，避免误判所有服务超时。
    from mcp import stdio_client

    registry = Registry()
    closing = asyncio.Event()
    counts = Counter(tool.name for s in services for tool in s.tools)
    conflicts = {name for name, count in counts.items() if count > 1}
    pending = []
    try:
        # MCP SDK 使用 AnyIO 取消作用域。每个服务在独立任务中打开、使用和关闭管道。
        for service in services:
            expected = tuple(t for t in service.tools if t.read_only or full)
            if not expected:
                continue
            ready = asyncio.get_running_loop().create_future()
            token = (
                github_token
                if service.id in ("repo", "ci", "deps", "release", "docs")
                else None
            )
            task = asyncio.create_task(
                _serve(
                    service,
                    expected,
                    conflicts,
                    token,
                    ready,
                    closing,
                    registry,
                    stdio_client,
                )
            )
            pending.append((service, ready, task))
        if pending:
            limit = max(startup_timeout(s) for s, _, _ in pending) + 2
            await asyncio.wait([ready for _, ready, _ in pending], timeout=limit)
        for service, ready, task in pending:
            if ready.done():
                registry.register(service, *ready.result())
            else:
                task.cancel()
                registry.register(service, {}, ["连接本机服务超时。"])
        yield registry
    finally:
        closing.set()
        for _, ready, task in pending:
            if not ready.done():
                task.cancel()
        await asyncio.gather(*(task for _, _, task in pending), return_exceptions=True)
        registry.tools.clear()
        registry._connections.clear()
        registry._revisions.clear()
        registry._verified.clear()

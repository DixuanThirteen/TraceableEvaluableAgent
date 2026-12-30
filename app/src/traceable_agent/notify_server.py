"""通知 MCP 只从启动管道取得单次授权的验证密钥，不接收 GitHub 令牌。"""

import asyncio
import json
import sys
from importlib.metadata import version
from pathlib import Path

import anyio
from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server

from .approval import WriteVerifier
from .catalog import NOTIFY_NAMES, NOTIFY_TOOLS, QueryError
from .notifications import execute, outbound


async def serve():
    if "--approval-stdin" not in sys.argv:
        return
    frame = json.loads(sys.stdin.readline())
    if frame.get("method") != "local/approval":
        return
    verifier = WriteVerifier(bytes.fromhex(frame["params"]["key"]))
    server = Server("traceable-notify", version=version("traceable-agent"))

    @server.list_tools()
    async def tools():
        return [
            types.Tool(
                name=t.name,
                description=t.description,
                inputSchema=t.schema(),
                annotations=types.ToolAnnotations(
                    readOnlyHint=False,
                    destructiveHint=True,
                    idempotentHint=t.name == "cancel_reminder",
                ),
            )
            for t in NOTIFY_TOOLS
        ]

    @server.call_tool()
    async def call(name, arguments):
        context = server.request_context.meta
        meta = context.model_dump() if context else {}
        if (
            name not in NOTIFY_NAMES
            or "--database" not in sys.argv
            or not verifier.consume(name, arguments, meta, "notify:write")
            or name != "cancel_reminder"
            and arguments["source_task"] != meta["task"]
        ):
            raise ValueError("无有效审批。")
        database = Path(sys.argv[sys.argv.index("--database") + 1])
        try:
            outbound.set([])
            data = execute(database, name, arguments, meta["id"])
        except QueryError:
            data = {
                "id": meta["id"],
                "name": name,
                "repository": arguments["repository"],
                "target": arguments["target_id"],
                "source_task": arguments["source_task"],
                "message_id": "",
                "delivery": "blocked",
                "service_receipt": "",
                "status": "failed",
            }

        return types.CallToolResult(
            content=[
                types.TextContent(
                    type="text", text=json.dumps(data, ensure_ascii=False)
                )
            ],
            structuredContent=data,
            _meta={"traceable/http": outbound.get()},
        )

    # 直接共享 UTF-8 文本流，避免 SDK 临时包装器析构时关闭冻结程序的标准输出。
    async with stdio_server(
        anyio.wrap_file(sys.stdin), anyio.wrap_file(sys.stdout)
    ) as streams:
        await server.run(*streams, server.create_initialization_options())


def main():
    asyncio.run(serve())


if __name__ == "__main__":
    main()

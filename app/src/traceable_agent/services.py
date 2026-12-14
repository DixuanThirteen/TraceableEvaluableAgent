"""Adapters for the model and the local, read-only MCP server."""

import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from .validation import TOOL_NAME

if TYPE_CHECKING:
    from mcp import ClientSession

ROOT = Path(__file__).resolve().parents[3]
SERVER = (
    ROOT
    / "target"
    / "debug"
    / ("traceable-mcp-server.exe" if os.name == "nt" else "traceable-mcp-server")
)


class QueryError(Exception):
    """A failure whose message can be shown to the user and persisted."""


@asynccontextmanager
async def connect():
    # Start and validate the task before loading the two SDKs in a new process.
    from mcp import ClientSession, StdioServerParameters, stdio_client
    from openai import AsyncOpenAI

    from .llm_chat import model_config

    try:
        key, url, model = model_config()
    except RuntimeError as error:
        raise QueryError(str(error)) from error
    if not SERVER.is_file():
        raise QueryError(
            "找不到工具服务，请先运行 cargo build -p traceable-mcp-server。"
        )

    params = StdioServerParameters(command=str(SERVER))
    async with (
        AsyncOpenAI(api_key=key, base_url=url, timeout=45, max_retries=0) as client,
        stdio_client(params) as streams,
        ClientSession(*streams) as session,
    ):
        await session.initialize()
        tools = (await session.list_tools()).tools
        if [tool.name for tool in tools] != [TOOL_NAME]:
            raise QueryError("MCP 工具清单与当前只读范围不符。")
        tool = tools[0]
        # Only the application may supply the session's repository.
        schema = tool.inputSchema["properties"]["pr_number"]
        definition = {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description or "查询 PR 的变更文件",
                "parameters": {
                    "type": "object",
                    "properties": {"pr_number": schema},
                    "required": ["pr_number"],
                    "additionalProperties": False,
                },
            },
        }
        yield client, model, session, definition


async def complete(client, request: dict) -> dict:
    from openai import APIConnectionError, APIStatusError, APITimeoutError

    try:
        reply = await client.chat.completions.create(**request)
    except APITimeoutError as error:
        raise QueryError("模型请求超时。") from error
    except APIConnectionError as error:
        raise QueryError("无法连接模型服务，请检查网络和 LLM_BASE_URL。") from error
    except APIStatusError as error:
        raise QueryError(f"模型服务返回 HTTP {error.status_code}。") from error
    if not reply.choices:
        raise QueryError("模型未返回任何选项。")
    return reply.choices[0].message.model_dump(
        include={"role", "content", "tool_calls", "reasoning_content"},
        exclude_none=True,
    )


async def list_files(session: ClientSession, arguments: dict) -> dict:
    result = await session.call_tool(TOOL_NAME, arguments)
    if result.isError:
        message = getattr(result.content[0], "text", "") if result.content else ""
        raise QueryError(message or "GitHub 文件查询失败。")
    data = result.structuredContent
    if data is None and result.content:
        data = json.loads(result.content[0].text)
    repo = arguments["repository"]
    number = arguments["pr_number"]
    if (
        not isinstance(data, dict)
        or data.get("repository") != repo
        or data.get("pr_number") != number
        or data.get("source_url") != f"https://github.com/{repo}/pull/{number}"
        or not isinstance(data.get("incomplete"), bool)
        or not isinstance(data.get("files"), list)
        or not all(
            isinstance(file, dict)
            and isinstance(file.get("filename"), str)
            and isinstance(file.get("status"), str)
            and (
                file["status"] != "renamed"
                or isinstance(file.get("previous_filename"), str)
            )
            for file in data["files"]
        )
    ):
        raise QueryError("工具返回的文件数据或 PR 来源与查询不符。")
    return data

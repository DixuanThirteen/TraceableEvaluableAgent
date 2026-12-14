"""连接模型和本地 MCP 服务，核对工具清单并验证返回的 PR 证据。"""

import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from .validation import TOOL_RESULTS, valid_result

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
    """可向用户展示并写入执行记录的查询错误。"""


def model_tools(tools) -> list[dict]:
    # 同时对比数量和名称，避免同名工具被字典覆盖后漏检。
    by_name = {tool.name: tool for tool in tools}
    if len(tools) != len(TOOL_RESULTS) or by_name.keys() != TOOL_RESULTS.keys():
        raise QueryError("MCP 工具清单不匹配，请重新构建 traceable-mcp-server。")
    definitions = []
    for name in TOOL_RESULTS:
        tool = by_name[name]
        schema = tool.inputSchema
        properties = schema.get("properties", {})
        if (
            not tool.annotations
            or tool.annotations.readOnlyHint is not True
            or set(properties) != {"repository", "pr_number"}
            or set(schema.get("required", ())) != set(properties)
            or properties["repository"].get("type") != "string"
            or properties["pr_number"].get("type") != "integer"
            or not tool.description
        ):
            raise QueryError(f"MCP 工具 {name} 的只读声明或参数不符合预期。")
        # MCP 需要仓库和编号。只向模型开放编号，仓库由执行端从会话注入。
        definitions.append(
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": tool.description,
                    "parameters": {
                        "type": "object",
                        "properties": {"pr_number": properties["pr_number"]},
                        "required": ["pr_number"],
                        "additionalProperties": False,
                    },
                },
            }
        )
    return definitions


@asynccontextmanager
async def tool_session():
    """一次查询复用同一 MCP 会话，退出时依次关闭会话和子进程管道。"""
    from mcp import ClientSession, StdioServerParameters, stdio_client

    if not SERVER.is_file():
        raise QueryError(
            "找不到工具服务，请先运行 cargo build -p traceable-mcp-server。"
        )
    params = StdioServerParameters(command=str(SERVER))
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        await session.initialize()
        tools = (await session.list_tools()).tools
        yield session, model_tools(tools)


async def tool_catalog() -> list[dict]:
    """按查询时相同的校验规则读取本地工具说明，无需访问模型或 GitHub。"""
    async with tool_session() as (_, tools):
        return [
            {
                "name": tool["function"]["name"],
                "description": tool["function"]["description"],
            }
            for tool in tools
        ]


@asynccontextmanager
async def connect():
    from openai import AsyncOpenAI

    from .llm_chat import model_config

    try:
        key, url, model = model_config()
    except RuntimeError as error:
        raise QueryError(str(error)) from error
    async with (
        AsyncOpenAI(api_key=key, base_url=url, timeout=45, max_retries=0) as client,
        tool_session() as (session, tools),
    ):
        yield client, model, session, tools


async def complete(client, request: dict) -> dict:
    from openai import APIConnectionError, APIStatusError, APITimeoutError

    # 保留超时、连接失败和 HTTP 状态码等诊断信息，避免将服务端原始响应写入历史。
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


async def call_tool(session: ClientSession, name: str, arguments: dict) -> dict:
    result = await session.call_tool(name, arguments)
    if result.isError:
        message = getattr(result.content[0], "text", "") if result.content else ""
        raise QueryError(message or "GitHub PR 查询失败。")
    data = result.structuredContent
    # 兼容仅在文本块中返回 JSON 的 MCP 服务，两种形式都须通过同一套来源校验。
    if data is None and result.content:
        data = json.loads(result.content[0].text)
    if not valid_result(name, arguments, data):
        raise QueryError("工具返回的 PR 数据或来源与查询不符。")
    return data

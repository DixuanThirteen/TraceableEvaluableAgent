"""连接模型和本地 MCP 服务，核对工具清单并验证返回的 PR 证据。"""

import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from .model_config import ModelConfig, redact_text
from .runtime import runtime_path
from .validation import TOOL_RESULTS, valid_result

if TYPE_CHECKING:
    from mcp import ClientSession

SERVER = runtime_path(
    "TRACEABLE_MCP_SERVER",
    "target/debug/traceable-mcp-server" + (".exe" if os.name == "nt" else ""),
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
async def tool_session(github_token: str | None = None):
    """一次查询复用同一 MCP 会话，退出时依次关闭会话和子进程管道。"""
    from mcp import ClientSession, StdioServerParameters, stdio_client

    if not SERVER.is_file():
        if "TRACEABLE_MCP_SERVER" in os.environ:
            raise QueryError("找不到安装的 MCP 工具服务，请重新安装桌面应用。")
        raise QueryError(
            "找不到工具服务，请先运行 cargo build -p traceable-mcp-server。"
        )
    # SDK 的默认环境白名单不含模型凭据。不要把整个 os.environ 传给工具进程。
    args = ["--github-stdin"] if github_token else []
    params = StdioServerParameters(command=str(SERVER), args=args)
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        if github_token:
            # 仅本地服务启动时消费首帧。凭据不进入环境、命令行、工具参数或会话日志。
            from mcp.shared.message import SessionMessage
            from mcp.types import JSONRPCMessage, JSONRPCNotification

            frame = JSONRPCNotification(
                jsonrpc="2.0", method="local/github", params={"token": github_token}
            )
            await streams[1].send(SessionMessage(JSONRPCMessage(frame)))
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


def model_client(config: ModelConfig):
    """聊天和工具调用只使用此次提交的服务地址和凭据。"""
    from openai import AsyncOpenAI, DefaultAsyncHttpxClient, omit

    # 服务端可能在请求 ID 等响应头里回显鉴权值。Agent 不记录 SDK 的原始 HTTP 调试信息。
    for name in ("openai", "httpx2", "httpcore2"):
        parent = logging.getLogger(name)
        # 子日志器可单独开启 DEBUG，此时只限制父日志器不能阻止响应头泄漏。
        for logger in (parent, *parent.getChildren()):
            if logger.getEffectiveLevel() < logging.WARNING:
                logger.setLevel(logging.WARNING)

    # SDK 还会读取 OPENAI_CUSTOM_HEADERS 等变量，命令行也必须隔离这些额外请求头。
    headers = {}
    for line in os.getenv("OPENAI_CUSTOM_HEADERS", "").split("\n"):
        name, separator, _ = line.partition(":")
        if separator and name.strip().lower() != "authorization":
            headers[name.strip()] = omit
    headers.update(
        {
            "Authorization": f"Bearer {config.api_key}",
            "OpenAI-Organization": omit,
            "OpenAI-Project": omit,
        }
    )
    return AsyncOpenAI(
        api_key=config.api_key,
        base_url=config.base_url,
        default_headers=headers,
        http_client=DefaultAsyncHttpxClient(
            follow_redirects=False,
            trust_env=config.base_url.lower().startswith("https://"),
        ),
        timeout=config.timeout_seconds,
        max_retries=0,
    )


@asynccontextmanager
async def connect(config: ModelConfig, github_token: str | None = None):
    async with (
        model_client(config) as client,
        tool_session(github_token) as (session, tools),
    ):
        yield client, session, tools


def start_call(execution: dict) -> dict:
    # 发请求前先登记一次。失败、超时、取消或服务未报告时，保留未知用量。
    call = {
        "model": execution["model"],
        "promptTokens": None,
        "completionTokens": None,
        "totalTokens": None,
    }
    execution["calls"].append(call)
    return call


def _report_usage(call: dict, reply, api_key: str) -> None:
    # 仅提取服务报告的标量。请求 ID、扩展字段或缓存细目可能含敏感数据。
    model = getattr(reply, "model", None)
    if (
        isinstance(model, str)
        and 0 < len(model.strip()) <= 256
        and model.isprintable()
        and "<" not in model
        and redact_text(model, api_key) == model
    ):
        call["model"] = model.strip()
    usage = getattr(reply, "usage", None)
    for key, field in (
        ("promptTokens", "prompt_tokens"),
        ("completionTokens", "completion_tokens"),
        ("totalTokens", "total_tokens"),
    ):
        count = getattr(usage, field, None)
        if type(count) is int and 0 <= count < 2**53:
            call[key] = count


async def complete(client, request: dict, call: dict) -> dict:
    from openai import APIConnectionError, APIStatusError, APITimeoutError

    # 保留超时、连接失败和 HTTP 状态码等诊断信息，避免将服务端原始响应写入历史。
    try:
        # SDK 的网络超时对连接、读写分别计时，外层另约束单次请求总耗时。
        async with asyncio.timeout(client.timeout):
            reply = await client.chat.completions.create(**request)
        _report_usage(call, reply, client.api_key)
        if not reply.choices:
            raise QueryError("模型未返回任何选项。")
        message = reply.choices[0].message.model_dump(
            include={
                "role": True,
                "content": True,
                "tool_calls": {
                    "__all__": {
                        "id": True,
                        "type": True,
                        "function": {"name", "arguments"},
                    }
                },
                "reasoning_content": True,
            },
            exclude_none=True,
            warnings=False,
        )
        if not isinstance(message.get("content", ""), str):
            raise QueryError("模型未返回可显示的文字。")
        return message
    except (APITimeoutError, TimeoutError):
        message = "模型请求超时。"
    except APIConnectionError:
        message = "无法连接模型服务，请检查网络和 API 地址。"
    except APIStatusError as error:
        message = f"模型服务返回 HTTP {error.status_code}。"
        if error.status_code in (400, 422):
            if "reasoning_effort" in request or "extra_body" in request:
                message += "服务可能不支持所选思考方式或参数组合，请切到「跟随模型默认」后重试。"
            else:
                message += "请检查服务支持的生成参数和上下文长度。"
    except QueryError:
        raise
    except Exception:  # noqa: BLE001 - 不暴露第三方 SDK 对异常响应的解析细节。
        message = "模型服务未返回有效的回复。"
    # SDK 异常可能包含响应正文甚至回显的密钥，不链接到对外抛出的异常。
    raise QueryError(message)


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

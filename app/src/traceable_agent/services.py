"""连接模型和本地 MCP 服务，核对工具清单并验证返回的 PR 证据。"""

import asyncio
import json
import logging
import os
import sys
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

from .catalog import (
    CI_TOOLS,
    DEPS_TOOLS,
    DOCS_TOOLS,
    NOTIFY_TOOLS,
    RELEASE_TOOLS,
    REPO_TOOLS,
    QueryError,
    Service,
)
from .model_config import ModelConfig, redact_text
from .registry import Registry, open_registry
from .runtime import runtime_path
from .validation import valid_result

SERVER = runtime_path(
    "TRACEABLE_MCP_SERVER",
    "target/debug/traceable-mcp-server" + (".exe" if os.name == "nt" else ""),
)


BUILTINS = (
    Service("repo", "代码仓库", "traceable-mcp-server", SERVER, REPO_TOOLS),
    Service("deps", "依赖与漏洞", "traceable-deps", SERVER, DEPS_TOOLS, ("--deps",)),
    Service(
        "release",
        "版本发布",
        "traceable-release",
        SERVER,
        RELEASE_TOOLS,
        ("--release",),
    ),
    Service(
        "docs", "文档与代码检索", "traceable-docs", SERVER, DOCS_TOOLS, ("--docs",)
    ),
    Service(
        "notify",
        "通知与提醒",
        "traceable-notify",
        Path(sys.executable),
        NOTIFY_TOOLS,
        (
            ("notify",)
            if getattr(sys, "frozen", False)
            else ("-I", "-X", "utf8", "-m", "traceable_agent.notify_server")
        ),
    ),
    Service("ci", "持续集成与交付", "traceable-ci", SERVER, CI_TOOLS, ("--ci",)),
)


@asynccontextmanager
async def tool_session(
    github_token: str | None = None,
    *,
    full=False,
    ci=False,
    deps=False,
    release=False,
    docs=False,
    notify=None,
):
    async with open_registry(
        tuple(
            (
                replace(s, args=(*s.args, "--database", str(notify.resolve())))
                if s.id == "notify"
                else s
            )
            for s in BUILTINS
            if (ci or s.id != "ci")
            and (deps or s.id != "deps")
            and (release or s.id != "release")
            and (docs or s.id != "docs")
            and (notify or s.id != "notify")
        ),
        full=full,
        github_token=github_token,
    ) as registry:
        if not registry.tools:
            reasons = [
                reason for module in registry.modules for reason in module["issues"]
            ]
            raise QueryError("没有可用的工具。" + "；".join(reasons))
        yield registry, [tool.definition() for tool in registry.tools.values()]


async def catalog_modules(full=False):
    async with open_registry(BUILTINS, full=full) as registry:
        return registry.modules


async def tool_catalog() -> list[dict]:
    """兼容原桌面入口，仅返回已核验的仓库工具。"""
    return [
        tool
        for module in await catalog_modules()
        if module["id"] == "repo"
        for tool in module["tools"]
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
async def connect(
    config: ModelConfig,
    github_token: str | None = None,
    *,
    full=False,
    ci=False,
    deps=False,
    release=False,
    docs=False,
    notify=None,
):
    async with (
        model_client(config) as client,
        tool_session(
            github_token,
            full=full,
            ci=ci,
            deps=deps,
            release=release,
            docs=docs,
            notify=notify,
        ) as (
            session,
            tools,
        ),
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
        elif count is not None:
            call["usage_invalid"] = True
    if any(
        call.get(k) is not None
        for k in ("promptTokens", "completionTokens", "totalTokens")
    ):
        call["usage_source"] = "provider"
    for key, detail, field in (
        ("cachedTokens", "prompt_tokens_details", "cached_tokens"),
        ("reasoningTokens", "completion_tokens_details", "reasoning_tokens"),
    ):
        count = getattr(getattr(usage, detail, None), field, None)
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
        choice = reply.choices[0]
        if getattr(choice, "finish_reason", None) == "length":
            call["finishReason"] = "length"
            # 即使截断后的参数恰好是合法 JSON，也不能派发工具。
            if (
                request.get("tools")
                or getattr(choice.message, "tool_calls", None)
                or not getattr(choice.message, "content", None)
            ):
                raise QueryError(
                    "模型输出达到上限，回答已截断。请增大最大输出量或缩小问题范围。"
                )
        message = choice.message.model_dump(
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
        call["http_status"] = error.status_code
        if error.status_code in (400, 422) and "tool_ranking" in str(error):
            call["unsupported_ranking"] = True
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


async def call_tool(
    session: Registry, name: str, arguments: dict, *, before_call=None
) -> dict:
    result = await session.call_tool(name, arguments, before_call=before_call)
    if result.isError:
        message = getattr(result.content[0], "text", "") if result.content else ""
        # MCP 参数解码失败可能回显原始字段或值，不能把它带入历史或诊断。
        if message.startswith("failed to deserialize parameters"):
            raise QueryError("工具参数不符合内置清单，请核对字段、类型和取值范围。")
        raise QueryError(message or "GitHub 仓库查询失败。")
    data = result.structuredContent
    # 兼容仅在文本块中返回 JSON 的 MCP 服务，两种形式都须通过同一套来源校验。
    if data is None and result.content:
        data = json.loads(result.content[0].text)
    if not valid_result(name, arguments, data):
        raise QueryError("工具返回的仓库数据或来源与查询不符。")
    return data

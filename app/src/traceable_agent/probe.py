"""手动连接检测。只上传固定问题和一个临时函数定义，不执行任何工具。"""

import asyncio
import json
import re

from .model_config import ModelConfig
from .replies import NO_REPLY, visible_reply
from .services import model_client
from .validation import valid_call_id

_TOOL = {
    "type": "function",
    "function": {
        "name": "connection_ping",
        "description": "Return the supplied number for this connectivity check.",
        "parameters": {
            "type": "object",
            "properties": {"number": {"type": "integer"}},
            "required": ["number"],
            "additionalProperties": False,
        },
    },
}


def _http_error(status: int, code: str | None, tools: bool, message: str = "") -> str:
    if status in (401, 403):
        return "auth"
    if status in (408, 504):
        return "timeout"
    if status == 429:
        return "rate"
    if status == 402:
        return "balance"
    # 部分兼容服务只在 message 字段中区分模型不存在和路由不存在。
    missing_model = re.search(
        r"\b(?:unknown|no such) model\b|\bmodel(?:\s+\S+)?\s+"
        r"(?:does not exist|not exist|not found)\b|模型不存在|模型不可用",
        message,
        re.IGNORECASE,
    )
    if missing_model or code in (
        "model_not_found",
        "model_not_available",
        "invalid_model",
        "model_not_exist",
    ):
        return "model"
    if status in (404, 405) or 300 <= status < 400:
        return "address"
    if status in (400, 422):
        return "unsupported" if tools else "parameters"
    return "service"


def _check_call(message) -> bool:
    calls = message.tool_calls
    if not calls or len(calls) != 1:
        return False
    call = calls[0]
    if (
        call.type != "function"
        or not valid_call_id(call.id)
        or call.function.name != "connection_ping"
    ):
        return False
    try:
        return json.loads(call.function.arguments) == {"number": 7}
    except (TypeError, ValueError):
        return False


async def check_model(config: ModelConfig) -> dict[str, str]:
    from openai import APIConnectionError, APIStatusError, APITimeoutError

    result = {"service": "pending", "reply": "pending", "tools": "pending"}
    async with model_client(config) as client:
        for step in ("reply", "tools"):
            tools = step == "tools"
            request = config.parameters()
            # 限制检测的最大输出，沿用该配置的思考和采样参数。
            request["max_tokens"] = min(config.max_tokens or 512, 512)
            text = "Reply with only OK."
            if tools:
                text = "Call connection_ping with number 7 exactly once. Do not reply in text."
                request["tools"] = [_TOOL]
            request["messages"] = [{"role": "user", "content": text}]
            try:
                async with asyncio.timeout(config.timeout_seconds):
                    response = await client.chat.completions.create(**request)
                result["service"] = "ok"
                choice = response.choices[0]
                if choice.finish_reason == "length":
                    result[step] = "length"
                    break
                message = choice.message
                if tools:
                    valid = _check_call(message)
                else:
                    content = visible_reply(message.content or "").strip()
                    valid = bool(content and content != NO_REPLY)
                if valid:
                    result[step] = "ok"
                else:
                    result[step] = "unsupported" if tools else "invalid"
            except (APITimeoutError, TimeoutError):
                result[step] = "timeout"
            except APIConnectionError:
                result[step] = "network"
            except APIStatusError as error:
                body = error.body if isinstance(error.body, dict) else {}
                reason = _http_error(
                    error.status_code, error.code, tools, str(body.get("message", ""))
                )
                result["service"] = "ok"
                result[step] = reason
                if not tools and reason == "address":
                    result["service"], result[step] = reason, "pending"
            except Exception:  # noqa: BLE001 - SDK 错误、响应和工具参数一律不透传。
                result[step] = "invalid"
            if result["service"] == "pending":
                result["service"], result[step] = result[step], "pending"
            if result[step] != "ok":
                break
    return result

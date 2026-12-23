"""一份任务只使用一个完整、不可变的模型配置。密钥仅用于鉴权和脱敏。"""

import json
import os
import re
from dataclasses import dataclass, field
from ipaddress import ip_address
from typing import Self
from urllib.parse import urlsplit


class ModelConfigError(ValueError):
    """可以向调用方展示的校验提示，不包含输入原文。"""


def redact_text(text: str, key: str) -> str:
    """隐藏鉴权值，避免本机服务的一字母占位符改写普通文本、文件名和工具状态。"""
    if not key or key not in text:
        return text
    if len(key) >= 8 or text.strip() == key:
        return text.replace(key, "[REDACTED]")
    prefix = (
        r"""(?i:Bearer\s+|(?:api[-_ ]?key|密钥|authorization)["']?\s*[:=：]\s*["']?)"""
    )
    return re.sub(
        rf"({prefix}){re.escape(key)}(?![A-Za-z0-9_-])",
        r"\1[REDACTED]",
        text,
    )


def _valid_address(url: str) -> bool:
    if any(c in "?#\\" or c.isspace() or not c.isprintable() for c in url):
        return False
    try:
        parts = urlsplit(url)
        host = parts.hostname
        if not host or parts.port == 0 or any(c in parts.netloc for c in "@%<>^|"):
            return False
        if parts.scheme == "https":
            return True
        return parts.scheme == "http" and (
            host == "localhost" or ip_address(host).is_loopback
        )
    except ValueError:
        return False


@dataclass(frozen=True, slots=True)
class Capabilities:
    levels: tuple[str, ...]
    can_disable: bool
    tools: str
    sampling: bool

    @classmethod
    def parse(cls, model: str, values: dict) -> Self:
        available = (
            ("low", "high", "max")
            if "deepseek" in model.lower()
            else ("low", "medium", "high", "xhigh", "ultra")
        )
        if not isinstance(values, dict):
            raise ModelConfigError("请检查模型能力配置。")
        levels = values.get("levels", list(available))
        can_disable = values.get("canDisable", True)
        tools = values.get("tools", "supported")
        sampling = values.get("sampling", True)
        if (
            not isinstance(levels, list)
            or any(level not in available for level in levels)
            or len(set(levels)) != len(levels)
            or not isinstance(can_disable, bool)
            or tools not in ("supported", "defaultOnly", "unsupported")
            or not isinstance(sampling, bool)
        ):
            raise ModelConfigError("请检查模型能力和支持的思考档位。")
        return cls(tuple(levels), can_disable, tools, sampling)


@dataclass(frozen=True, slots=True)
class ModelConfig:
    api_key: str = field(repr=False)
    base_url: str
    model: str
    api_type: str
    thinking: str
    capabilities: Capabilities
    timeout_seconds: int = 45
    max_tokens: int | None = None
    temperature: float | None = None
    top_p: float | None = None
    context_length: int | None = None

    def __post_init__(self):
        caps = self.capabilities
        if self.thinking == "off":
            if not caps.can_disable:
                raise ModelConfigError("该模型不支持关闭思考，请切换至跟随模型默认。")
        elif self.thinking != "default" and self.thinking not in caps.levels:
            raise ModelConfigError("该模型不支持此思考强度，请切换至跟随模型默认。")
        for value, low, high, name in (
            (self.timeout_seconds, 1, 300, "请求超时"),
            (self.max_tokens, 1, 131072, "最大输出量"),
            (self.context_length, 1024, 2000000, "上下文长度"),
        ):
            if value is not None and (
                type(value) is not int or not low <= value <= high
            ):
                raise ModelConfigError(f"{name}须为 {low} 到 {high} 的整数。")
        if (
            self.context_length
            and self.max_tokens
            and self.max_tokens >= self.context_length
        ):
            raise ModelConfigError("最大输出量必须小于上下文长度。")
        for value, high, name in (
            (self.temperature, 2, "温度"),
            (self.top_p, 1, "Top P"),
        ):
            if value is not None:
                if not caps.sampling:
                    raise ModelConfigError("该模型不支持采样参数，请清空温度和 Top P。")
                if type(value) not in (int, float) or not 0 <= value <= high:
                    raise ModelConfigError(f"{name} 必须在 0 到 {high} 之间。")
        if "deepseek" in self.model.lower():
            enabled = self.thinking != "off"
            flash = "flash" in self.model.lower()
            if enabled and self.temperature is not None:
                raise ModelConfigError("DeepSeek 开启思考时不支持设置温度。")
            if self.top_p is not None:
                if flash != enabled:
                    raise ModelConfigError(
                        "该模型当前思考模式不支持 Top P，请清空此项。"
                    )
                if flash and self.top_p < 0.95:
                    raise ModelConfigError(
                        "DeepSeek Flash 的 Top P 必须在 0.95 到 1 之间。"
                    )

    def validate_tools(self) -> None:
        if self.capabilities.tools == "unsupported":
            raise ModelConfigError("当前模型不支持工具调用，请切换模型再查询 PR。")
        if self.capabilities.tools == "defaultOnly" and self.thinking != "default":
            raise ModelConfigError("该模型仅在跟随模型默认时支持工具调用。")

    def fit_messages(
        self, messages: list[dict], tools: list[dict] | None = None
    ) -> list[dict]:
        """按 UTF-8 字节保守估算输入预算。只移除完整的历史问答，不拆开调用与结果。"""
        if self.context_length is None:
            return messages

        def cost(value) -> int:
            return len(
                json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
            )

        budget = self.context_length - (self.max_tokens or 0)
        # 包含消息结构、工具定义以及每个消息边界的余量。用量统计只采纳服务报告。
        sizes = [cost(msg) + 8 for msg in messages]
        size = sum(sizes) + (cost(tools) if tools else 0) + 8
        first = 1 if messages and messages[0]["role"] == "system" else 0
        start = first
        while size > budget and start + 2 < len(messages):
            question, answer = messages[start : start + 2]
            if (
                question["role"] != "user"
                or answer["role"] != "assistant"
                or answer.get("tool_calls")
                or messages[start + 2]["role"] != "user"
            ):
                break
            size -= sizes[start] + sizes[start + 1]
            start += 2
        if size > budget:
            raise ModelConfigError(
                "当前问题或工具证据超过上下文预算，请缩短问题、增大上下文长度或减小最大输出量。"
            )
        return messages[:first] + messages[start:]

    def metadata(self) -> dict:
        """执行记录只投影公开参数，不从配置对象整体序列化。"""
        values = {
            "model": self.model,
            "thinking": self.thinking,
            "timeoutSeconds": self.timeout_seconds,
            "maxTokens": self.max_tokens,
            "temperature": self.temperature,
            "topP": self.top_p,
            "contextLength": self.context_length,
        }
        return {k: v for k, v in values.items() if v is not None}

    def parameters(self) -> dict:
        """只有这些参数可以传给补全接口并写入执行记录。"""
        options = {"model": self.model}
        if self.thinking == "off":
            if "deepseek" in self.model.lower():
                options["extra_body"] = {"thinking": {"type": "disabled"}}
            else:
                options["reasoning_effort"] = "none"
        elif self.thinking != "default":
            options["reasoning_effort"] = self.thinking
        if self.max_tokens is not None:
            options["max_tokens"] = self.max_tokens
        if self.temperature is not None:
            options["temperature"] = self.temperature
        if self.top_p is not None:
            options["top_p"] = self.top_p
        return options


def resolve_model_config(request: dict | None = None) -> ModelConfig:
    # 即使显式配置是 null 或缺字段也不能回退，防止服务地址和凭据来自不同来源。
    if request is not None and "model_config" in request:
        values = request["model_config"]
        if not isinstance(values, dict):
            raise ModelConfigError("模型配置无效，请重新选择配置。")
    else:
        values = {
            "api_key": os.getenv("LLM_API_KEY"),
            "base_url": os.getenv("LLM_BASE_URL"),
            "model": os.getenv("LLM_MODEL"),
            "api_type": "chat_completions",
            "thinking": "default",
        }
        if not all(values.values()):
            raise ModelConfigError("请设置 LLM_API_KEY、LLM_BASE_URL 和 LLM_MODEL。")

    def required(name: str, limit: int) -> str:
        value = values.get(name)
        if not isinstance(value, str) or not 0 < len(value.strip()) <= limit:
            raise ModelConfigError("请填写完整有效的模型配置。")
        return value.strip()

    key = required("api_key", 2560)
    url = required("base_url", 2048)
    model = required("model", 256)
    if not _valid_address(url):
        raise ModelConfigError("模型服务地址无效，请使用 HTTPS 或本机回环地址。")
    if not all("!" <= c <= "~" for c in key) or not model.isprintable():
        raise ModelConfigError("请检查模型标识符和 API Key。")
    if model == key or (len(key) >= 8 and (key in url or key in model)):
        raise ModelConfigError("请勿将密钥填写在服务地址或模型 ID 中。")
    api_type = values.get("api_type")
    thinking = values.get("thinking")
    if api_type != "chat_completions" or not isinstance(thinking, str):
        raise ModelConfigError("不支持该模型接口或思考选项。")
    generation = values.get("generation", {})
    if not isinstance(generation, dict):
        raise ModelConfigError("请检查模型生成参数。")
    timeout = generation.get("timeoutSeconds")
    return ModelConfig(
        key,
        url.rstrip("/"),
        model,
        api_type,
        thinking,
        Capabilities.parse(model, values.get("capabilities", {})),
        timeout_seconds=45 if timeout is None else timeout,
        max_tokens=generation.get("maxTokens"),
        temperature=generation.get("temperature"),
        top_p=generation.get("topP"),
        context_length=generation.get("contextLength"),
    )

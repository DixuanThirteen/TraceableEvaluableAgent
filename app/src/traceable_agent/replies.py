"""在入库和回放时移除模型分类信息与内部思考。"""

import re

from .catalog import CI_TOOLS, DEPS_TOOLS, DOCS_TOOLS, RELEASE_TOOLS, REPO_TOOLS

_READ_TOOLS = {
    tool.name
    for tool in REPO_TOOLS + CI_TOOLS + DEPS_TOOLS + RELEASE_TOOLS + DOCS_TOOLS
    if tool.read_only
}

# 部分服务会把分类块嵌入正文。缺少闭合标签时，从开始标签一直匹配到结尾。
_BLOCK = re.compile(
    r"<ds_safety\b[^>]*>.*?(?:</ds_safety\s*>|\Z)", re.IGNORECASE | re.DOTALL
)
_TAIL = re.compile(r"\s*(?:safe|unsafe)\s*[.!]?\s*", re.IGNORECASE)
_SENTENCE = re.compile(r"(?<=[。！？!?])|(?<=\.)\s+")
_THOUGHT = re.compile(
    r"<(/?)(?:think|thought|analysis|(?:thinking|reasoning)(?:_content|_details|_text)?)\b[^>]*>",
    re.IGNORECASE,
)
NO_REPLY = "模型未返回完整的回复，请重新发送。"
_INTERNAL_FIELDS = {
    "reasoning_content",
    "reasoning_details",
    "reasoning_text",
    "reasoning",
    "thinking",
    "thinking_content",
    "thinking_details",
    "thinking_text",
    "analysis",
}


def _without_thoughts(text: str) -> str:
    # 兼容嵌套思考块、截断的开头和缺少结束标签的响应。只留下块外文字。
    parts = []
    start = depth = 0
    for tag in _THOUGHT.finditer(text):
        if not tag[1]:
            if not depth:
                parts.append(text[start : tag.start()])
            depth += 1
        else:
            depth = max(0, depth - 1)
        start = tag.end()
    if not start:
        return text
    if not depth:
        parts.append(text[start:])
    return "".join(parts).strip() or NO_REPLY


def visible_reply(text: str) -> str:
    text = _without_thoughts(text)
    blocks = list(_BLOCK.finditer(text))
    if not blocks:
        return text
    tail = text[blocks[-1].end() :]
    interrupted = not tail.strip() or _TAIL.fullmatch(tail)
    if interrupted:
        text = text[: blocks[-1].start()]
    clean = _BLOCK.sub("", text).strip()
    if interrupted and clean and clean[-1] not in "。！？.!?":
        # 末尾的分类块可能截断一句话。能找到完整句子时，去掉最后的残句。
        parts = list(_SENTENCE.finditer(clean))
        if parts:
            clean = clean[: parts[-1].end()].rstrip()
    return clean or NO_REPLY


def public_message(message: dict) -> dict:
    """内部推理字段只在当前工具回合的内存中使用，不能进入执行记录。"""
    visible = {
        key: value for key, value in message.items() if key not in _INTERNAL_FIELDS
    }
    # 写入正文仅供当次审批和执行，模型回合中的嵌套参数不能成为另一份存档。
    if isinstance(visible.get("tool_calls"), list):
        calls = []
        for call in visible["tool_calls"]:
            fn = call.get("function") if isinstance(call, dict) else None
            if isinstance(fn, dict) and (
                not isinstance(fn.get("name"), str) or fn["name"] not in _READ_TOOLS
            ):
                # 同一轮的自然语言可能逐字回显待审批正文。
                visible.pop("content", None)
                call = {
                    "id": call.get("id"),
                    "type": "function",
                    "function": {"name": fn.get("name"), "arguments": "[REDACTED]"},
                }
            calls.append(call)
        visible["tool_calls"] = calls
    content = visible.get("content")
    if content and visible.get("role", "assistant") == "assistant":
        if not isinstance(content, str):
            visible["content"] = NO_REPLY
        else:
            visible["content"] = visible_reply(content)
    return visible


def public_event(kind: str, payload: dict) -> dict:
    if kind == "model_reply":
        return public_message(payload)
    if kind == "model_request" and isinstance(payload.get("messages"), list):
        return {
            **payload,
            "messages": [public_message(message) for message in payload["messages"]],
        }
    return payload

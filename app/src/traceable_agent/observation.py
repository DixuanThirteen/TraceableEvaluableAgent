"""模型选择、请求计量与 MCP 传输统计。只采集允许的公开字段。"""

import json
import re
from contextvars import ContextVar
from copy import deepcopy
from time import monotonic_ns, time_ns
from uuid import uuid4

from . import catalog
from .model_config import redact_text

SERVICES = {
    tool.name: module
    for module, tools in (
        ("repo", catalog.REPO_TOOLS),
        ("ci", catalog.CI_TOOLS),
        ("release", catalog.RELEASE_TOOLS),
        ("docs", catalog.DOCS_TOOLS),
        ("deps", catalog.DEPS_TOOLS),
        ("notify", catalog.NOTIFY_TOOLS),
    )
    for tool in tools
}
# 同一 MCP 会话中的并行调用不能共享最后一次响应的计数。
http_requests = ContextVar("http_requests", default=None)


def capture_http(response):
    meta = getattr(response, "meta", None)
    rows = meta.get("traceable/http") if isinstance(meta, dict) else None
    if isinstance(rows, list) and all(
        isinstance(r, dict)
        and r.get("seq") == i
        and type(r.get("ms")) is int
        and r["ms"] >= 0
        and (
            r.get("status") is None
            or type(r.get("status")) is int
            and 100 <= r["status"] <= 599
        )
        for i, r in enumerate(rows, 1)
    ):
        http_requests.set(
            [
                {"seq": i, "ms": r["ms"], "status": r.get("status")}
                for i, r in enumerate(rows, 1)
            ]
        )


def ranking_schema(tools):
    ranked = deepcopy(tools)
    names = [item["function"]["name"] for item in tools]
    for item in ranked:
        params = item["function"].get("parameters")
        if not params or "properties" not in params:
            continue
        params["properties"]["tool_ranking"] = {
            "type": "array",
            "items": {"type": "string", "enum": names},
            "minItems": 1,
            "maxItems": min(3, len(names)),
            "description": "首次选择的有序偏好。第一项为本次拟执行的首个工具，随后按适合程度列出至多两个不同的备选名称。备选仅用于评估，不能为此额外调用工具。",
        }
        params["required"] = [*params.get("required", []), "tool_ranking"]
    return ranked


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate field")
    return obj


def decisions(calls, available):
    """在权限、参数校验前提取模型声明。未知名称不写入日志。"""
    outcome = {
        "ranking": None,
        "ranking_status": "not_selected" if not calls else "missing",
    }
    proposed = []
    for index, call in enumerate(calls if isinstance(calls, list) else []):
        fn = call.get("function") if isinstance(call, dict) else None
        if not isinstance(fn, dict):
            continue
        name = fn.get("name")
        raw = fn.get("arguments")
        try:
            params = json.loads(raw, object_pairs_hook=_unique)
        except (ValueError, TypeError, RecursionError):
            continue
        if not isinstance(params, dict):
            continue
        if "tool_ranking" in params:
            rank = params.pop("tool_ranking")
            fn["arguments"] = json.dumps(params, ensure_ascii=False)
            if not index:
                valid = isinstance(rank, list) and 1 <= len(rank) <= 3
                values = (
                    [
                        n if isinstance(n, str) and n in SERVICES else None
                        for n in rank[:3]
                    ]
                    if isinstance(rank, list)
                    else []
                )
                if not valid or any(n not in available for n in values):
                    status = "invalid"
                elif len(set(values)) != len(values):
                    status = "duplicate"
                elif values[0] != name:
                    status = "mismatch"
                else:
                    status = "reported"
                outcome.update(
                    ranking=values,
                    ranking_status=status,
                    ranking_size=len(rank) if isinstance(rank, list) else None,
                )
        # 非法提议也可带有任意正文，只保存可信的对象字段。
        proposed.append(
            {
                k: v
                for k, v in params.items()
                if k in ("pr_number", "run_id", "job_id", "page", "attempt")
                and type(v) is int
            }
        )
    return {**outcome, "proposed_parameters": proposed}


def begin(call, purpose, request_id=None):
    call.update(
        request_id=request_id or uuid4().hex,
        purpose=purpose,
        started_ms=time_ns() // 1000000,
        usage_source="unknown",
        status="started",
    )
    return monotonic_ns()


def end(call, start, status):
    call.update(
        duration_ms=(monotonic_ns() - start) // 1000000,
        status=status,
        ended_ms=time_ns() // 1000000,
    )


def clean(value, secret=""):
    if isinstance(value, str):
        value = redact_text(value, secret)
        return re.sub(
            r"(?i)(?:bearer\s+|(?:authorization|api[_-]?key|webhook|ticket)\s*[:=]\s*(?:bearer\s+)?)[^\s,;]+|https://open\.feishu\.cn/open-apis/bot/v2/hook/[\w-]+",
            "[REDACTED]",
            value,
        )
    if isinstance(value, dict):
        return {
            k: clean(v, secret)
            for k, v in value.items()
            if k.lower()
            not in (
                "authorization",
                "api_key",
                "webhook",
                "ticket",
                "reasoning_content",
            )
        }
    if isinstance(value, list):
        return [clean(v, secret) for v in value]
    return value

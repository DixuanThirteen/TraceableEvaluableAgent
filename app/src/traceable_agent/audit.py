"""脱敏、只读的任务复算。不启动模型、MCP、检查点领取或提醒。"""

import hashlib
import json
from collections import defaultdict
from contextlib import closing
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import observation, storage


def union_ms(intervals):
    length = 0
    end = 0
    for left, right in sorted(intervals):
        if not 0 <= left <= right:
            raise ValueError("时间区间无效。")
        length += max(0, right - max(end, left))
        end = max(end, right)
    return length


def unique(rows, key):
    seen = {}
    for row in rows:
        identity = row[key]
        if (
            not isinstance(identity, str)
            or not identity
            or seen.setdefault(identity, row) != row
        ):
            raise ValueError("重复编号的记录冲突。")
    return list(seen.values())


def ordered(trace):
    events = sorted(unique(trace["events"], "id"), key=lambda e: e["seq"])
    seen = set()
    terminal = False
    for i, e in enumerate(events, 1):
        if (
            e["version"] != 2
            or e["seq"] != i
            or e["task_id"] != trace["task_id"]
            or e["id"] != f"{trace['task_id']}/{i}"
            or e["prev"] != (events[i - 2]["id"] if i > 1 else None)
            or (e.get("parent") not in seen if i > 1 else e.get("parent") is not None)
            or terminal
            and e.get("node") != "reconcile"
        ):
            raise ValueError(
                f"执行事件断链、错绑或终态冲突。请检查第 {i} 项及其父节点。"
            )
        seen.add(e["id"])
        if e["kind"] == "terminal":
            if terminal:
                raise ValueError("重复终态。")
            terminal = True
    return events


def number(value):
    return type(value) is int and 0 <= value < 2**53


def amount(value):
    if not isinstance(value, (int, str, Decimal)):
        raise TypeError("无效的计费金额。")
    try:
        d = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("费率无效。") from exc
    if not d.is_finite() or d < 0 or abs(d.adjusted()) > 30:
        raise ValueError("费率超出范围。")
    return d


def usage(calls, rates=None):
    calls = unique(calls, "request_id")
    covered = defaultdict(int)
    subtotal = defaultdict(int)
    money = {"billed": defaultdict(Decimal), "estimate": defaultdict(Decimal)}
    details = []
    for c in calls:
        row = {
            "request_id": c["request_id"],
            "model": c["model"],
            "source": c.get("usage_source", "unknown"),
        }
        values = [
            c.get(k)
            for k in (
                "promptTokens",
                "completionTokens",
                "totalTokens",
                "cachedTokens",
                "reasoningTokens",
            )
        ]
        inp, out, total, cache, reasoning = values
        split = number(inp) and number(out)
        invalid = (
            any(v is not None and not number(v) for v in values)
            or split
            and total is not None
            and inp + out != total
            or number(inp)
            and number(cache)
            and cache > inp
            or number(out)
            and number(reasoning)
            and reasoning > out
        )
        invalid = invalid or bool(c.get("usage_invalid"))
        if invalid:
            row["source"] = "conflict"
        else:
            if total is None and split:
                total = inp + out
                row["source"] = "derived"
            for key, value in (("input", inp), ("output", out), ("total", total)):
                if number(value):
                    covered[key] += 1
                    subtotal[key] += value
            row.update(
                input=inp, output=out, total=total, cached=cache, reasoning=reasoning
            )
            if number(total) and c.get("purpose") == "ranking":
                subtotal["ranking"] += total
        price = (rates or {}).get(c["model"])
        if (
            not invalid
            and split
            and price
            and c.get("started_ms", 0) >= price["effective_ms"]
        ):
            regular = amount(price["input"])
            discounted = amount(price.get("cached", regular))
            if number(cache) or regular == discounted:
                fee = (
                    (inp - (cache or 0)) * regular
                    + (cache or 0) * discounted
                    + out * amount(price["output"])
                ) / 1000000
                currency = price["currency"]
                row.update(
                    estimate=str(fee),
                    currency=currency,
                    rate_source=price["source"],
                    rate_version=price["version"],
                    effective_ms=price["effective_ms"],
                    unit="per_million",
                )
                money["estimate"][currency] += fee
        if "bill" in c:
            bill = c["bill"]
            money["billed"][bill["currency"]] += amount(bill["amount"])
            row["bill"] = bill
        covered["cost"] += int("bill" in row or "estimate" in row)
        details.append(row)
    count = len(calls)
    return {
        "requests": count,
        "known": dict(subtotal),
        "coverage": {
            k: [covered[k], count] if count else None
            for k in ("input", "output", "total", "cost")
        },
        "money": {
            k: {cur: str(cost) for cur, cost in costs.items()}
            for k, costs in money.items()
        },
        "complete_tokens": (
            subtotal["total"] if count and covered["total"] == count else None
        ),
        "vector": "disabled",
        "details": details,
    }


def report(task, rates=None):
    trace = task.get("trace") or {}
    if trace.get("format") is None:
        return {"available": False, "reason": "旧版未完整采集"}
    if (
        trace.get("format") != 2
        or task["id"] != trace["task_id"]
        or task.get("invalidEvidence")
    ):
        raise ValueError("任务、版本或证据不匹配。")
    events = ordered(trace)
    stored = task["events"]
    if len(stored) != trace.get("event_count", 0):
        raise ValueError("历史事件数不符。")
    if [e["event_index"] for e in events if "event_index" in e] != list(
        range(len(stored))
    ):
        raise ValueError("历史事件索引不连续。")
    for e in events:
        if "event_index" in e:
            i = e["event_index"]
            if (
                type(i) is not int
                or not 0 <= i < len(stored)
                or stored[i]["kind"] != e["kind"]
            ):
                raise ValueError("事件与来源不匹配。")
            payload = stored[i]["payload"]
            if e["kind"] == "tool_result" and (
                payload.get("source_url") != e.get("source")
                or payload.get("repository", task["repository"]).lower()
                != task["repository"].lower()
            ):
                raise ValueError("工具证据与来源不匹配。")
            if e["kind"] == "tool_request" and (
                payload.get("name") != e["tool"]
                or payload["arguments"]["repository"].lower()
                != task["repository"].lower()
            ):
                raise ValueError("工具请求与任务不匹配。")
    terminals = [e for e in events if e["kind"] == "terminal"]
    if (terminals and terminals[0]["status"] != task["status"]) or (
        not terminals and task["status"] not in ("paused", "running", "interrupted")
    ):
        raise ValueError("任务终态不一致。")
    calls = task["execution"]["calls"]
    requests = [e["request_id"] for e in events if e["kind"] == "model_request"]
    if requests != [c["request_id"] for c in unique(calls, "request_id")]:
        raise ValueError("模型请求关联不完整。")
    attempts = {}
    completed = set()
    spans = []
    http = 0
    http_known = 0
    backoff = 0
    for e in events:
        if e["kind"] in ("tool_request", "write_dispatched"):
            if e["attempt_id"] in attempts:
                raise ValueError("派发编号重复。")
            attempts[e["attempt_id"]] = e
        if e["kind"] == "read_retry":
            backoff += e.get("delay_ms", 0)
        if e["kind"] in (
            "tool_result",
            "read_retry",
            "read_failure",
            "evidence",
        ) and e.get("attempt_id"):
            start = attempts[e["attempt_id"]]
            if (
                start["id"] != e["parent"]
                or start["tool"] != e["tool"]
                or e["attempt_id"] in completed
            ):
                raise ValueError("工具结果归属错误。")
            completed.add(e["attempt_id"])
            if e.get("http") is not None:
                http += len(e["http"])
                http_known += 1
            if e["elapsed_ms"] is not None and e.get("node") != "reconcile":
                spans.append((start["elapsed_ms"], e["elapsed_ms"]))
    last = events[-1]
    remaining = last["remaining"]
    limit = trace.get("limit")
    if limit is not None and not 0 <= remaining <= limit:
        raise ValueError("预算无效。")
    ranking = next((e for e in events if e["kind"] == "proposal"), {})
    waited = sum(e.get("interval_ms", 0) for e in events)
    active = last["elapsed_ms"]
    if trace.get("budget_mode") == "quick" and active is not None:
        active = max(0, active - waited)
    return {
        "available": True,
        "ranking": ranking.get("ranking"),
        "ranking_status": ranking.get("ranking_status", "unknown"),
        "ranking_coverage": (
            [int(ranking.get("ranking_status") == "reported"), 1] if requests else None
        ),
        "connections": sum(e["kind"] == "mcp_ready" for e in events),
        "queue_ms": trace.get("queue_ms"),
        "attempts": limit - remaining if limit is not None else None,
        "dispatches": len(attempts),
        "remaining": remaining,
        "http": http,
        "http_coverage": [http_known, len(attempts)],
        "tool_ms": union_ms(spans) if len(spans) == len(attempts) else None,
        "known_tool_ms": union_ms(spans),
        "wall_ms": trace.get("wall_ms"),
        "active_ms": active,
        "wait_ms": (
            None
            if any(e["kind"] == "resumed" and "interval_ms" not in e for e in events)
            else waited
        ),
        "backoff_ms": (
            sum(e.get("backoff_ms", 0) for e in events)
            if sum("retry_of" in e and e["kind"] == "tool_request" for e in events)
            == sum(e["kind"] == "read_retry" for e in events)
            else None
        ),
        "planned_backoff_ms": backoff,
        "model_ms": (
            sum(c["duration_ms"] for c in unique(calls, "request_id"))
            if all("duration_ms" in c for c in calls)
            else None
        ),
        "usage": usage(calls, rates),
        "status": task["status"],
        "needs_receipt": task.get("needs_receipt", False),
        "tree": [
            {"id": e["id"], "parent": e["parent"], "kind": e["kind"]} for e in events
        ],
    }


def package(task):
    # 只保留复算所需字段，不复制对话原文、提示词、审批票据或写入草稿。
    report(task)
    record = {
        k: task[k]
        for k in (
            "id",
            "repository",
            "status",
            "started_at",
            "parent_id",
            "needs_receipt",
            "trace",
            "execution",
        )
        if k in task
    }
    record["events"] = []
    for event in task["events"]:
        kind = event["kind"]
        payload = event["payload"]
        if kind not in (
            "tool_result",
            "tool_request",
            "evidence",
            "write_dispatched",
            "validated",
            "reconciled",
            "resumed",
            "read_retry",
            "run_selected",
        ):
            payload = {}
        record["events"].append({**event, "payload": payload})
    record = observation.clean(record)
    return {"format": 1, "record": record, "sha256": digest(record)}


def digest(data):
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, allow_nan=False).encode()
    ).hexdigest()


def replay(path, rates=None):
    data = json.loads(Path(path).read_text("utf8"))
    if data["format"] != 1 or digest(data["record"]) != data["sha256"]:
        raise ValueError("复算文件损坏或版本不兼容。")
    return report(data["record"], rates)


def read(path, key):
    from .history import History

    # 使用只读连接，避免进入 History 时触发迁移、过期或执行者接管。
    with closing(storage.readonly(path)) as db:
        h = History(path)
        h._db = db
        result = h.get(key)
        if not result:
            raise ValueError("未找到任务。")
        return result

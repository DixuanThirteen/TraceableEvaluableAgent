"""图只传递控制信息。会话、原始回复和一次性审批只存在于当前 Run 的闭包中。"""

from time import time_ns
from typing import TypedDict

from . import observation
from .catalog import (
    CI_TOOLS,
    DEPS_TOOLS,
    DOCS_TOOLS,
    NOTIFY_TOOLS,
    RELEASE_TOOLS,
    REPO_TOOLS,
)

CATALOG = {
    t.name: t
    for t in REPO_TOOLS
    + CI_TOOLS
    + DEPS_TOOLS
    + RELEASE_TOOLS
    + DOCS_TOOLS
    + NOTIFY_TOOLS
}


class Cursor(TypedDict):
    route: str
    round: int


async def dispatch(run, *, candidates, select, validate, execute, clarify, conclude):
    from langgraph.graph import END, START, StateGraph
    from langsmith import tracing_context

    graph = StateGraph(Cursor)
    result = None

    def node(name, action, successor):
        async def step(state: Cursor):
            nonlocal result
            run.node = name
            run.round = state["round"] + int(name == "candidates")
            outcome = await action()
            if name == "select":
                route = "validate" if outcome else "conclude"
            elif outcome is not None:
                route = END
                result = outcome
            else:
                route = successor
            return Cursor(route=route, round=run.round)

        graph.add_node(name, step)
        graph.add_conditional_edges(name, lambda state: state["route"])

    node("candidates", candidates, "select")
    node("select", select, None)
    node("validate", validate, "execute")
    node("execute", execute, "clarify")
    node("clarify", clarify, "candidates")
    node("conclude", conclude, END)
    graph.add_edge(START, "candidates")
    with tracing_context(enabled=False):
        await graph.compile().ainvoke(
            Cursor(route="candidates", round=run.round), config={"recursion_limit": 64}
        )
    return result


def proposal_names(calls):
    names = []
    for call in calls if isinstance(calls, list) else [None]:
        fn = call.get("function") if isinstance(call, dict) else None
        name = fn.get("name") if isinstance(fn, dict) else None
        names.append(name if isinstance(name, str) and name in CATALOG else None)
    return names


def exclusions(names, registry, full):
    return {
        name: (
            "readonly"
            if not full and not spec.read_only
            else "not_connected" if name not in registry else "scope_or_prerequisite"
        )
        for name, spec in CATALOG.items()
        if name not in names
    }


def event(trace, kind, elapsed, **fields):
    events = trace["events"]
    seq = len(events) + 1
    task = trace["task_id"]
    if trace.get("format") == 2:
        # prev 表示落库顺序，parent 表示调用关系。并行响应按调用者绑定。
        parent = events[0]["id"] if events else None
        tool = fields.get("tool")
        related = {
            "proposal": ("model_request",),
            "validation": ("proposal",),
            "model_reply": ("proposal", "model_request"),
            "tool_request": ("read_retry", "validation"),
            "write_dispatched": ("confirmed", "validation"),
            "awaiting_confirmation": ("validation",),
            "needs_number": ("validation",),
            "confirmed": ("awaiting_confirmation",),
            "declined": ("awaiting_confirmation", "needs_number", "needs_run"),
            "resumed": (
                "needs_run",
                "needs_number",
                "awaiting_confirmation",
                "resume_failed",
                "tool_result",
            ),
            "run_selected": ("needs_run",),
            "tool_result": ("tool_request",),
            "read_retry": ("tool_request",),
            "read_failure": ("tool_request",),
            "evidence": ("write_dispatched",),
            "reconciled": ("write_dispatched",),
            "model_request": ("resumed", "mcp_ready"),
        }.get(kind, ())
        for e in reversed(events):
            if e["kind"] not in related:
                continue
            if tool and kind not in ("validation", "resumed") and e.get("tool") != tool:
                continue
            if (
                fields.get("operation_id")
                and e.get("operation_id")
                and fields["operation_id"] != e["operation_id"]
            ):
                continue
            parent = e["id"]
            if kind == "tool_request" and e["kind"] == "read_retry":
                fields.update(
                    retry_of=e["attempt_id"],
                    backoff_ms=max(0, elapsed - e["elapsed_ms"]),
                )
            if kind in (
                "tool_request",
                "read_retry",
                "write_dispatched",
                "confirmed",
                "awaiting_confirmation",
            ) and e.get("request_id"):
                fields.setdefault("request_id", e["request_id"])
            if e.get("call_id") and kind != "validation":
                fields.setdefault("call_id", e["call_id"])
            if kind in (
                "tool_result",
                "read_retry",
                "read_failure",
                "evidence",
            ) and e.get("attempt_id"):
                fields.update(attempt_id=e["attempt_id"], attempt=e["attempt"])
                if elapsed is not None and e["elapsed_ms"] is not None:
                    fields["duration_ms"] = max(0, elapsed - e["elapsed_ms"])
            break
        if tool in CATALOG:
            fields["service"] = observation.SERVICES[tool]
        if kind == "validation":
            fields["call_id"] = f"{task}:c{seq}"
        if kind in ("tool_request", "write_dispatched"):
            fields.setdefault("call_id", f"{task}:c{seq}")
            fields["attempt_id"] = f"{task}:a{seq}"
        fields.update(
            parent=parent, segment=trace.get("segment", 1), at_ms=time_ns() // 1000000
        )
    events.append(
        dict(
            version=trace.get("format", 1),
            task_id=task,
            id=f"{task}/{seq}",
            seq=seq,
            prev=events[-1]["id"] if events else None,
            elapsed_ms=elapsed,
            kind=kind,
            **fields,
        )
    )


def validation(run, calls, status, elapsed):
    trace = run.execution["trace"]
    for index, name in enumerate(proposal_names(calls)[: run.remaining], 1):
        event(
            trace,
            "validation",
            elapsed,
            node=run.node,
            round=run.round,
            remaining=run.remaining - index if run.reserved else run.remaining,
            attempt=trace["limit"] - run.remaining + index,
            request_id=run.execution["calls"][-1]["request_id"],
            tool=name,
            status=status,
        )


def record(run, kind, data, elapsed):
    trace = run.execution["trace"]
    extra = {}
    if kind != "proposal":
        # 关联 tasks.events 的原始顺序，提议和校验只占用 trace 的序号。
        trace["event_count"] = trace.get("event_count", 0) + 1
        extra["event_index"] = trace["event_count"] - 1
    if kind == "validated":
        trace.update(
            scope=data,
            limit=run.remaining,
            timeout_seconds=run.limit,
            budget_mode="extended" if run.remaining > 2 else "quick",
        )
    if kind == "mcp_ready":
        extra.update(
            manifest=run.manifest, versions=run.tool_versions, eligible=data["tools"]
        )
    if kind == "resumed":
        extra.update(
            version_id=data["version"],
            wait_ms=data["waited_ms"],
            interval_ms=data["interval_ms"],
            interaction=data["interaction"],
            reason=data["reason"],
        )
    if kind == "read_retry":
        extra.update(
            delay_ms=round(data["delay"] * 1000), retry=data["retry"], error="transient"
        )
    if kind in ("tool_result", "read_retry", "evidence"):
        extra["http"] = observation.http_requests.get()
        if (
            kind == "evidence"
            and data.get("name") in observation.catalog.NOTIFY_NAMES
            and (data.get("target") == "desktop" or data.get("name") != "send_message")
        ):
            extra["http"] = []
    if kind in ("error", "resume_failed"):
        extra["error"] = "resume" if kind == "resume_failed" else "execution"
    if kind == "model_request":
        extra.update(
            candidates=[t["function"]["name"] for t in data["tools"]],
            excluded=run.excluded,
            ranking=None,
            cost=None,
        )
    if kind in ("needs_run", "needs_number", "awaiting_confirmation"):
        run.wait_version += 1
        extra.update(wait=kind, interaction=run.wait_version)
    if kind == "run_selected":
        trace["selected_run"] = data["run_id"]
    if kind in ("run_selected", "declined", "confirmed"):
        extra["interaction"] = run.wait_version
    if kind in ("tool_request", "write_dispatched"):
        observation.http_requests.set(None)
        run.active_tool = data["name"]
    if kind in ("tool_result", "evidence"):
        extra["source"] = data.get("source_url")
        extra["evidence"] = extra["event_index"]
        if "overview" in data:
            trace["head_sha"] = data["overview"].get("head_sha")
    if kind in (
        "confirmed",
        "declined",
        "awaiting_confirmation",
        "write_dispatched",
        "evidence",
    ):
        extra["operation_id"] = data.get("id")
    if kind in ("model_request", "model_reply", "proposal"):
        call = run.execution["calls"][-1]
        extra["request_id"] = call["request_id"]
        if kind == "model_request" and "retry_of" in call:
            extra["retry_of"] = call["retry_of"]
    if kind == "proposal":
        extra.update(data)
    status = data.get("status") if kind == "evidence" else None
    if kind == "tool_result":
        status = "incomplete" if data.get("incomplete") else "verified"
    tool = (
        run.active_tool
        if kind in ("tool_request", "tool_result", "evidence", "write_dispatched")
        else None
    )
    event(
        trace,
        kind,
        elapsed,
        node=run.node,
        round=run.round,
        remaining=run.remaining - run.reserved,
        attempt=trace.get("limit", run.remaining)
        - run.remaining
        + (run.reserved if not tool else 0),
        tool=tool or data.get("name"),
        status=status or kind,
        **extra,
    )


def terminal(execution, status, elapsed):
    trace = execution.get("trace")
    if not trace or not trace["events"]:
        return
    last = trace["events"][-1]
    trace["stop_reason"] = "declined" if last["kind"] == "declined" else status
    trace["remaining"] = last["remaining"]
    if trace.get("format") == 2:
        trace["ended_ms"] = time_ns() // 1000000
        duration = trace["ended_ms"] - trace["started_ms"]
        trace["wall_ms"] = duration if duration >= 0 else None
    event(
        trace,
        "terminal",
        elapsed,
        node="end",
        round=last["round"],
        tool=None,
        attempt=last["attempt"],
        remaining=last["remaining"],
        status=status,
    )

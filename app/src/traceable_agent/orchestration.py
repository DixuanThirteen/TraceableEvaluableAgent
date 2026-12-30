"""图只传递控制信息。会话、原始回复和一次性审批只存在于当前 Run 的闭包中。"""

from typing import TypedDict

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
    events.append(
        dict(
            version=1,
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
            request_id=f"{run.task_id}:m{run.round}",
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
        trace.update(scope=data, limit=run.remaining, timeout_seconds=run.limit)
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
        extra["request_id"] = f"{run.task_id}:m{run.round}"
    if kind == "proposal":
        extra["proposed"] = data["proposed"]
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

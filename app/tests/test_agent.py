"""用可控的模型和工具响应验证调用顺序、预算与取消，执行记录写入临时 SQLite。"""

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from traceable_agent import agent
from traceable_agent.catalog import PR_TOOLS
from traceable_agent.history import History
from traceable_agent.model_config import resolve_model_config
from traceable_agent.validation import TOOL_RESULTS

REPO = "owner/repo"
QUESTION = "PR #42 改了哪些文件？"


@pytest.fixture
def history(tmp_path):
    with History(tmp_path / "test.db") as history:
        yield history


def call(number=42, name="list_pr_files"):
    return {
        "role": "assistant",
        "tool_calls": [
            {
                "id": "id",
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": json.dumps({"pr_number": number}),
                },
            }
        ],
    }


@pytest.fixture
def services(monkeypatch):
    """分别记录模型请求和实际工具调用，便于确认违规请求在执行前已被拦截。"""

    monkeypatch.setenv("LLM_API_KEY", "test-credential")
    monkeypatch.setenv("LLM_BASE_URL", "https://mock.test")
    monkeypatch.setenv("LLM_MODEL", "mock-model")

    @asynccontextmanager
    async def connect(config, github_token, *, full=False):
        yield None, SimpleNamespace(
            modules=[], recheck=AsyncMock(), tools={t.name: t for t in PR_TOOLS}
        ), [{"function": {"name": name}} for name in TOOL_RESULTS]

    complete = AsyncMock()
    files = AsyncMock(return_value={"files": []})
    monkeypatch.setattr(agent, "connect", connect)
    monkeypatch.setattr(agent, "complete", complete)

    async def checked_call(session, name, arguments, *, before_call):
        before_call()
        return await files(session, name, arguments)

    monkeypatch.setattr(agent, "call_tool", checked_call)
    return complete, files


@pytest.mark.parametrize(
    "question", ["PR 改了哪些文件？", "PR #1 和 #2", "other/repo#42"]
)
def test_bad_question_never_sent_to_model(history, services, question):
    complete, files = services
    task = asyncio.run(agent.run_query(history, REPO, question))
    assert task["status"] == "failed"
    complete.assert_not_awaited()
    files.assert_not_awaited()


@pytest.mark.parametrize(
    "reply",
    [
        call(43),
        call(name="write_file"),
        call(True),
        {"role": "assistant", "content": "猜测结果"},
        {"tool_calls": call()["tool_calls"] * 2},
    ],
)
def test_invalid_model_reply_does_not_reach_mcp(history, services, reply):
    complete, files = services
    complete.return_value = reply
    task = asyncio.run(agent.run_query(history, REPO, QUESTION))
    assert task["status"] == "failed"
    assert [e["kind"] for e in task["events"]][-2:] == ["model_reply", "error"]
    files.assert_not_awaited()


@pytest.mark.parametrize("identifier", [7, "   "])
def test_invalid_identifier_stops_before_tool_execution(history, services, identifier):
    complete, files = services
    reply = call()
    reply["tool_calls"][0]["id"] = identifier
    complete.return_value = reply
    task = asyncio.run(agent.run_query(history, REPO, QUESTION))
    assert task["status"] == "failed"
    files.assert_not_awaited()


def test_rejected_arguments_never_enter_sqlite(history, services, tmp_path):
    complete, files = services
    reply = call()
    reply["tool_calls"][0]["function"]["arguments"] = json.dumps(
        {"pr_number": 42, "reasoning_content": "private-test-marker"}
    )
    complete.return_value = reply
    task = asyncio.run(agent.run_query(history, REPO, QUESTION))
    assert task["status"] == "failed"
    assert task["events"][-2]["kind"] == "model_reply"
    assert "private-test-marker" not in str(task)
    assert b"private-test-marker" not in (tmp_path / "test.db").read_bytes()
    files.assert_not_awaited()


def test_missing_final_answer_fails_without_losing_evidence(history, services):
    complete, files = services
    complete.side_effect = [
        call(),
        {"role": "assistant", "content": "<ds_safety>internal</ds_safety>Safe"},
    ]
    task = asyncio.run(agent.run_query(history, REPO, QUESTION))
    assert task["status"] == "failed"
    assert "模型未返回查询说明" in task["detail"]
    assert "internal" not in str(task)
    assert any(event["kind"] == "tool_result" for event in task["events"])
    files.assert_awaited_once()


def test_third_tool_request_is_recorded_but_not_executed(history, services):
    complete, files = services
    complete.side_effect = [call(), call(name="get_pr_overview"), call()]
    task = asyncio.run(agent.run_query(history, REPO, QUESTION))
    assert task["status"] == "failed" and "2 次工具执行上限" in task["detail"]
    assert files.await_count == 2
    assert complete.await_count == 3
    assert [e["kind"] for e in task["events"]].count("tool_request") == 2


def test_budget_starts_at_submission_and_covers_late_model_reply(
    history, services, monkeypatch
):
    # 提交时刻为 100，进入查询循环前已用 10 秒。模型恰好在总预算耗尽时返回。
    clock = 110
    monkeypatch.setattr(agent, "monotonic", lambda: clock)
    complete, files = services

    async def slow_model(*_):
        nonlocal clock
        clock = 160
        return call()

    complete.side_effect = slow_model
    task = asyncio.run(agent.run_query(history, REPO, QUESTION, started=100))
    assert task["elapsed_ms"] == 60000
    assert task["status"] == "timeout"
    assert task["events"][-1]["kind"] == "model_request"
    files.assert_not_awaited()


@pytest.mark.parametrize("cancel", [True, False])
def test_cancel_or_timeout_precedes_late_tool_result(
    history, services, monkeypatch, cancel
):
    complete, files = services
    complete.return_value = call()
    pending = asyncio.Event()

    async def delayed_result(*_):
        # 等工具真正开始后再取消，让它故意返回迟到的结果，检查终态能否保持不变。
        pending.set()
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            return {"files": ["late"]}

    files.side_effect = delayed_result

    async def execute():
        if not cancel:
            monkeypatch.setattr(agent, "TIME_LIMIT", 0.1)
        worker = asyncio.create_task(agent.run_query(history, REPO, QUESTION))
        await asyncio.wait_for(pending.wait(), 2)
        if cancel:
            worker.cancel()
            with pytest.raises(asyncio.CancelledError):
                await worker
        else:
            await asyncio.wait_for(worker, 2)

    asyncio.run(execute())
    task = history.get(history.recent()[0]["id"])
    assert task["status"] == ("cancelled" if cancel else "timeout")
    assert task["events"][-1]["kind"] == "tool_request"
    complete.assert_awaited_once()


def test_configuration_error_is_actionable(history, monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    task = asyncio.run(agent.run_query(history, REPO, QUESTION))
    assert task["status"] == "failed" and "LLM_API_KEY" in task["detail"]


def test_switching_at_submission_only_affects_next_task(history, services, monkeypatch):
    complete, _ = services
    complete.side_effect = [
        call(),
        {"content": "first test-credential"},
        call(),
        {"content": "second new-credential"},
    ]

    def on_progress(_, kind):
        if kind == "started":
            monkeypatch.setenv("LLM_MODEL", "new-model")
            monkeypatch.setenv("LLM_BASE_URL", "https://new.test")
            monkeypatch.setenv("LLM_API_KEY", "new-credential")

    first = asyncio.run(agent.run_query(history, REPO, QUESTION, progress=on_progress))
    second = asyncio.run(agent.run_query(history, REPO, QUESTION))
    assert first["detail"] == "first [REDACTED]"
    assert second["detail"] == "second [REDACTED]"
    assert [c.args[1]["model"] for c in complete.await_args_list] == [
        "mock-model",
        "mock-model",
        "new-model",
        "new-model",
    ]


def two_calls(number=42):
    reply = call(name="get_pr_overview")
    second = call(number, "list_pr_comments")["tool_calls"][0]
    second["id"] = "comments"
    reply["tool_calls"].append(second)
    return reply


def test_combined_tool_selection_records_both_results(history, services):
    complete, tool = services
    complete.side_effect = [two_calls(), {"role": "assistant", "content": "摘要"}]
    tool.side_effect = [{"overview": {"title": "修复"}}, {"comments": []}]
    task = asyncio.run(agent.run_query(history, REPO, "PR #42 概况和主讨论？"))
    assert task["status"] == "succeeded"
    assert [c.args[1] for c in tool.await_args_list] == [
        "get_pr_overview",
        "list_pr_comments",
    ]
    assert all(
        c.args[2] == {"repository": REPO, "pr_number": 42} for c in tool.await_args_list
    )
    requests = [e["payload"] for e in task["events"] if e["kind"] == "model_request"]
    assert [t["function"]["name"] for t in requests[0]["tools"]] == list(TOOL_RESULTS)
    assert [m["tool_call_id"] for m in requests[1]["messages"][-2:]] == [
        "id",
        "comments",
    ]
    assert [e["kind"] for e in task["events"]].count("tool_result") == 2
    calls = task["execution"]["calls"]
    assert len({c["request_id"] for c in calls}) == 2
    assert all(
        c["status"] == "succeeded" and c["usage_source"] == "unknown" for c in calls
    )
    assert [
        {k: c[k] for k in ("model", "promptTokens", "completionTokens", "totalTokens")}
        for c in calls
    ] == [
        {
            "model": "mock-model",
            "promptTokens": None,
            "completionTokens": None,
            "totalTokens": None,
        }
    ] * 2


@pytest.mark.parametrize("mode", ["defaultOnly", "unsupported"])
def test_tool_conflict_rejected_before_calling_model(history, services, mode):
    complete, tool = services
    base = resolve_model_config()
    config = replace(
        base, thinking="high", capabilities=replace(base.capabilities, tools=mode)
    )
    task = asyncio.run(agent.run_query(history, REPO, QUESTION, config=config))
    assert task["status"] == "failed" and "工具调用" in task["detail"]
    assert task["execution"]["calls"] == []
    complete.assert_not_awaited()
    tool.assert_not_awaited()


def test_context_limit_rechecked_for_tool_followup(history, services):
    complete, tool = services
    complete.return_value = call()
    tool.return_value = {"files": ["x" * 6000]}
    config = replace(resolve_model_config(), context_length=4096, max_tokens=512)
    task = asyncio.run(agent.run_query(history, REPO, QUESTION, config=config))
    assert task["status"] == "failed" and "上下文" in task["detail"]
    assert task["execution"]["contextLength"] == 4096
    assert len(task["execution"]["calls"]) == 1
    tool.assert_awaited_once()
    complete.assert_awaited_once()


def test_extended_request_timeout_applies_to_task_budget(
    history, services, monkeypatch
):
    complete, tool = services
    monkeypatch.setattr(agent, "monotonic", lambda: 163)
    complete.side_effect = [call(), {"content": "ok"}]
    config = replace(resolve_model_config(), timeout_seconds=80)
    task = asyncio.run(
        agent.run_query(history, REPO, QUESTION, config=config, started=100)
    )
    assert task["status"] == "succeeded"
    assert task["execution"]["timeoutSeconds"] == 80
    tool.assert_awaited_once()


def test_invalid_second_call_prevents_entire_batch(history, services):
    complete, tool = services
    complete.return_value = two_calls(43)
    task = asyncio.run(agent.run_query(history, REPO, QUESTION))
    assert task["status"] == "failed"
    tool.assert_not_awaited()


def test_batch_cannot_exceed_remaining_budget(history, services):
    complete, tool = services
    complete.side_effect = [call(), two_calls()]
    task = asyncio.run(agent.run_query(history, REPO, QUESTION))
    assert "2 次工具执行上限" in task["detail"]
    assert tool.await_count == 1


@pytest.mark.parametrize(
    "summary",
    [
        "目标分支为 minor，文件列表只返回了 9 个文件中的 7 个，文件数为 9。",
        "共修改 7 个文件。",
        "文件数：7",
    ],
)
def test_file_count_contradiction_replaced_with_verified_facts(
    history, services, summary
):
    complete, tool = services
    complete.side_effect = [call(name="get_pr_overview"), call(), {"content": summary}]
    tool.side_effect = [
        {"overview": {"base_ref": "minor", "changed_files": 9}},
        {"files": [{}] * 9, "incomplete": False},
    ]
    task = asyncio.run(agent.run_query(history, REPO, "PR #42 概况和文件列表？"))
    assert task["status"] == "succeeded"
    assert (
        "minor" in task["detail"]
        and "9 个文件" in task["detail"]
        and "7" not in task["detail"]
    )
    assert task["events"][-1]["payload"]["content"] == summary


@pytest.mark.parametrize("incomplete,warning", [(True, "不完整"), (False, "不一致")])
def test_total_and_received_have_distinct_meanings(incomplete, warning):
    overview = {"base_ref": "minor", "changed_files": 9}
    files = {"files": [{}] * 7, "incomplete": incomplete}
    answer = agent._ground_summary(
        "目标分支是什么？只回答分支名和文件数。", "main 7", overview, files
    )
    assert (
        "minor" in answer
        and "9 个文件" in answer
        and "7 个" in answer
        and warning in answer
    )
    accurate = "共修改 9 个文件，其中新增 2 个文件。"
    assert agent._ground_summary("概况？", accurate, overview, files) == accurate

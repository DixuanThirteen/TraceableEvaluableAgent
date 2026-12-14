"""用可控的模型和工具响应验证调用顺序、预算与取消，执行记录写入临时 SQLite。"""

import asyncio
import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest

from traceable_agent import agent
from traceable_agent.history import History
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

    @asynccontextmanager
    async def connect():
        yield None, "mock-model", None, [
            {"function": {"name": name}} for name in TOOL_RESULTS
        ]

    complete = AsyncMock()
    files = AsyncMock(return_value={"files": []})
    monkeypatch.setattr(agent, "connect", connect)
    monkeypatch.setattr(agent, "complete", complete)
    monkeypatch.setattr(agent, "call_tool", files)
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
    complete.return_value = call()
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

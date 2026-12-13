import asyncio
import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest

from traceable_agent import agent
from traceable_agent.history import History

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
    @asynccontextmanager
    async def connect():
        yield None, "mock-model", None, {}

    complete = AsyncMock()
    files = AsyncMock(return_value={"files": []})
    monkeypatch.setattr(agent, "connect", connect)
    monkeypatch.setattr(agent, "complete", complete)
    monkeypatch.setattr(agent, "list_files", files)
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

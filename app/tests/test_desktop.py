"""用真实子进程管道和临时数据库验证桌面通信、控制消息与退出行为。"""

import json
import subprocess
import sys

import pytest

from traceable_agent.history import History

QUERY = {"action": "query", "repository": "owner/repo", "question": "PR #42 改了什么？"}

# 只替换需要联网的查询步骤，保留计时、取消和写入终态的逻辑。
BRIDGE = """
import asyncio
import os
import sys
from pathlib import Path
from traceable_agent import desktop

os.environ["LLM_API_KEY"] = "test-secret"
if sys.argv[2] == "query":
    from traceable_agent import agent

    async def offline_query(run, question, github_token, review=None):
        run.record("validated", {"pr_number": 42})
        if question == "wait":
            await asyncio.Event().wait()
        run.record("model_reply", {"content": "模型回答 test-secret"})
        return "已完成"

    agent._query = offline_query
desktop.main(Path(sys.argv[1]))
"""


def exchange(db, request, control=None):
    cmd = [
        sys.executable,
        "-I",
        "-X",
        "utf8",
        "-c",
        BRIDGE,
        str(db),
        request.get("action", ""),
    ]
    with subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    ) as process:
        try:
            process.stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
            if control == "cancel":
                process.stdin.write('{"action":"cancel"}\n')
            process.stdin.flush()
            if control == "eof":
                process.stdin.close()
            # 模拟 Rust 持有管道写端等待结果。正常请求必须能在收到 EOF 前退出。
            assert process.wait(timeout=20) == 0
        finally:
            if process.poll() is None:
                process.kill()
        assert not process.stderr.read()
        output = process.stdout.read()
    assert "test-secret" not in output
    return [json.loads(line) for line in output.splitlines()]


def test_desktop_query_progress_and_history(tmp_path):
    db = tmp_path / "history.db"
    *progress, result = exchange(db, {**QUERY, "elapsed_ms": 250})
    assert result["type"] == "result"
    task = result["data"]
    assert task["status"] == "succeeded"
    assert task["elapsed_ms"] >= 250
    assert task["question"] == QUERY["question"]
    assert task["events"][-1]["payload"]["content"] == "模型回答 [REDACTED]"
    assert progress == [
        {"type": "progress", "task_id": task["id"], "kind": kind}
        for kind in ("started", "validated", "model_reply")
    ]
    assert exchange(db, {"action": "show", "id": task["id"]}) == [result]
    del task["events"]
    assert exchange(db, {"action": "history"}) == [{"type": "result", "data": [task]}]


def test_live_steps_match_saved_events(tmp_path):
    *progress, result = exchange(tmp_path / "steps.db", {**QUERY, "interactive": True})
    assert progress[0]["kind"] == "started"
    assert progress[0]["budget"]["step"] == 0
    events = result["data"]["events"]
    assert len(events) == 2
    for index, (live, saved) in enumerate(zip(progress[1:], events, strict=True), 1):
        assert live["kind"] == saved["kind"]
        assert live["budget"]["step"] == index


@pytest.mark.parametrize(
    "control,status", [("cancel", "cancelled"), ("eof", "interrupted")]
)
def test_desktop_stops_active_query(tmp_path, control, status):
    db = tmp_path / "history.db"
    *progress, result = exchange(db, {**QUERY, "question": "wait"}, control)
    assert progress[0]["kind"] == "started"
    assert result["type"] == "result"
    assert result["data"]["status"] == status
    with History(db) as history:
        assert history.get(progress[0]["task_id"]) == result["data"]


@pytest.mark.parametrize("timing", [{"elapsed_ms": 60000}, {"submitted_ms": 1}])
def test_desktop_counts_elapsed_time_towards_timeout(tmp_path, timing):
    messages = exchange(tmp_path / "history.db", {**QUERY, **timing})
    assert messages[-1]["data"]["status"] == "timeout"
    assert messages[-1]["data"]["events"] == []


@pytest.mark.parametrize(
    "request_data", [{"action": "show", "id": "test-secret"}, {"action": "test-secret"}]
)
def test_desktop_error_does_not_echo_input(tmp_path, request_data):
    (message,) = exchange(tmp_path / "history.db", request_data)
    assert message["type"] == "error"
    assert message["message"]

"""通过独立连接和真实子进程验证 SQLite 记录的持久化、终态保护与凭据脱敏。"""

import subprocess
import sys
from datetime import UTC, datetime
from uuid import UUID

import pytest

from traceable_agent.history import History


def test_history_survives_restart_and_reuses_repository_session(tmp_path):
    path = tmp_path / "local" / "history.sqlite"
    with History(path) as history:
        task = history.start("owner/repo", "PR #42 改了哪些文件？")
        assert UUID(task).hex == task
        assert history.event(task, "model", {"request": "查询"}, 15)
        assert history.event(task, "tool", {"files": ["目录/a.py"]}, 27)
        assert history.finish(task, "succeeded", "共 1 个文件", 50)

    with History(path) as history:
        missing = history.start("OWNER/repo", "PR #99")
        assert history.finish(missing, "failed", "HTTP 404", 11)
        other = history.start("owner/other", "PR #42")
        assert history.finish(other, "succeeded", "完成", 45)

    with History(path) as history:
        third, second, first = history.recent()
        assert history.recent(2) == [third, second]
        assert first["session_id"] == second["session_id"] != third["session_id"]
        assert first["id"] == task
        assert first["repository"] == "owner/repo"
        assert first["question"] == "PR #42 改了哪些文件？"
        assert first["status"] == "succeeded"
        assert first["elapsed_ms"] == 50
        assert datetime.fromisoformat(first["started_at"]).tzinfo == UTC
        assert second["status"] == "failed"
        assert second["detail"] == "HTTP 404"
        assert history.get(task) == {
            **first,
            "events": [
                {"kind": "model", "payload": {"request": "查询"}, "elapsed_ms": 15},
                {"kind": "tool", "payload": {"files": ["目录/a.py"]}, "elapsed_ms": 27},
            ],
        }
        assert history.get("missing") is None


def test_history_summary_tracks_pending_declined_and_partial_without_payload(tmp_path):
    with History(tmp_path / "history.db") as db:
        task = db.start("owner/repo", "PR #42")
        for kind in ("needs_number", "awaiting_confirmation"):
            db.event(task, kind, {}, 1)
            row = db.recent()[0]
            assert row["status"] == "running"
            assert row["last_event"] == kind
        db.event(task, "confirmed", {}, 1)
        assert "last_event" not in db.recent()[0]
        db.event(task, "tool_result", {"files": []}, 2)
        assert "has_result" not in db.recent()[0]
        db.event(task, "declined", {}, 1)
        db.finish(task, "cancelled", "已拒绝", 20)
        row = db.recent()[0]
        assert row["status"] == "cancelled"
        assert row["last_event"] == "declined"
        assert row["has_result"] is True
        assert "events" not in row
        detail = db.get(task)
        assert detail.pop("events")[-1]["kind"] == "declined"
        assert detail == row

        failed = db.start("owner/repo", "PR #43")
        db.event(failed, "tool_result", {"files": []}, 2)
        db.event(failed, "error", {}, 1)
        db.finish(failed, "failed", "第二次查询失败", 10)
        assert db.recent()[0]["has_result"] is True


@pytest.mark.parametrize("status", ["cancelled", "timeout", "failed", "succeeded"])
def test_late_result_cannot_change_terminal_task(tmp_path, status):
    path = tmp_path / "history.sqlite"
    with History(path) as worker:
        task = worker.start("owner/repo", "PR #42")
        with pytest.raises(ValueError):
            worker.finish(task, "running", "", 0)
        with History(path) as controller:
            assert controller.finish(task, status, "done", 100)
        assert not worker.event(task, "tool", {"result": "late"}, 111)
        assert not worker.finish(task, "succeeded", "late", 112)
        saved = worker.get(task)
        assert saved["status"] == status
        assert saved["detail"] == "done"
        assert saved["elapsed_ms"] == 100
        assert saved["events"] == []


def test_recover_only_dead_process_preserving_committed_events(tmp_path):
    path = tmp_path / "history.sqlite"
    # os._exit 跳过上下文清理，留下已提交事件和运行中任务。父进程的任务应继续运行。
    child = """
import os
import sys
from pathlib import Path
from traceable_agent.history import History

with History(Path(sys.argv[1])) as history:
    task = history.start('owner/repo', 'PR #43')
    history.event(task, 'model', {'pr': 43}, 12)
    os._exit(0)
"""
    with History(path) as worker:
        live = worker.start("owner/repo", "PR #42")
        subprocess.run([sys.executable, "-c", child, str(path)], check=True, timeout=20)
        with History(path) as reader:
            crashed, active = reader.recent()
            assert active["id"] == live and active["status"] == "running"
            assert crashed["status"] == "interrupted"
            assert reader.get(crashed["id"])["events"] == [
                {"kind": "model", "payload": {"pr": 43}, "elapsed_ms": 12}
            ]
            assert not reader.finish(crashed["id"], "succeeded", "", 25)
        assert worker.finish(live, "succeeded", "", 20)


def test_no_credentials_in_saved_text_or_nested_payload(tmp_path, monkeypatch):
    # 引号和反斜杠在 JSON 编码后会转义，若只在序列化后替换明文就会漏掉密钥。
    secret = 'fake-credential-"\\secret'
    monkeypatch.setenv("LLM_API_KEY", secret)
    path = tmp_path / "history.sqlite"
    with History(path) as history:
        task = history.start("owner/repo", f"{secret} PR #42")
        history.event(task, "model", {"messages": [{secret: "key " + secret}]}, 2)
        history.finish(task, "failed", "error " + secret, 6)
        saved = history.get(task)
        assert saved["question"] == "[REDACTED] PR #42"
        assert saved["detail"] == "error [REDACTED]"
        assert saved["events"][0]["payload"] == {
            "messages": [{"[REDACTED]": "key [REDACTED]"}]
        }
    assert b"fake-credential" not in path.read_bytes()


def test_short_placeholder_does_not_change_tool_schema(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "file")
    with History(tmp_path / "history.sqlite") as history:
        task = history.start("owner/repo", "PR #42")
        payload = {"files": [{"filename": "新文件🌳"}]}
        history.event(task, "tool_result", payload, 15)
        assert history.get(task)["events"][0]["payload"] == payload


def test_single_letter_placeholder_preserves_tool_results_and_redacts_auth(tmp_path):
    with History(tmp_path / "history.sqlite") as history:
        task = history.start("alpha/project", "PR #42 changed files", secret="a")
        payload = {
            "files": [{"filename": "main/a.py", "status": "added"}],
            "source_url": "https://github.com/alpha/project/pull/42",
        }
        history.event(task, "tool_result", payload, 10)
        history.event(task, "model_reply", {"content": "a"}, 20)
        history.finish(task, "succeeded", 'a file added. {"api_key": "a"}', 30)
        saved = history.get(task)
        assert saved["repository"] == "alpha/project"
        assert saved["question"] == "PR #42 changed files"
        assert saved["events"][0]["payload"] == payload
        assert saved["events"][1]["payload"] == {"content": "[REDACTED]"}
        assert saved["detail"] == 'a file added. {"api_key": "[REDACTED]"}'

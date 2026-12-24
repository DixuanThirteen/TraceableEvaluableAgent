"""A7 复查回归用例。所有读写只针对 pytest 独立目录。"""

import os
import sqlite3
from contextlib import closing

import pytest

from traceable_agent import recovery, storage
from traceable_agent.history import History
from traceable_agent.storage import StorageError
from traceable_agent.threads import ThreadError


def start(h, thread):
    return h.start(
        "owner/repo", "PR #1", thread_id=thread, prompt="question", secret=""
    )


def merge(h, path, policy="abort"):
    return h.manage_data({"operation": "import", "source": str(path), "policy": policy})


def preview(h, category="chat"):
    return h.manage_data({"operation": "preview", "category": category, "scope": "all"})


def confirm(h, token):
    return h.manage_data(
        {
            "operation": "delete",
            "category": "chat",
            "scope": "all",
            "token": token,
            "confirmed": True,
        }
    )


@pytest.mark.parametrize(
    "payload",
    [
        '{"messages":[{"role":"user"},null]}',
        '{"messages":"bad"}',
        '{"messages":[["bad"]]}',
        '{"messages":[{"content":NaN}]}',
        '{"messages":[{"content":"\\ud800"}]}',
        b'{"messages":[]}',
    ],
)
def test_import_rejects_unreadable_event_without_partial_records(tmp_path, payload):
    path = tmp_path / "source.sqlite3"
    with History(path) as src:
        for name in ("good", "broken"):
            task = start(src, name)
            src.event(
                task,
                "model_request",
                {"messages": [{"role": "user", "content": "hello"}]},
                1,
            )
            src.finish(task, "succeeded", "answer", 3)
        with src._db:
            src._db.execute(
                "UPDATE events SET payload=? WHERE task_id=?", (payload, task)
            )
    with History(tmp_path / "target.sqlite3") as dst:
        dst.append_turn("existing", "p", "a", secret="")
        with pytest.raises(StorageError):
            merge(dst, path, "skip")
        assert dst.recent() == []
        assert [t["id"] for t in dst.threads()] == ["existing"]
        assert dst.conversation("existing")[0]["answer"] == "a"
        assert dst._db.execute("SELECT count(*) FROM sessions").fetchone()[0] == 0


@pytest.mark.parametrize(
    "status", ["timeout", "cancelled", "failed", "interrupted", "succeeded"]
)
def test_unresolved_action_blocks_retry_and_deletion_in_all_terminal_states(
    tmp_path, status
):
    path = tmp_path / "history.sqlite3"
    with History(path) as h:
        task = start(h, "t")
        h.event(task, "write_dispatched", {"id": "send", "target": "one"}, 1)
        h.event(
            task,
            "evidence",
            {"type": "receipt", "id": "send", "target": "two", "status": "succeeded"},
            2,
        )
        h.event(
            task,
            "evidence",
            {"type": "receipt", "id": "send", "target": "one", "status": "pending"},
            3,
        )
        assert h.finish(task, status, "end", 4)
        assert not h.finish(task, "succeeded", "late", 5)
        assert not h.event(
            task,
            "evidence",
            {"type": "receipt", "id": "send", "target": "one", "status": "succeeded"},
            6,
        )
    with History(path) as h:
        saved = h.get(task)
        assert saved["status"] == status and saved["needs_receipt"]
        assert h.recent()[0]["needs_receipt"]
        assert "核对回执" in h.conversation("t")[0]["answer"]
        with pytest.raises(ThreadError, match="核对回执"):
            h.start("owner/repo", "PR #1", thread_id="t", parent_id=task)
        h.change_thread("t", "delete", True)
        assert preview(h, "audit")["count"] == 0


@pytest.mark.parametrize(
    "change",
    [
        {"name": "wrong"},
        {"repository": "other/repo"},
        {"target": "owner/repo#2"},
        {"id": "other"},
        {"name": None},
    ],
)
def test_mismatched_receipt_holds_on_finish_reopen_and_import(tmp_path, change):
    path = tmp_path / "source.db"
    with History(path) as h:
        task = start(h, "t")
        info = {"id": "one", "target": "owner/repo#1", "name": "simulate_note"}
        h.event(task, "validated", {"repository": "Owner/Repo", "pr_number": 1}, 1)
        h.event(task, "write_dispatched", info, 1)
        receipt = dict(
            info, type="receipt", repository="owner/repo", status="succeeded"
        )
        h.event(task, "evidence", {**receipt, **change}, 1)
        h.finish(task, "interrupted", "中断", 1)
        assert h.get(task)["needs_receipt"]
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DELETE FROM receipt_holds")
    with History(tmp_path / "imported.db") as dest:
        merge(dest, path)
        assert dest.get(task)["needs_receipt"]
    with History(path) as h:
        assert h.recent()[0]["needs_receipt"]
        with pytest.raises(ThreadError, match="核对回执"):
            h.start("owner/repo", "PR #1", thread_id="t", parent_id=task)


@pytest.mark.parametrize("result", ["succeeded", "failed", "delivered"])
def test_matching_final_receipt_allows_retry_and_preserves_original_status(
    tmp_path, result
):
    with History(tmp_path / "test.sqlite") as h:
        task = start(h, "t")
        for key in ["one", "two"]:
            info = {"id": key, "target": "target"}
            h.event(task, "write_dispatched", info, 1)
            h.event(task, "evidence", {**info, "type": "receipt", "status": result}, 2)
        h.finish(task, "timeout", "timeout", 3)
        assert "needs_receipt" not in h.get(task)
        assert bool(h.recent()[0].get("has_result")) == (result != "failed")
        assert h.get(task)["status"] == "timeout"
        child = h.start("owner/repo", "PR #1", thread_id="t", parent_id=task)
        assert h.get(child)["parent_id"] == task


@pytest.mark.parametrize("bulk", [True, False])
def test_late_failure_cannot_restore_usage_after_delete(tmp_path, bulk):
    path = tmp_path / "history.sqlite"
    with History(path) as waiter, History(path) as controller:
        waiter.append_turn("t", "p", "a", secret="")
        waiter.chat_context("t", None)
        if bulk:
            confirm(controller, preview(controller)["token"])
        else:
            controller.change_thread("t", "delete", True)
        waiter.record_chat_failure("t", {"calls": []}, secret="")
        assert controller.threads() == []
        assert (
            controller.manage_data({"operation": "usage"})["categories"]["chat"][
                "count"
            ]
            == 0
        )
        assert (
            controller._db.execute("SELECT count(*) FROM model_executions").fetchone()[
                0
            ]
            == 0
        )
        waiter.record_chat_failure("active", {"calls": []}, secret="")
        assert (
            controller._db.execute("SELECT count(*) FROM model_executions").fetchone()[
                0
            ]
            == 1
        )


@pytest.mark.parametrize(
    ("operation", "value"),
    [
        ("rename", "edited"),
        ("archived", True),
        ("pinned", True),
        ("bind", "owner/repo"),
    ],
)
def test_new_metadata_invalidates_existing_preview(tmp_path, operation, value):
    path = tmp_path / "history.sqlite"
    with History(path) as h, History(path) as other:
        h.append_turn("t", "p", "a", secret="")
        h.change_thread("t", "rename", "initial")
        before = preview(h)
        other.change_thread("t", operation, value)
        with pytest.raises(StorageError, match="重新预览"):
            confirm(h, before["token"])
        assert len(h.conversation("t")) == 1
        after = preview(h)
        assert before["count"] == after["count"] == 1
        assert confirm(h, after["token"])["deleted"] == 1


@pytest.mark.skipif(os.name != "nt", reason="Windows 进程创建时间")
def test_owner_identity_detects_reused_pid_and_handles_access_denied(
    tmp_path, monkeypatch
):
    path = tmp_path / "history.sqlite"
    birth = recovery.process_birth(os.getpid())
    assert birth is not None
    with History(path) as worker:
        live = start(worker, "live")
        stale = start(worker, "stale")
        legacy = start(worker, "legacy")
        with worker._db:
            worker._db.execute(
                "UPDATE task_owners SET birth_us=? WHERE task_id=?",
                (birth - 1000000, stale),
            )
            worker._db.execute("DELETE FROM task_owners WHERE task_id=?", (legacy,))
            worker._db.execute(
                "UPDATE tasks SET started_at='2020-01-01T00:00:00+00:00'"
            )
        with monkeypatch.context() as patch:
            patch.setattr(recovery, "process_birth", lambda pid: None)
            with History(path) as reader:
                assert all(x["status"] == "running" for x in reader.recent())
        with History(path) as reader:
            assert reader.get(live)["status"] == "running"
            for task in (stale, legacy):
                assert reader.get(task)["status"] == "interrupted"
            assert len(reader.conversation("stale")) == 1
        assert worker.finish(live, "succeeded", "ok", 9)
        assert not worker._db.execute("SELECT 1 FROM task_owners").fetchone()


def version_one(path):
    with History(path) as h:
        task = start(h, "old")
        h.event(task, "write_dispatched", {"id": "send", "target": "test"}, 1)
        h.finish(task, "cancelled", "old result", 2)
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            DROP TABLE task_owners;
            DELETE FROM receipt_holds;
            UPDATE tasks SET detail='old result';
            PRAGMA user_version=1;
        """)
    return task


def test_version_one_backup_recovery_import_and_receipt_backfill(tmp_path):
    path = tmp_path / "v1.sqlite3"
    task = version_one(path)
    with History(tmp_path / "imported.sqlite3") as dst:
        assert merge(dst, path)["tasks"] == 1
        assert dst.get(task)["needs_receipt"]
    with History(path) as upgraded:
        assert upgraded.get(task)["status"] == "cancelled"
        assert upgraded.get(task)["needs_receipt"]
        assert upgraded.get(task)["detail"] == "old result"
        assert (
            upgraded._db.execute("PRAGMA user_version").fetchone()[0] == storage.VERSION
        )
        assert not upgraded._db.execute("PRAGMA foreign_key_check").fetchall()
    (backup,) = list((tmp_path / "backups").glob("*.sqlite3"))
    with closing(storage.readonly(backup)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 1
        assert not db.execute("SELECT 1 FROM receipt_holds").fetchone()
        assert db.execute("SELECT status FROM tasks").fetchone()[0] == "cancelled"


def test_version_one_upgrade_rolls_back_on_failure(tmp_path, monkeypatch):
    path = tmp_path / "upgrade.sqlite3"
    version_one(path)
    monkeypatch.setattr(storage, "SCHEMA", storage.SCHEMA + "INVALID;")
    with pytest.raises(sqlite3.Error), History(path):
        pass
    with closing(storage.readonly(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 1
        assert not db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='task_owners'"
        ).fetchone()


@pytest.mark.parametrize("visible", [False, True])
def test_import_counts_only_visible_threads_and_keeps_tombstones(tmp_path, visible):
    path = tmp_path / "source.sqlite"
    with History(path) as h:
        h.append_turn("removed", "p", "a", secret="")
        h.change_thread("removed", "delete", True)
        if visible:
            h.append_turn("old", "p", "a", secret="")
            h.change_thread("bound", "bind", "owner/repo")
            h.record_chat_failure("failed", {"calls": []}, secret="")
    with History(tmp_path / "target.sqlite") as h:
        expected = 2 if visible else 0
        result = merge(h, path)
        assert result["threads"] == len(h.threads()) == expected
        with pytest.raises(ThreadError):
            h.append_turn("removed", "p", "late", secret="")
        assert merge(h, path, "skip") == {"threads": 0, "tasks": 0, "skipped": expected}

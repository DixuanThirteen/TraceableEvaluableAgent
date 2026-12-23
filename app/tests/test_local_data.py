import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from traceable_agent import history, storage
from traceable_agent.history import History
from traceable_agent.storage import StorageError


def legacy(path):
    with closing(sqlite3.connect(path)) as db:
        db.executescript(
            history._SCHEMA.split("CREATE TABLE IF NOT EXISTS chat_threads")[0]
        )
        db.executescript("""
            INSERT INTO sessions VALUES(4,'owner/repo');
            INSERT INTO tasks VALUES('old',4,12,'PR #1','2023-01-01','timeout','timeout',12);
            INSERT INTO events VALUES(1,'old','evidence','{"type":"citation","path":"doc"}',10);
            INSERT INTO chat_turns VALUES(1,'thread','prompt','answer','old','2023-01-01');
        """)


def manage(h, operation, **params):
    return h.manage_data(dict(operation=operation, **params))


def clear(h, category, scope="all", count=1):
    args = {"category": category, "scope": scope}
    preview = manage(h, "preview", **args)
    assert preview["count"] == count
    with pytest.raises(StorageError):
        manage(h, "delete", **args, token=preview["token"])
    result = manage(h, "delete", **args, token=preview["token"], confirmed=True)
    assert result["deleted"] == count
    return result


def test_migration_backup_can_reopen_and_does_not_repeat(tmp_path):
    path = tmp_path / "old.sqlite3"
    legacy(path)
    with History(path) as h:
        original = h.get("old")
        assert original["status"] == "timeout"
        assert original["events"][0]["payload"]["path"] == "doc"
        assert h.conversation("thread")[0]["task"] == original
        assert manage(h, "usage")["version"] == storage.VERSION
    with History(path) as h:
        assert h.get("old") == original
    (backup,) = (tmp_path / "backups").glob("*.sqlite3")
    with closing(sqlite3.connect(backup)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 0
    with History(backup) as h:
        assert h.get("old") == original


def test_backup_failure_and_invalid_schema_do_not_upgrade(tmp_path, monkeypatch):
    path = tmp_path / "old.sqlite"
    legacy(path)
    (tmp_path / "backups").touch()
    with pytest.raises(OSError), History(path):
        pass
    (tmp_path / "backups").unlink()
    monkeypatch.setattr(history, "_SCHEMA", history._SCHEMA + "INVALID;")
    with pytest.raises(sqlite3.Error), History(path):
        pass
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 0
        assert not db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='chat_threads'"
        ).fetchone()
        db.execute("PRAGMA user_version=999")
    with pytest.raises(StorageError), History(path):
        pass


def test_export_import_and_remap(tmp_path):
    path = tmp_path / "source.sqlite3"
    with History(path) as h:
        h.append_turn(
            "new",
            "p",
            "a",
            execution={"calls": []},
            target={"repository": "owner/repo", "kind": "run"},
        )
        key = h.start("owner/repo", "PR #1", thread_id="pr", prompt="p")
        h.event(key, "evidence", {"path": "file"}, 0)
        h.finish(key, "succeeded", "done", 3)
        child = h.start(
            "owner/repo", "PR #1", thread_id="pr", prompt="p", parent_id=key
        )
        h.finish(child, "cancelled", "stop", 4)
        h.change_thread("pr", "pinned", True)
        exp = h.start("owner/repo", "PR #1", experiment=True)
        h.finish(exp, "failed", "failed", 5)
        export = Path(manage(h, "export")["path"])
        assert export.is_file()
        assert export.parent == tmp_path / "exports"
    with History(tmp_path / "dest.sqlite3") as h:
        h.append_turn("new", "local", "kept")
        h.append_turn("different", "x", "y")
        for policy in [None, "overwrite", "abort"]:
            with pytest.raises(StorageError):
                manage(h, "import", source=str(export), policy=policy)
            assert not h.recent()
        assert manage(h, "import", source=str(export), policy="skip") == {
            "threads": 1,
            "tasks": 3,
            "skipped": 1,
        }
        assert h.conversation("new")[0]["answer"] == "kept"
        assert h.threads()[0]["pinned"]
        assert h.get(child)["parent_id"] == key
        assert h.conversation("pr")[0]["task"]["events"][0]["payload"]["path"] == "file"
        assert manage(h, "import", source=str(export), policy="skip")["tasks"] == 0
        assert manage(h, "usage")["categories"]["experiment"]["count"] == 1
        clear(h, "experiment")
        assert not h.get(exp) and h.get(key)
    with History(tmp_path / "other.sqlite") as h:
        h.append_turn("first", "p", "a")
        manage(h, "import", source=str(export), policy="abort")
        turn = h.conversation("new")[0]
        assert turn["execution"] == {"calls": []}
        assert turn["target"]["kind"] == "run"
        assert "execution" not in h.conversation("first")[0]


def test_legacy_import_and_separate_retention(tmp_path):
    source = tmp_path / "old.sqlite"
    legacy(source)
    path = tmp_path / "dest.sqlite3"
    with History(path) as h:
        manage(h, "import", source=str(source), policy="abort")
        assert not (tmp_path / "backups").exists()
        h.append_turn("current", "p", "a")
        manage(h, "retention", category="chat", days=30)
        clear(h, "audit", count=0)
    with History(path) as h:
        assert manage(h, "usage")["categories"]["chat"]["days"] == 30
        assert clear(h, "chat", "expired")["threads"] == ["thread"]
        assert h.conversation("current")
        assert h.get("old")["events"]
        clear(h, "audit")
        assert h.get("old") is None
        assert not h._db.execute("PRAGMA foreign_key_check").fetchall()


def test_stale_preview_in_use_and_cache(tmp_path):
    path = tmp_path / "history.sqlite3"
    with History(path) as h:
        h.append_turn("one", "p", "a")
        args = {"category": "chat", "scope": "all"}
        token = manage(h, "preview", **args)["token"]
        with History(path) as other:
            other.append_turn("one", "p2", "a2")
        with pytest.raises(StorageError):
            manage(h, "delete", token=token, confirmed=True, **args)
        key = h.start("owner/repo", "PR #1", thread_id="one", prompt="p")
        h.event(key, "evidence", {"path": "doc"}, 2)
        clear(h, "chat", count=0)
        clear(h, "audit", count=0)
        with pytest.raises(StorageError):
            manage(h, "export")
        for folder, name in [
            ("cache", "x.cache"),
            ("indexes", "x.idx"),
            ("cache", "history.sqlite3"),
        ]:
            (tmp_path / folder).mkdir(exist_ok=True)
            (tmp_path / folder / name).write_bytes(b"data")
        assert manage(h, "usage")["categories"]["cache"]["bytes"] == 4
        clear(h, "cache")
        assert not (tmp_path / "cache/x.cache").exists()
        assert (tmp_path / "indexes/x.idx").exists()
        assert (tmp_path / "cache/history.sqlite3").exists()
        assert h.get(key)["events"]
        assert len(h.conversation("one")) == 2


def test_import_failure_rolls_back(tmp_path):
    path = tmp_path / "old.sqlite"
    legacy(path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE events SET payload='bad'")
    with History(tmp_path / "new.sqlite") as h:
        for source in [path, h.path, tmp_path / "unknown.sqlite"]:
            with pytest.raises(StorageError):
                manage(h, "import", source=str(source), policy="skip")
        assert not h.recent() and not h.threads()


def test_crash_restores_pending_turn_once_and_checks_receipts(tmp_path):
    path = tmp_path / "history.sqlite3"
    child = """
import sys,os
from pathlib import Path
from traceable_agent.history import History
with History(Path(sys.argv[1])) as h:
    for name in ['waiting','sent','resolved']:
        key=h.start('owner/repo','PR #1',thread_id=name,prompt='p',secret='secret')
        if name=='waiting':
            h.event(key,'awaiting_confirmation',{},1)
        else:
            h.event(key,'write_dispatched',{'id':'1','target':'x'},1)
            h.event(key,'evidence',{'type':'receipt','target':'x','id':'1' if name=='resolved' else '2','status':'succeeded'},2)
    os._exit(0)
"""
    subprocess.run([sys.executable, "-c", child, str(path)], check=True, timeout=20)
    for _ in range(2):
        with History(path) as h:
            (waiting,) = h.conversation("waiting")
            assert "失效" in waiting["answer"]
            (sent,) = h.conversation("sent")
            assert "核对回执" in sent["answer"]
            assert "核对回执" not in h.conversation("resolved")[0]["answer"]
            with pytest.raises(history.threads.ThreadError):
                h.start(
                    "owner/repo",
                    "PR #1",
                    thread_id="sent",
                    parent_id=sent["task"]["id"],
                )
            assert not h.finish(waiting["task"]["id"], "succeeded", "late", 3)


@pytest.mark.parametrize("status", ["cancelled", "timeout"])
def test_late_turn_and_deleted_thread(tmp_path, status):
    path = tmp_path / "history.sqlite3"
    with History(path) as h:
        key = h.start(
            "owner/repo", "PR #1", thread_id="t", prompt="secret", secret="secret"
        )
        with History(path) as controller:
            controller.finish(key, status, "closed", 5)
        assert not h.finish(key, "succeeded", "late", 9)
        (turn,) = h.conversation("t")
        assert turn["answer"] == "closed" and "secret" not in turn["prompt"]
        key = h.start("owner/repo", "PR #2", thread_id="t", prompt="p")
        h.change_thread("t", "delete", True)
        h.finish(key, "succeeded", "late", 9)
        assert not h.conversation("t")

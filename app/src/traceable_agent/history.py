"""SQLite history shared by the CLI and desktop execution paths."""

import json
import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Self
from uuid import uuid4

DEFAULT_DATABASE = Path(__file__).resolve().parents[3] / "data/local/history.sqlite3"

_SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY,
    repository TEXT NOT NULL UNIQUE COLLATE NOCASE
);
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    owner_pid INTEGER NOT NULL,
    question TEXT NOT NULL,
    started_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'running',
    detail TEXT NOT NULL DEFAULT '',
    elapsed_ms INTEGER
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id),
    kind TEXT NOT NULL,
    payload TEXT NOT NULL,
    elapsed_ms INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS events_by_task ON events(task_id);
"""
_TASKS = """
SELECT tasks.id, session_id, repository, question, started_at, status, detail, elapsed_ms
FROM tasks JOIN sessions ON sessions.id = tasks.session_id
"""
_TERMINAL = {"succeeded", "failed", "timeout", "cancelled", "interrupted"}


def _redact(value, *, redact_keys=True):
    secret = os.getenv("LLM_API_KEY")
    if not secret:
        return value
    if isinstance(value, str):
        return value.replace(secret, "[REDACTED]")
    if isinstance(value, dict):
        return {
            (_redact(key) if redact_keys else key): _redact(
                item, redact_keys=redact_keys
            )
            for key, item in value.items()
        }
    if isinstance(value, (tuple, list)):
        return [_redact(item, redact_keys=redact_keys) for item in value]
    return value


def _owner_exited(pid: int) -> bool:
    # On Windows os.kill(pid, 0) would terminate the other process.
    try:
        if os.name == "nt":
            import _winapi

            handle = _winapi.OpenProcess(_winapi.SYNCHRONIZE, False, pid)
            try:
                return _winapi.WaitForSingleObject(handle, 0) == 0
            finally:
                _winapi.CloseHandle(handle)
        os.kill(pid, 0)
        return False
    except ProcessLookupError:
        return True
    except OSError as error:
        # OpenProcess reports ERROR_INVALID_PARAMETER for a nonexistent PID.
        # Access denied or an unknown error does not prove the owner exited.
        return getattr(error, "winerror", None) == 87


class History:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._active: dict[str, str] = {}

    def __enter__(self) -> Self:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path)
        try:
            self._db.row_factory = sqlite3.Row
            self._db.executescript(_SCHEMA)
            running = self._db.execute(
                "SELECT id, owner_pid FROM tasks WHERE status = 'running'"
            ).fetchall()
            for task_id, pid in running:
                if _owner_exited(pid):
                    self.finish(task_id, "interrupted", "上次执行意外中断。", None)
        except BaseException:
            self._db.close()
            raise
        return self

    def __exit__(self, *_exc) -> None:
        try:
            for task_id in self._active.copy():
                self.finish(task_id, "interrupted", "任务未完成时退出。", None)
        finally:
            self._db.close()

    def start(self, repository: str, question: str) -> str:
        task_id = uuid4().hex
        saved_repository = _redact(repository)
        with self._db:
            self._db.execute(
                "INSERT INTO sessions(repository) VALUES (?) ON CONFLICT DO NOTHING",
                (saved_repository,),
            )
            self._db.execute(
                """INSERT INTO tasks(id, session_id, owner_pid, question, started_at)
                   SELECT ?, id, ?, ?, ? FROM sessions WHERE repository = ?""",
                (
                    task_id,
                    os.getpid(),
                    _redact(question),
                    datetime.now(UTC).isoformat(),
                    saved_repository,
                ),
            )
        self._active[task_id] = repository
        return task_id

    def repository_for(self, task_id: str) -> str:
        """Use the live binding, not a possibly redacted value from the log."""
        return self._active[task_id]

    def event(self, task_id: str, kind: str, payload: dict, elapsed_ms: int) -> bool:
        # The Rust tool has fixed field names, also used by the CLI to render
        # results. A local model's placeholder key can be as short as "file".
        saved = _redact(payload, redact_keys=kind != "tool_result")
        # Test status and write the event in a single statement, even if a
        # separate connection cancels the task while a tool is returning.
        with self._db:
            write = self._db.execute(
                """INSERT INTO events(task_id, kind, payload, elapsed_ms)
                   SELECT id, ?, ?, ? FROM tasks WHERE id = ? AND status = 'running'""",
                (
                    kind,
                    json.dumps(saved, ensure_ascii=False),
                    elapsed_ms,
                    task_id,
                ),
            )
        return write.rowcount == 1

    def finish(
        self, task_id: str, status: str, detail: str, elapsed_ms: int | None
    ) -> bool:
        if status not in _TERMINAL:
            raise ValueError("无效的任务终态。")
        with self._db:
            write = self._db.execute(
                """UPDATE tasks SET status = ?, detail = ?, elapsed_ms = ?
                   WHERE id = ? AND status = 'running'""",
                (status, _redact(detail), elapsed_ms, task_id),
            )
        self._active.pop(task_id, None)
        return write.rowcount == 1

    def recent(self, limit: int = 20) -> list[dict]:
        rows = self._db.execute(_TASKS + " ORDER BY tasks.rowid DESC LIMIT ?", (limit,))
        return [dict(row) for row in rows]

    def get(self, task_id: str) -> dict | None:
        row = self._db.execute(_TASKS + " WHERE tasks.id = ?", (task_id,)).fetchone()
        if row is None:
            return None
        events = self._db.execute(
            "SELECT kind, payload, elapsed_ms FROM events WHERE task_id = ? ORDER BY id",
            (task_id,),
        )
        return {
            **row,
            "events": [
                {"kind": kind, "payload": json.loads(payload), "elapsed_ms": elapsed}
                for kind, payload, elapsed in events
            ],
        }

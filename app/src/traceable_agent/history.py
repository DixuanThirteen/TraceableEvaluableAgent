"""通过 SQLite 保存仓库绑定、查询事件和聊天记录，供命令行与桌面端共用。"""

import json
import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Self
from uuid import uuid4

from .replies import visible_reply

DEFAULT_DATABASE = Path(__file__).resolve().parents[3] / "data/local/history.sqlite3"

# sessions 按仓库复用，chat_turns 按对话分组。同一仓库的不同聊天只共享仓库绑定，
# 每轮带 PR 的问答通过 task_id 关联自己的工具证据。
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
CREATE TABLE IF NOT EXISTS chat_turns (
    id INTEGER PRIMARY KEY,
    thread_id TEXT NOT NULL,
    prompt TEXT NOT NULL,
    answer TEXT NOT NULL,
    task_id TEXT REFERENCES tasks(id),
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS turns_by_thread ON chat_turns(thread_id, id);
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
    # Windows 上 os.kill(pid, 0) 可能终止目标进程，改用进程句柄检查退出状态。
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
        # OpenProcess 找不到该 PID 时返回错误 87。权限不足等情况无法确认，保留运行状态。
        return getattr(error, "winerror", None) == 87


class History:
    """每个上下文独立管理连接。逐条提交执行事件，进程异常退出后仍可查阅已完成的步骤。"""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._active: dict[str, str] = {}

    def __enter__(self) -> Self:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path)
        try:
            self._db.row_factory = sqlite3.Row
            self._db.executescript(_SCHEMA)
            # 桌面查询和历史读取可由不同进程并发执行，只恢复所属进程已退出的任务。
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
        """执行工具时使用内存中的原始仓库名，避免误用历史中已脱敏的文本。"""
        return self._active[task_id]

    def event(self, task_id: str, kind: str, payload: dict, elapsed_ms: int) -> bool:
        # Rust 返回固定字段名。若本地占位密钥恰好是 file，替换键名会破坏 files 等字段。
        saved = _redact(payload, redact_keys=kind != "tool_result")
        # 用一条 SQL 同时检查状态并写入，防止另一连接在检查和写入之间取消任务。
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
        """只有首次将运行中任务改为终态时返回 True，后续结果不能覆盖它。"""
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

    def append_turn(self, thread_id: str, prompt: str, answer: str, task_id=None):
        with self._db:
            self._db.execute(
                """INSERT INTO chat_turns(thread_id,prompt,answer,task_id,created_at)
                   VALUES (?,?,?,?,?)""",
                (
                    thread_id,
                    _redact(prompt),
                    _redact(answer),
                    task_id,
                    datetime.now(UTC).isoformat(),
                ),
            )

    def threads(self) -> list[dict]:
        rows = self._db.execute(
            """SELECT t.thread_id AS id, substr(t.prompt,1,80) AS title,
                      last.created_at AS updated_at, grouped.turns
               FROM (SELECT min(id) AS first_id, max(id) AS last_id, count(*) AS turns
                     FROM chat_turns GROUP BY thread_id) grouped
               JOIN chat_turns t ON t.id = grouped.first_id
               JOIN chat_turns last ON last.id = grouped.last_id ORDER BY last.id DESC"""
        )
        return [dict(row) for row in rows]

    def conversation(self, thread_id: str, limit: int = -1) -> list[dict]:
        # 倒序取最近若干轮，再按对话顺序交给模型。界面回看时默认读取全部记录。
        rows = self._db.execute(
            """SELECT prompt, answer, task_id FROM chat_turns
               WHERE thread_id = ? ORDER BY id DESC LIMIT ?""",
            (thread_id, limit),
        )
        return [
            {
                "prompt": prompt,
                "answer": visible_reply(answer),
                "task": self.get(task_id) if task_id else None,
            }
            for prompt, answer, task_id in reversed(rows.fetchall())
        ]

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
            "detail": (
                visible_reply(row["detail"])
                if row["status"] == "succeeded"
                else row["detail"]
            ),
            "events": [
                {"kind": kind, "payload": json.loads(payload), "elapsed_ms": elapsed}
                for kind, payload, elapsed in events
            ],
        }

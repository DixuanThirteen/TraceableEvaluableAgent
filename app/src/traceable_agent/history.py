"""通过 SQLite 保存仓库绑定、查询事件和聊天记录，供命令行与桌面端共用。"""

import json
import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Self
from uuid import uuid4

from . import (
    checkpoints,
    evidence,
    observation,
    orchestration,
    recovery,
    storage,
    threads,
)
from .catalog import QueryError
from .orchestration import terminal
from .replies import public_event, visible_reply
from .runtime import runtime_path
from .validation import history_results

DEFAULT_DATABASE = (
    runtime_path("TRACEABLE_AGENT_DATA_DIR", "data/local") / "history.sqlite3"
)

# sessions 按仓库复用，chat_turns 按对话分组。同一仓库的不同聊天只共享仓库绑定，
# 每轮带 PR 的问答通过 task_id 关联自己的工具证据。
_SCHEMA = """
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
CREATE TABLE IF NOT EXISTS model_executions (
    task_id TEXT UNIQUE REFERENCES tasks(id),
    turn_id INTEGER UNIQUE REFERENCES chat_turns(id),
    failed_thread_id TEXT,
    recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    execution TEXT NOT NULL,
    CHECK ((task_id IS NOT NULL) + (turn_id IS NOT NULL) + (failed_thread_id IS NOT NULL) = 1)
);
""" + threads.SCHEMA
# 列表在 SQL 中区分失败回执和有效结果，不传输证据正文，不改变原始终态。
_TASKS = """
SELECT tasks.id, session_id, repository, question, started_at, status, detail, elapsed_ms, execution, parent_id,
       EXISTS(SELECT 1 FROM receipt_holds WHERE task_id=tasks.id) AS needs_receipt,
       CASE WHEN status IN ('running', 'cancelled') THEN
           (SELECT kind FROM events WHERE task_id = tasks.id ORDER BY id DESC LIMIT 1)
       END AS last_event,
       CASE WHEN status NOT IN ('running', 'succeeded') THEN
           EXISTS(SELECT 1 FROM events WHERE task_id = tasks.id AND
             (kind='tool_result' OR (kind='evidence' AND CASE WHEN json_valid(payload) THEN
                json_extract(payload,'$.type') IS NOT 'receipt'
                OR (json_extract(payload,'$.status') IN ('succeeded','delivered','accepted')
                    AND NOT EXISTS(SELECT 1 FROM receipt_holds WHERE task_id=tasks.id))
              END)))
       END AS has_result
FROM tasks JOIN sessions ON sessions.id = tasks.session_id
LEFT JOIN model_executions e ON e.task_id = tasks.id
LEFT JOIN task_links l ON l.task_id=tasks.id
"""
_TERMINAL = {"succeeded", "failed", "timeout", "cancelled", "interrupted"}


def _redact(value, secret, *, redact_keys=True):
    if isinstance(value, str):
        return observation.clean(value, secret)
    if isinstance(value, dict):
        return {
            (_redact(key, secret) if redact_keys else key): _redact(
                item, secret, redact_keys=redact_keys
            )
            for key, item in value.items()
        }
    if isinstance(value, (tuple, list)):
        return [_redact(item, secret, redact_keys=redact_keys) for item in value]
    return value


def _encoded(execution: dict, secret: str | None) -> str:
    return json.dumps(_redact(execution, secret, redact_keys=False), ensure_ascii=False)


def _task(row: sqlite3.Row) -> dict:
    task = dict(row)
    if task.pop("needs_receipt"):
        task["needs_receipt"] = True
    if task["last_event"] not in (
        "awaiting_confirmation",
        "needs_number",
        "needs_run",
        "declined",
    ):
        del task["last_event"]
    if task.pop("has_result"):
        task["has_result"] = True
    if task["parent_id"] is None:
        del task["parent_id"]
    if value := task.pop("execution"):
        task["execution"] = json.loads(value)
        if "trace" in task["execution"]:
            task["trace"] = task["execution"].pop("trace")
    if task["status"] == "succeeded":
        task["detail"] = visible_reply(task["detail"])
    return task


class History:
    """每个上下文独立管理连接。逐条提交执行事件，进程异常退出后仍可查阅已完成的步骤。"""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._active: dict[str, tuple[str, str | None]] = {}

    def __enter__(self) -> Self:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path)
        try:
            self._db.row_factory = sqlite3.Row
            storage.initialize(self._db, self.path, _SCHEMA)
            # 桌面查询和历史读取可由不同进程并发执行，只恢复所属进程已退出的任务。
            running = self._db.execute(
                """SELECT id, owner_pid, birth_us, started_at FROM tasks
                   LEFT JOIN task_owners ON task_id=id WHERE status = 'running'"""
            ).fetchall()
            for task_id, pid, birth, started in running:
                if recovery.owner_exited(pid, birth, started):
                    checkpoints.recover(self, task_id, pid, birth, started)
            checkpoints.expire(self)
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

    def start(
        self,
        repository: str,
        question: str,
        *,
        secret: str | None = None,
        execution: dict | None = None,
        thread_id: str | None = None,
        parent_id: str | None = None,
        prompt: str | None = None,
        experiment: bool = False,
    ) -> str:
        task_id = uuid4().hex
        # 每个任务的脱敏依据随提交时的凭据固定，配置切换不影响尚未落库的结果。
        if secret is None:
            secret = os.getenv("LLM_API_KEY")
        saved_repository = _redact(repository, secret)
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            if thread_id:
                threads.bind(self._db, thread_id, saved_repository)
            if parent_id is not None:
                parent = self.get(parent_id)
                if parent and parent.get("needs_receipt"):
                    raise threads.ThreadError("外部操作结果不明，请先核对回执。")
                if (
                    not thread_id
                    or not parent
                    or not self._db.execute(
                        "SELECT 1 FROM chat_turns WHERE thread_id=? AND task_id=?",
                        (thread_id, parent_id),
                    ).fetchone()
                    or parent["repository"].lower() != saved_repository.lower()
                    or parent["question"] != _redact(question, secret)
                ):
                    raise threads.ThreadError(
                        "重新查询必须使用当前会话的原任务和原问题。"
                    )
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
                    _redact(question, secret),
                    datetime.now(UTC).isoformat(),
                    saved_repository,
                ),
            )
            birth = recovery.process_birth(os.getpid())
            if birth is not None:
                self._db.execute(
                    "INSERT INTO task_owners VALUES (?,?)", (task_id, birth)
                )
            if thread_id and prompt is not None:
                self._db.execute(
                    "INSERT INTO pending_turns VALUES (?,?,?)",
                    (task_id, thread_id, _redact(prompt, secret)),
                )
            if experiment:
                self._db.execute("INSERT INTO experiment_tasks VALUES (?)", (task_id,))
            if parent_id is not None:
                self._db.execute(
                    "INSERT INTO task_links VALUES (?,?)", (task_id, parent_id)
                )
            if execution is not None:
                self._db.execute(
                    "INSERT INTO model_executions(task_id, execution) VALUES (?, ?)",
                    (task_id, _encoded(execution, secret)),
                )
        self._active[task_id] = (repository, secret)
        return task_id

    def repository_for(self, task_id: str) -> str:
        """执行工具时使用内存中的原始仓库名，避免误用历史中已脱敏的文本。"""
        return self._active[task_id][0]

    def saved_repository_for(self, task_id: str) -> str:
        return self._db.execute(
            "SELECT repository FROM sessions JOIN tasks ON session_id=sessions.id WHERE tasks.id=?",
            (task_id,),
        ).fetchone()[0]

    def event(
        self,
        task_id: str,
        kind: str,
        payload: dict,
        elapsed_ms: int,
        *,
        execution: dict | None = None,
        checkpoint=None,
        pause=False,
    ) -> bool:
        # Rust 返回固定字段名。若本地占位密钥恰好是 file，替换键名会破坏 files 等字段。
        _, secret = self._active.get(task_id, (None, None))
        saved = _redact(
            public_event(kind, payload), secret, redact_keys=kind != "tool_result"
        )
        # 用一条 SQL 同时检查状态并写入，防止另一连接在检查和写入之间取消任务。
        if (
            kind == "model_request"
            and execution
            and execution.get("trace", {}).get("format") == 2
        ):
            # 工具消息与结果事件同源。用调用编号引用，避免把大日志复制进每一轮请求。
            saved["messages"] = [
                {**m, "content": "[见工具结果]"} if m.get("role") == "tool" else m
                for m in saved.get("messages", [])
            ]
        encoded = evidence.encode(observation.clean(saved))
        with evidence.staged(self._db, self.path) as created, self._db:
            if kind == "write_dispatched" and payload.get("name") == "create_release":
                # 多个桌面/CLI 进程可能同时通过远端预检。登记派发时按仓库和标签互斥。
                self._db.execute("BEGIN IMMEDIATE")
                duplicate = self._db.execute(
                    """SELECT 1 FROM events e JOIN tasks t ON t.id=e.task_id
                       WHERE e.kind='write_dispatched' AND (
                           t.status IN ('running','paused') OR
                           EXISTS(SELECT 1 FROM receipt_holds WHERE task_id=t.id) OR
                           EXISTS(SELECT 1 FROM events r WHERE r.task_id=t.id AND r.kind='evidence'
                                  AND json_valid(r.payload)
                                  AND json_extract(r.payload,'$.id')=json_extract(e.payload,'$.id')
                                  AND json_extract(r.payload,'$.status')='succeeded'))
                         AND t.session_id=(SELECT session_id FROM tasks WHERE id=?)
                         AND json_valid(e.payload)
                         AND json_extract(e.payload,'$.name')='create_release'
                         AND json_extract(e.payload,'$.tag')=? LIMIT 1""",
                    (task_id, saved["tag"]),
                ).fetchone()
                if duplicate:
                    raise QueryError("该仓库的同名标签正在发布，已阻止重复提交。")
            if kind == "tool_result":
                self._db.execute("BEGIN IMMEDIATE")
                if not self._db.execute(
                    "SELECT 1 FROM tasks WHERE id=? AND status='running'", (task_id,)
                ).fetchone():
                    return False
                encoded = evidence.save(self.path, encoded, created)
            write = self._db.execute(
                """INSERT INTO events(task_id, kind, payload, elapsed_ms)
                   SELECT id, ?, ?, ? FROM tasks WHERE id = ? AND status = 'running'""",
                (
                    kind,
                    encoded,
                    elapsed_ms,
                    task_id,
                ),
            )
            if write.rowcount and kind == "tool_result":
                evidence.index(self._db, write.lastrowid, encoded)
            # 与事件一起提交调用情况，进程中断仍可回放，终态后的迟到回复不再计入。
            if write.rowcount and execution is not None:
                self._db.execute(
                    "UPDATE model_executions SET execution = ? WHERE task_id = ?",
                    (_encoded(execution, secret), task_id),
                )
            if write.rowcount:
                if checkpoint:
                    state = _redact(checkpoint, secret, redact_keys=False)
                    checkpoints.save(self._db, task_id, state, pause)
                else:
                    self._db.execute(
                        "DELETE FROM checkpoints WHERE task_id=?", (task_id,)
                    )
        if write.rowcount and pause:
            self._active.pop(task_id, None)
        return write.rowcount == 1

    def finish(
        self,
        task_id: str,
        status: str,
        detail: str,
        elapsed_ms: int | None,
        *,
        locked=False,
        paused=False,
    ) -> bool:
        """只有首次将运行中任务改为终态时返回 True，后续结果不能覆盖它。"""
        if status not in _TERMINAL:
            raise ValueError("无效的任务终态。")
        if status == "succeeded":
            detail = visible_reply(detail)
        _, secret = self._active.get(task_id, (None, None))
        with self._db:
            # 所有终态都需在同一写事务内核对回执。迟到回复不能改写任何关联记录。
            if not locked:
                self._db.execute("BEGIN IMMEDIATE")
            source = "paused" if paused else "running"
            if not self._db.execute(
                "SELECT 1 FROM tasks WHERE id=? AND status=?", (task_id, source)
            ).fetchone():
                self._active.pop(task_id, None)
                return False
            saved = self._db.execute(
                "SELECT execution FROM model_executions WHERE task_id=?", (task_id,)
            ).fetchone()
            if saved:
                execution = json.loads(saved[0])
                if "trace" in execution:
                    terminal(execution, status, elapsed_ms)
                    self._db.execute(
                        "UPDATE model_executions SET execution=? WHERE task_id=?",
                        (json.dumps(execution, ensure_ascii=False), task_id),
                    )
            detail = recovery.terminal_detail(self._db, task_id, status, detail)
            write = self._db.execute(
                """UPDATE tasks SET status = ?, detail = ?, elapsed_ms = ?
                   WHERE id = ? AND status = ?""",
                (status, _redact(detail, secret), elapsed_ms, task_id, source),
            )
            if write.rowcount:
                self._db.execute("DELETE FROM checkpoints WHERE task_id=?", (task_id,))
                self._db.execute("DELETE FROM task_owners WHERE task_id=?", (task_id,))
                # 与终态一次提交。恢复进程也只使用已脱敏内容，已删除的会话不复活。
                self._db.execute(
                    """INSERT INTO chat_turns(thread_id,prompt,answer,task_id,created_at)
                       SELECT p.thread_id,p.prompt,t.detail,t.id,t.started_at
                       FROM pending_turns p JOIN tasks t ON t.id=p.task_id
                       JOIN chat_threads h ON h.id=p.thread_id
                       WHERE t.id=? AND NOT h.deleted""",
                    (task_id,),
                )
                self._db.execute(
                    "DELETE FROM pending_turns WHERE task_id=?", (task_id,)
                )
        self._active.pop(task_id, None)
        return write.rowcount == 1

    def reconcile(self, task_id):
        """只核对本机服务已提交的记录，不接收客户端提供的回执或成功标记。"""
        from . import notifications

        task = self.get(task_id)
        if not task or not task.get("needs_receipt"):
            return task
        actions = [
            e["payload"] for e in task["events"] if e["kind"] == "write_dispatched"
        ]
        # 发布和通知各有独立操作 ID。只补核缺失的那一条，事务中再次核验整条链。
        completed = {
            e["payload"].get("id")
            for e in task["events"]
            if e["kind"] == "evidence" and e["payload"].get("type") == "receipt"
        }
        actions = [a for a in actions if a.get("id") not in completed]
        if len(actions) != 1 or actions[0].get("name") not in (
            "send_message",
            "create_reminder",
        ):
            raise QueryError("请按操作 ID 在来源服务中人工核对，禁止重复执行。")
        audit = actions[0]
        with notifications.store(self.path) as store:
            row = store.execute(
                "SELECT * FROM messages WHERE operation=?", (audit["id"],)
            ).fetchone()
            if (
                not row
                or row["source_task"] != task_id
                or row["repository"] != task["repository"]
                or row["target_id"] != audit["target"]
            ):
                raise QueryError("没有匹配的投递记录，请人工核对。")
            if audit["name"] == "send_message":
                if (
                    audit.get("message_digest") != notifications.message_digest(row)
                    or row["trigger_at"]
                ):
                    raise QueryError("通知内容与原操作不符。")
            elif audit.get("digest") != notifications.digest(row):
                raise QueryError("提醒与原操作不符。")
            receipt = dict(
                audit,
                type="receipt",
                status="succeeded",
                message_id=row["id"],
                delivery=row["state"],
                service_receipt=row["receipt"],
            )
            if not notifications.valid_receipt(receipt, audit):
                raise QueryError("尚无可验证的回执，请核对通知中心，禁止重发。")
        with self._db as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute(
                "DELETE FROM receipt_holds WHERE task_id=?", (task_id,)
            ).rowcount:
                db.execute(
                    "INSERT INTO events(task_id,kind,payload,elapsed_ms) VALUES (?,'evidence',?,0)",
                    (task_id, json.dumps(receipt)),
                )
                if recovery.needs_receipt(db, task_id):
                    raise QueryError("回执与任务不一致，仍需人工核对。")
                db.execute(
                    "INSERT INTO events(task_id,kind,payload,elapsed_ms) VALUES (?,'reconciled',?,0)",
                    (
                        task_id,
                        json.dumps(
                            {"id": audit["id"], "delivery": receipt["delivery"]}
                        ),
                    ),
                )
                trace = task.get("trace", {})
                if trace.get("format") == 2:
                    for kind in ("evidence", "reconciled"):
                        index = trace["event_count"]
                        orchestration.event(
                            trace,
                            kind,
                            task.get("elapsed_ms"),
                            node="reconcile",
                            round=trace["events"][-1]["round"],
                            tool=audit["name"],
                            operation_id=audit["id"],
                            event_index=index,
                            status=receipt["delivery"],
                            remaining=trace["remaining"],
                            attempt=trace["events"][-1]["attempt"],
                        )
                        trace["event_count"] += 1
                    db.execute(
                        "UPDATE model_executions SET execution=? WHERE task_id=?",
                        (
                            _encoded({**task["execution"], "trace": trace}, None),
                            task_id,
                        ),
                    )
        return self.get(task_id)

    def archive(self, filters):
        """一个 SQLite 快照内筛选、汇总和翻页。列表不读取结果正文或外置证据。"""
        from .audit import ordered

        page = max(1, int(filters.get("page", 1)))
        size = 50
        keyword = filters.get("keyword", "").strip().casefold()
        start, end = (filters.get(k) for k in ("start", "end"))
        repository = filters.get("repository", "").strip().casefold()
        rows = self._db.execute(
            """SELECT t.id, repository, question, started_at, status, elapsed_ms,
                      l.parent_id, e.execution, h.task_id IS NOT NULL AS needs_receipt,
                      (SELECT count(*) FROM events WHERE task_id=t.id) AS stored,
                      (SELECT kind FROM events WHERE task_id=t.id ORDER BY id DESC LIMIT 1) AS last_event,
                      EXISTS(SELECT 1 FROM events WHERE task_id=t.id AND kind='tool_result') AS has_result
               FROM tasks t JOIN sessions s ON s.id=t.session_id
               LEFT JOIN model_executions e ON e.task_id=t.id
               LEFT JOIN task_links l ON l.task_id=t.id
               LEFT JOIN receipt_holds h ON h.task_id=t.id
               WHERE (?='' OR t.status=?) AND (?=0 OR h.task_id IS NOT NULL)
               ORDER BY t.started_at DESC, t.id DESC""",
            (
                filters.get("status", ""),
                filters.get("status", ""),
                bool(filters.get("receipt")),
            ),
        )
        matches = []
        known = dispatches = succeeded = 0
        for row in rows:
            if repository and row["repository"].casefold() != repository:
                continue
            if (
                keyword
                and keyword not in row["id"].casefold()
                and keyword not in row["question"].casefold()
            ):
                continue
            if start is not None or end is not None:
                stamp = datetime.fromisoformat(row["started_at"]).timestamp() * 1000
                if (start is not None and stamp < start) or (
                    end is not None and stamp >= end
                ):
                    continue
            data = dict(row)
            execution = data.pop("execution")
            stored = data.pop("stored")
            data.update(detail="", execution=None)
            item = _task(data)
            succeeded += int(item["status"] == "succeeded")
            matches.append(item)
            try:
                trace = json.loads(execution)["trace"]
                if (
                    trace.get("format") != 2
                    or trace["task_id"] != item["id"]
                    or trace["event_count"] != stored
                ):
                    continue
                events = ordered(trace)
                terminals = [e["status"] for e in events if e["kind"] == "terminal"]
                if not events or (
                    terminals != [item["status"]]
                    and item["status"] not in ("paused", "running", "interrupted")
                ):
                    continue
                ids = [
                    e["attempt_id"]
                    for e in events
                    if e["kind"] in ("tool_request", "write_dispatched")
                ]
                if len(set(ids)) != len(ids):
                    continue
            except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
                continue
            known += 1
            item["dispatches"] = len(ids)
            dispatches += len(ids)
        page = min(page, max(1, (len(matches) + size - 1) // size))
        return {
            "records": matches[(page - 1) * size : page * size],
            "page": page,
            "total": len(matches),
            "succeeded": succeeded,
            "known": known,
            "dispatches": dispatches,
        }

    def recent(self, limit: int = 20) -> list[dict]:
        rows = self._db.execute(_TASKS + " ORDER BY tasks.rowid DESC LIMIT ?", (limit,))
        return [_task(row) for row in rows]

    def append_turn(
        self,
        thread_id: str,
        prompt: str,
        answer: str,
        task_id=None,
        *,
        secret=None,
        execution: dict | None = None,
        target: dict | None = None,
    ):
        if secret is None:
            secret = os.getenv("LLM_API_KEY")
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            repo = (
                self.get(task_id)["repository"]
                if task_id
                else target["repository"] if target else None
            )
            threads.check_thread(self._db, thread_id, repo)
            if target:
                threads.bind(self._db, thread_id, _redact(repo, secret))
            turn = self._db.execute(
                """INSERT INTO chat_turns(thread_id,prompt,answer,task_id,created_at)
                   VALUES (?,?,?,?,?)""",
                (
                    thread_id,
                    _redact(prompt, secret),
                    _redact(visible_reply(answer), secret),
                    task_id,
                    datetime.now(UTC).isoformat(),
                ),
            )
            if target:
                self._db.execute(
                    "INSERT INTO turn_objects VALUES (?,?)",
                    (turn.lastrowid, _encoded(target, secret)),
                )
            if execution is not None:
                self._db.execute(
                    "INSERT INTO model_executions(turn_id, execution) VALUES (?, ?)",
                    (turn.lastrowid, _encoded(execution, secret)),
                )

    def record_chat_failure(self, thread_id: str, execution: dict, *, secret: str):
        # 失败的请求保留用量，既不生成虚假的成功轮次，也不把错误作为追问上下文。
        # 与删除操作串行化，避免其他窗口已删除会话后迟到的失败用量再次入库。
        with self._db:
            self._db.execute(
                """INSERT INTO model_executions(failed_thread_id, execution)
                   SELECT ?, ? WHERE NOT EXISTS (
                       SELECT 1 FROM chat_threads WHERE id=? AND deleted
                   )""",
                (_redact(thread_id, secret), _encoded(execution, secret), thread_id),
            )

    def threads(self, keyword="") -> list[dict]:
        return threads.summaries(self._db, keyword)

    def manage_data(self, request):
        from .local_data import manage

        return manage(self._db, self.path, request)

    def change_thread(self, identifier, operation, value=None):
        return threads.change(self._db, identifier, operation, value)

    def chat_context(self, identifier, target):
        # 在同一读取快照内检查绑定并加载轮次，避免另一窗口插入未经检查的上下文。
        with self._db:
            self._db.execute("BEGIN")
            threads.check_thread(
                self._db, identifier, target["repository"] if target else None
            )
            return self.conversation(identifier, 12)

    def conversation(self, thread_id: str, limit: int = -1) -> list[dict]:
        # 倒序取最近若干轮，再按对话顺序交给模型。界面回看时默认读取全部记录。
        rows = self._db.execute(
            """SELECT prompt, answer, t.task_id, execution,o.snapshot FROM chat_turns t
               LEFT JOIN model_executions e ON e.turn_id = t.id
               LEFT JOIN turn_objects o ON o.turn_id=t.id
               WHERE thread_id = ? ORDER BY t.id DESC LIMIT ?""",
            (thread_id, limit),
        )
        result = [
            {
                "prompt": prompt,
                "answer": visible_reply(answer),
                "task": self.get(task_id) if task_id else None,
                **({"target": json.loads(snapshot)} if snapshot else {}),
                **({"execution": json.loads(execution)} if execution else {}),
            }
            for prompt, answer, task_id, execution, snapshot in reversed(
                rows.fetchall()
            )
        ]

        if limit < 0:
            for task_id, prompt in self._db.execute(
                """SELECT p.task_id,p.prompt FROM pending_turns p
                JOIN tasks t ON t.id=p.task_id WHERE p.thread_id=? AND t.status='paused' ORDER BY t.rowid""",
                (thread_id,),
            ):
                task = self.get(task_id)
                result.append(
                    {"prompt": prompt, "answer": task["detail"], "task": task}
                )
        return result

    def get(self, task_id: str) -> dict | None:
        row = self._db.execute(_TASKS + " WHERE tasks.id = ?", (task_id,)).fetchone()
        if row is None:
            return None
        events = self._db.execute(
            "SELECT kind, payload, elapsed_ms FROM events WHERE task_id = ? ORDER BY id",
            (task_id,),
        )
        problems = []

        def decode(kind, payload, seq):
            data = json.loads(payload)
            if kind == "tool_result":
                try:
                    return evidence.resolve(self.path, data)
                except evidence.EvidenceError as error:
                    problems.append({"event": seq, "error": str(error)})
                    return {"unavailable": True}
            return public_event(kind, data)

        task = {
            **_task(row),
            "events": [
                {
                    "kind": kind,
                    "payload": decode(kind, payload, seq),
                    "elapsed_ms": elapsed,
                }
                for seq, (kind, payload, elapsed) in enumerate(events, 1)
            ],
        }
        if problems:
            task.update(invalidEvidence=True, evidenceErrors=problems)
        # 核验结果仅随本次读取返回，不能将历史中自带的标志当作可信来源。
        if task["status"] == "paused":
            state = checkpoints.load(self._db, task_id)
            if state and not problems:
                task["resume"] = checkpoints.public(state)
        steps = task["events"]
        if (
            steps
            and steps[0]["kind"] == "validated"
            and isinstance(steps[0]["payload"], dict)
            and (
                "target" in steps[0]["payload"]
                or steps[0]["payload"].get("ci") is True
                or steps[0]["payload"].get("deps") is True
            )
        ):
            target = steps[0]["payload"].get("target")
            try:
                history_results(
                    task["repository"],
                    task["question"],
                    ((step["kind"], step["payload"]) for step in steps),
                    status=task["status"],
                )
            except (ValueError, KeyError, TypeError):
                task["invalidEvidence"] = True
            else:
                if target:
                    task["target"] = target
        if task.get("trace", {}).get("format") == 2:
            from .audit import report

            try:
                totals = report(task)
                totals.pop("tree", None)
                task["audit"] = totals
            except (
                KeyError,
                IndexError,
                ValueError,
                TypeError,
                AttributeError,
                RecursionError,
            ) as exc:
                task.pop("resume", None)
                task["invalidEvidence"] = True
                task["audit"] = {
                    "available": False,
                    "reason": (
                        str(exc)
                        if type(exc) is ValueError
                        else "执行记录不完整，无法可靠复算"
                    ),
                }
        return task

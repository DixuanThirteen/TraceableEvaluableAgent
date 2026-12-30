"""从用户选择的只读历史库合并记录。只复制已知列，不执行来源库的建表语句。"""

import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from . import evidence
from .recovery import restore_holds
from .replies import public_event
from .storage import VERSION, StorageError, check_tables, readonly
from .threads import ThreadError, check_thread
from .validation import history_results


def _ids(db, query):
    return {row[0] for row in db.execute(query)}


def _source_row(cursor, values):
    # 应用表不使用 BLOB。SQLite 允许在 TEXT 列存放字节，桌面协议无法序列化。
    if any(isinstance(value, bytes) for value in values):
        raise StorageError("来源库包含无法读取的二进制字段，导入已取消。")
    return values


def _threads(db, tables):
    ids = (
        _ids(db, "SELECT DISTINCT thread_id FROM chat_turns")
        if "chat_turns" in tables
        else set()
    )
    if "chat_threads" in tables:
        ids.update(_ids(db, "SELECT id FROM chat_threads"))
    if "model_executions" in tables:
        ids.update(
            _ids(
                db,
                "SELECT failed_thread_id FROM model_executions WHERE failed_thread_id IS NOT NULL",
            )
        )
    return ids


def _conflicts(db, src, tables, policy):
    threads = _threads(src, tables)
    # 删除标记与仅有失败用量的编号也参与冲突保护。提示数量与侧栏可见会话一致。
    visible = (
        _ids(src, "SELECT DISTINCT thread_id FROM chat_turns")
        if "chat_turns" in tables
        else set()
    )
    if "chat_threads" in tables:
        deleted = _ids(src, "SELECT id FROM chat_threads WHERE deleted")
        if visible & deleted:
            raise StorageError("来源库已删除的会话仍有关联消息，导入已取消。")
        visible.update(_ids(src, "SELECT id FROM chat_threads WHERE NOT deleted"))
    tasks = _ids(src, "SELECT id FROM tasks")
    if any(
        not isinstance(k, str) or not k.strip() or len(k) > 128 for k in threads | tasks
    ):
        raise StorageError("来源库包含无效编号。")
    blocked_threads = threads & _threads(
        db, {"chat_turns", "chat_threads", "model_executions"}
    )
    blocked_tasks = tasks & _ids(db, "SELECT id FROM tasks")
    if policy == "abort" and (blocked_tasks or blocked_threads):
        raise StorageError("存在重复的会话或任务，已取消整次导入。")
    if blocked_threads or blocked_tasks:
        # 跳过整个关联组，不能把新轮次接到本地同名任务或丢失重查来源。
        edges = defaultdict(set)
        if "chat_turns" in tables:
            for thread, task in src.execute(
                "SELECT thread_id,task_id FROM chat_turns WHERE task_id IS NOT NULL"
            ):
                edges[("thread", thread)].add(("task", task))
                edges[("task", task)].add(("thread", thread))
        if "task_links" in tables:
            for task, parent in src.execute("SELECT task_id,parent_id FROM task_links"):
                edges[("task", task)].add(("task", parent))
                edges[("task", parent)].add(("task", task))
        pending = [("thread", t) for t in blocked_threads] + [
            ("task", t) for t in blocked_tasks
        ]
        while pending:
            for kind, key in edges[pending.pop()]:
                group = blocked_tasks if kind == "task" else blocked_threads
                if key not in group:
                    group.add(key)
                    pending.append((kind, key))
    return (
        threads - blocked_threads,
        tasks - blocked_tasks,
        len(visible & blocked_threads) + len(blocked_tasks),
        len(visible - blocked_threads),
    )


def _object(value, *, execution=False, event=None):
    data = json.loads(value) if isinstance(value, str) else None
    if not isinstance(data, dict):
        raise StorageError("来源库包含无效的历史数据。")
    # 先校验原始值，避免清洗时把非法数值替换成正常文本而漏报。
    encoded = json.dumps(data, ensure_ascii=False, allow_nan=False)
    encoded.encode("utf-8")
    if execution:
        calls = data.get("calls")
        if not isinstance(calls, list) or not all(
            isinstance(call, dict) for call in calls
        ):
            raise StorageError("来源库的模型调用记录无效。")
    if event is not None:
        if not isinstance(event, str) or not event:
            raise StorageError("来源库的事件类型无效。")
        if event == "model_request" and "messages" in data:
            messages = data["messages"]
            if not isinstance(messages, list) or not all(
                isinstance(message, dict) for message in messages
            ):
                raise StorageError("来源库的模型请求消息格式无效，导入已取消。")
        # 在事务内走一次与回放相同的清洗路径，旧库的隐藏推理字段也不再复制。
        cleaned = public_event(event, data)
        if cleaned != data:
            return json.dumps(cleaned, ensure_ascii=False, allow_nan=False)
    return encoded


def _copy(db, src, tables, policy, path, candidate, staged_files):
    threads, tasks, skipped, visible_count = _conflicts(db, src, tables, policy)
    repositories = dict(src.execute("SELECT id,repository FROM sessions"))
    for key, session, question, started, status, detail, elapsed in src.execute(
        "SELECT id,session_id,question,started_at,status,detail,elapsed_ms FROM tasks ORDER BY rowid"
    ):
        if key not in tasks:
            continue
        repo = repositories[session]
        db.execute("INSERT OR IGNORE INTO sessions(repository) VALUES (?)", (repo,))
        db.execute(
            """INSERT INTO tasks(id,session_id,owner_pid,question,started_at,status,detail,elapsed_ms)
            VALUES (?,(SELECT id FROM sessions WHERE repository=?),0,?,?,?,?,?)""",
            (key, repo, question, started, status, detail, elapsed),
        )
    dispatched = set()
    with_results = set()
    for key, kind, payload, elapsed in src.execute(
        "SELECT task_id,kind,payload,elapsed_ms FROM events ORDER BY id"
    ):
        if key in tasks:
            if kind == "write_dispatched":
                dispatched.add(key)
            elif kind == "tool_result":
                with_results.add(key)
            encoded = _object(payload, event=kind)
            if kind == "tool_result":
                data = evidence.resolve(candidate, json.loads(encoded))
                encoded = evidence.save(path, evidence.encode(data), staged_files)
            write = db.execute(
                "INSERT INTO events(task_id,kind,payload,elapsed_ms) VALUES (?,?,?,?)",
                (key, kind, encoded, elapsed),
            )
            if kind == "tool_result":
                evidence.index(db, write.lastrowid, encoded)
    # 按目标库实际关联的仓库复核。任一记录失败，外层写事务整体回滚。
    for key in with_results:
        repo, question, status = db.execute(
            """SELECT repository,question,status FROM tasks t JOIN sessions s
               ON t.session_id=s.id WHERE t.id=?""",
            (key,),
        ).fetchone()
        events = db.execute(
            """SELECT kind,payload FROM events WHERE task_id=?
                         AND kind IN ('validated','tool_request','tool_result','read_retry') ORDER BY id""",
            (key,),
        )
        try:
            history_results(
                repo,
                question,
                (
                    (
                        kind,
                        (
                            evidence.resolve(path, json.loads(payload))
                            if kind == "tool_result"
                            else json.loads(payload)
                        ),
                    )
                    for kind, payload in events
                ),
                status=status,
            )
        except ValueError as error:
            raise StorageError(
                "来源库的仓库证据与原任务不符或格式损坏，已取消导入。"
            ) from error
    if "task_links" in tables:
        for key, parent in src.execute("SELECT task_id,parent_id FROM task_links"):
            if key in tasks and parent in tasks:
                db.execute("INSERT INTO task_links VALUES (?,?)", (key, parent))
    for table in ("experiment_tasks", "receipt_holds"):
        if table in tables:
            for (key,) in src.execute(f"SELECT task_id FROM {table}"):
                if key in tasks:
                    db.execute(f"INSERT INTO {table} VALUES (?)", (key,))
    restore_holds(db, dispatched)
    if "chat_threads" in tables:
        for row in src.execute(
            "SELECT id,repository,title,pinned,archived,created_at,deleted FROM chat_threads"
        ):
            if row[0] in threads:
                db.execute(
                    "INSERT INTO chat_threads VALUES (?,?,?,?,?,?,?)", tuple(row)
                )
    turns = {}
    if "chat_turns" in tables:
        for old, thread, prompt, answer, task, created in src.execute(
            "SELECT id,thread_id,prompt,answer,task_id,created_at FROM chat_turns ORDER BY id"
        ):
            if thread in threads:
                if task is not None and task not in tasks:
                    raise StorageError("来源会话缺少关联任务。")
                turns[old] = db.execute(
                    """INSERT INTO chat_turns(thread_id,prompt,answer,task_id,created_at)
                    VALUES (?,?,?,?,?)""",
                    (thread, prompt, answer, task, created),
                ).lastrowid
    if "turn_objects" in tables:
        snapshot_threads = set()
        for old, snapshot, thread_id in src.execute(
            """SELECT o.turn_id,o.snapshot,c.thread_id FROM turn_objects o
               JOIN chat_turns c ON c.id=o.turn_id"""
        ):
            if old in turns:
                snapshot_threads.add(thread_id)
                db.execute(
                    "INSERT INTO turn_objects VALUES (?,?)",
                    (turns[old], _object(snapshot)),
                )
        for thread in snapshot_threads:
            try:
                check_thread(db, thread)
            except ThreadError as error:
                raise StorageError(
                    "来源库的对象快照与会话仓库不符，已取消导入。"
                ) from error
    if "model_executions" in tables:
        for task, old, failed, recorded, execution in src.execute(
            "SELECT task_id,turn_id,failed_thread_id,recorded_at,execution FROM model_executions"
        ):
            if task in tasks or old in turns or failed in threads:
                db.execute(
                    """INSERT INTO model_executions(task_id,turn_id,failed_thread_id,recorded_at,execution)
                              VALUES (?,?,?,?,?)""",
                    (
                        task,
                        turns.get(old),
                        failed,
                        recorded,
                        _object(execution, execution=True),
                    ),
                )
    return {"threads": visible_count, "tasks": len(tasks), "skipped": skipped}


def merge(db, path, source, policy):
    if policy not in ("abort", "skip") or not isinstance(source, str) or not source:
        raise StorageError("请选择历史库和冲突处理方式。")
    candidate = Path(source)
    try:
        if (
            not candidate.is_absolute()
            or candidate.drive.startswith("\\\\")
            or candidate.suffix.lower() not in (".sqlite3", ".sqlite", ".db")
            or not candidate.is_file()
            or candidate.samefile(path)
        ):
            raise StorageError("请选择其他本地历史库文件。")
        with closing(readonly(candidate)) as src:
            src.row_factory = _source_row
            version = src.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1, 2, 3, VERSION):
                raise StorageError("来源历史库版本不兼容。")
            tables = check_tables(src, version=version)
            if (
                "pending_turns" in tables
                and src.execute("SELECT 1 FROM pending_turns").fetchone()
            ):
                raise StorageError("来源库存在尚未恢复的会话，请先打开来源应用。")
            if (
                src.execute("PRAGMA quick_check").fetchone()[0] != "ok"
                or src.execute("PRAGMA foreign_key_check").fetchone()
            ):
                raise StorageError("来源库完整性校验未通过。")
            if src.execute(
                """SELECT 1 FROM tasks WHERE status NOT IN
                ('succeeded','failed','cancelled','timeout','interrupted') OR status IS NULL"""
            ).fetchone():
                raise StorageError(
                    "来源库有未结束或未知状态的任务，请先在来源应用中完成恢复。"
                )
            with evidence.staged(db, path) as created, db:
                db.execute("BEGIN IMMEDIATE")
                return _copy(db, src, tables, policy, path, candidate, created)
    except StorageError:
        raise
    except (
        OSError,
        sqlite3.Error,
        ValueError,
        TypeError,
        KeyError,
        RecursionError,
    ) as exc:
        raise StorageError("无法导入，请检查来源文件的格式与完整性。") from exc

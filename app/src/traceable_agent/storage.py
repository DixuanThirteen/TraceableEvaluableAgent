"""历史库版本、原子迁移和只读快照。"""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from .recovery import restore_holds

VERSION = 4
SCHEMA = """
CREATE TABLE IF NOT EXISTS evidence_files (
    event_id INTEGER PRIMARY KEY REFERENCES events(id) ON DELETE CASCADE,
    digest TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS evidence_digest ON evidence_files(digest);
CREATE INDEX IF NOT EXISTS task_event_order ON events(task_id,id);

CREATE TABLE IF NOT EXISTS checkpoints (
    task_id TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    deadline REAL NOT NULL,
    payload TEXT NOT NULL,
    digest TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS task_owners (
    task_id TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
    birth_us INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS pending_turns (
    task_id TEXT PRIMARY KEY REFERENCES tasks(id),
    thread_id TEXT NOT NULL REFERENCES chat_threads(id),
    prompt TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS experiment_tasks (
    task_id TEXT PRIMARY KEY REFERENCES tasks(id)
);
CREATE TABLE IF NOT EXISTS receipt_holds (
    task_id TEXT PRIMARY KEY REFERENCES tasks(id)
);
CREATE TABLE IF NOT EXISTS retention (
    category TEXT PRIMARY KEY,
    days INTEGER NOT NULL
);
"""


class StorageError(ValueError):
    """只向桌面返回固定的错误信息。"""


def readonly(path: Path):
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA query_only=ON")
    db.execute("BEGIN")
    return db


def snapshot(path: Path, *, migration=False):
    folder = path.parent / ("backups" if migration else "exports")
    if folder.is_symlink() or folder.is_junction():
        raise StorageError("备份或导出目录不能是链接。")
    folder.mkdir(exist_ok=True)
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    with closing(readonly(path)) as source:
        version = source.execute("PRAGMA user_version").fetchone()[0]
        target = (
            folder / f"{path.stem}-v{version}-{timestamp}-{uuid4().hex[:8]}.sqlite3"
        )
        if migration:
            # 写锁由迁移连接持有。用另一个只读连接复制，包含 WAL 中已提交的内容。
            target.touch(exist_ok=False)
            with closing(sqlite3.connect(target)) as copy:
                source.backup(copy)
        else:
            check_tables(source)
            # 不导出空闲页中的已删除记录。
            source.rollback()
            source.execute("PRAGMA query_only=OFF")
            partial = target.with_suffix(".partial")
            source.execute("VACUUM INTO ?", (str(partial),))
            try:
                with closing(readonly(partial)) as exported:
                    if exported.execute(
                        "SELECT 1 FROM tasks WHERE status='running'"
                    ).fetchone():
                        raise StorageError("请等待运行中的任务结束后导出。")
                # 导出只用于回放，不复制可领取的检查点。
                with closing(sqlite3.connect(partial)) as copy, copy:
                    copy.execute(
                        "UPDATE tasks SET status='interrupted',detail='导出时任务暂停，仅供回看。' WHERE status='paused'"
                    )
                    copy.execute("DELETE FROM checkpoints")
                    copy.execute("DELETE FROM pending_turns")
                    from .evidence import inline_copy

                    inline_copy(copy, path)
                    copy.commit()
                    copy.execute("VACUUM")
                partial.rename(target)
            finally:
                partial.unlink(missing_ok=True)
        with closing(readonly(target)) as check:
            if check.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise StorageError("数据库副本校验失败。")
    return str(target)


def check_tables(db, *, version=VERSION):
    tables = set()
    for row in db.execute("PRAGMA table_list"):
        if row[0] == "main" and not row[1].startswith("sqlite_"):
            if row[2] != "table":
                raise StorageError("历史库包含不支持的对象。")
            tables.add(row[1])
    if db.execute("SELECT 1 FROM sqlite_schema WHERE type='trigger'").fetchone():
        raise StorageError("历史库包含不支持的触发器。")
    base = {"sessions", "tasks", "events"}
    known = base | {
        "chat_turns",
        "chat_threads",
        "turn_objects",
        "task_links",
        "model_executions",
        "experiment_tasks",
        "pending_turns",
        "retention",
        "receipt_holds",
    }
    required = base if version == 0 else known
    if version >= 2:
        required = known | {"task_owners"}
    if version >= 3:
        required = required | {"checkpoints"}
    if version == VERSION:
        required = required | {"evidence_files"}
    if not required <= tables or not tables <= known | {
        "task_owners",
        "checkpoints",
        "evidence_files",
    }:
        raise StorageError("历史库结构不完整。")
    return tables


def _restore_terminal_holds(db):
    # 同一库版本也可能含有旧逻辑误配的回执。用部分索引避免每次启动全表扫描。
    db.execute(
        "CREATE INDEX IF NOT EXISTS dispatched_tasks ON events(task_id) WHERE kind='write_dispatched'"
    )
    rows = db.execute(
        """SELECT DISTINCT events.task_id FROM events JOIN tasks ON tasks.id=events.task_id
           WHERE kind='write_dispatched' AND status!='running'
           AND NOT EXISTS(SELECT 1 FROM receipt_holds WHERE task_id=tasks.id)"""
    ).fetchall()
    restore_holds(db, (row[0] for row in rows))


def initialize(db, path, schema):
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA trusted_schema=OFF")
    if db.execute("PRAGMA user_version").fetchone()[0] == VERSION:
        with db:
            _restore_terminal_holds(db)
        return
    with db:
        db.execute("BEGIN IMMEDIATE")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version == VERSION:
            return
        if version not in (0, 1, 2, 3):
            raise StorageError("历史库版本不兼容，请使用对应版本的应用。")
        if db.execute("SELECT 1 FROM sqlite_schema").fetchone():
            check_tables(db, version=version)
            snapshot(path, migration=True)
        # executescript 会隐式提交。建表、兼容性检查和版本号须共享一个事务。
        for statement in (schema + SCHEMA).split(";"):
            if statement.strip():
                db.execute(statement)
        db.execute(
            "SELECT id, session_id, owner_pid, question, started_at, status, detail, elapsed_ms FROM tasks LIMIT 0"
        )
        db.execute("SELECT id,task_id,kind,payload,elapsed_ms FROM events LIMIT 0")
        db.execute("SELECT id,repository FROM sessions LIMIT 0")
        db.execute(
            "SELECT id,thread_id,prompt,answer,task_id,created_at FROM chat_turns LIMIT 0"
        )
        db.execute(
            "SELECT task_id,turn_id,failed_thread_id,recorded_at,execution FROM model_executions LIMIT 0"
        )
        db.execute(
            "SELECT id,repository,title,pinned,archived,created_at,deleted FROM chat_threads LIMIT 0"
        )
        db.execute("SELECT turn_id,snapshot FROM turn_objects LIMIT 0")
        db.execute("SELECT task_id,parent_id FROM task_links LIMIT 0")
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise StorageError("旧历史库存在缺失的关联记录，迁移已取消。")
        db.execute("SELECT task_id,birth_us FROM task_owners LIMIT 0")
        db.execute(
            "SELECT task_id,version,deadline,payload,digest FROM checkpoints LIMIT 0"
        )
        _restore_terminal_holds(db)
        db.execute(f"PRAGMA user_version={VERSION}")

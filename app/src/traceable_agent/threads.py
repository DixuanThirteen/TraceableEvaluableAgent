"""会话元数据与旧版聊天轮次分开存放，读取旧会话时从任务推断仓库。"""

import sqlite3
from datetime import UTC, datetime

from .validation import validate_repository

SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_threads (
    id TEXT PRIMARY KEY,
    repository TEXT COLLATE NOCASE,
    title TEXT,
    pinned INTEGER NOT NULL DEFAULT 0,
    archived INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    deleted INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS turn_objects (
    turn_id INTEGER PRIMARY KEY REFERENCES chat_turns(id) ON DELETE CASCADE,
    snapshot TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS task_links (
    task_id TEXT PRIMARY KEY REFERENCES tasks(id),
    parent_id TEXT NOT NULL REFERENCES tasks(id)
);
"""


class ThreadError(ValueError):
    """只包含可以直接展示给用户的固定提示。"""


def repositories(db: sqlite3.Connection, identifier: str) -> list[str]:
    rows = db.execute(
        """SELECT repository FROM chat_threads WHERE id=? AND repository IS NOT NULL
           UNION SELECT s.repository FROM chat_turns c JOIN tasks t ON t.id=c.task_id
               JOIN sessions s ON s.id=t.session_id WHERE c.thread_id=?""",
        (identifier, identifier),
    )
    return [r[0] for r in rows]


def check_snapshots(db, identifier, bound):
    # 快照不能自行决定仓库。核对整段会话，包括已移出模型上下文的早期轮次。
    rows = db.execute(
        """SELECT DISTINCT CASE WHEN json_valid(o.snapshot)
                  THEN json_extract(o.snapshot,'$.repository') END
           FROM chat_turns c JOIN turn_objects o ON o.turn_id=c.id WHERE c.thread_id=?""",
        (identifier,),
    )
    for (name,) in rows:
        if not bound or not isinstance(name, str) or name.lower() != bound.lower():
            raise ThreadError("历史对象与会话绑定的仓库不符，仅可回看。请新建聊天。")


def check_thread(db, identifier, repository=None):
    if (
        not isinstance(identifier, str)
        or not identifier.strip()
        or len(identifier) > 128
    ):
        raise ThreadError("会话编号无效。")
    if db.execute(
        "SELECT 1 FROM chat_threads WHERE id=? AND deleted", (identifier,)
    ).fetchone():
        raise ThreadError("会话已删除，请新建聊天。")
    repos = repositories(db, identifier)
    if len(repos) > 1:
        raise ThreadError("旧会话涉及多个仓库，仅可回看。请新建聊天。")
    check_snapshots(db, identifier, repos[0] if repos else None)
    if repository and repos and repos[0].lower() != repository.lower():
        raise ThreadError("会话已绑定其他仓库，请新建聊天。")
    return repos[0] if repos else None


def bind(db, identifier, repository):
    validate_repository(repository)
    # 调用方持有写事务，防止两个窗口同时把无仓库的会话绑定到不同仓库。
    check_thread(db, identifier, repository)
    db.execute(
        """INSERT INTO chat_threads(id,repository,created_at) VALUES (?,?,?)
           ON CONFLICT(id) DO UPDATE SET repository=excluded.repository""",
        (identifier, repository, datetime.now(UTC).isoformat()),
    )


def change(db, identifier, operation, value=None):
    if (
        not isinstance(identifier, str)
        or not identifier.strip()
        or len(identifier) > 128
    ):
        raise ThreadError("会话编号无效。")
    with db:
        db.execute("BEGIN IMMEDIATE")
        if operation == "bind":
            bind(db, identifier, value)
            return True
        if not db.execute(
            """SELECT 1 FROM chat_threads WHERE id=? AND NOT deleted
               UNION ALL SELECT 1 FROM chat_turns WHERE thread_id=? LIMIT 1""",
            (identifier, identifier),
        ).fetchone():
            raise ThreadError("会话已不存在，请刷新列表。")
        db.execute(
            "INSERT OR IGNORE INTO chat_threads(id,created_at) VALUES (?,?)",
            (identifier, datetime.now(UTC).isoformat()),
        )
        if operation == "rename":
            if (
                not isinstance(value, str)
                or not 1 <= len(value.strip()) <= 80
                or not value.strip().isprintable()
            ):
                raise ThreadError("请输入 1 到 80 个可显示的字符。")
            db.execute(
                "UPDATE chat_threads SET title=? WHERE id=?",
                (value.strip(), identifier),
            )
        elif operation in ("pinned", "archived") and type(value) is bool:
            db.execute(
                f"UPDATE chat_threads SET {operation}=? WHERE id=?", (value, identifier)
            )
        elif operation == "delete" and value is True:
            # PR 任务、事件和任务级用量独立保留。墓碑阻止其他窗口的迟到回复复活会话。
            db.execute(
                """DELETE FROM model_executions WHERE failed_thread_id=? OR
                turn_id IN (SELECT id FROM chat_turns WHERE thread_id=?)""",
                (identifier, identifier),
            )
            db.execute("DELETE FROM chat_turns WHERE thread_id=?", (identifier,))
            db.execute(
                """UPDATE chat_threads SET title=NULL, repository=NULL,
                pinned=0,archived=0,deleted=1 WHERE id=?""",
                (identifier,),
            )
        else:
            raise ThreadError("会话操作无效或尚未确认删除。")
    return True


def summaries(db, keyword=""):
    # 匹配正文只返回标志，不把所有答案和证据加载进 WebView。
    rows = db.execute(
        """WITH grouped AS (
            SELECT c.thread_id AS id,min(c.id) AS first_id,max(c.id) AS last_id,
                count(*) AS turns,group_concat(DISTINCT s.repository) AS repos,
                group_concat(DISTINCT CASE
                    WHEN t.id IS NOT NULL AND EXISTS(SELECT 1 FROM events e WHERE e.task_id=t.id AND e.kind='validated'
                        AND json_valid(e.payload) AND json_extract(e.payload,'$.notify')=1) THEN 'notify:'||t.status
                    WHEN t.id IS NOT NULL AND EXISTS(SELECT 1 FROM events e WHERE e.task_id=t.id AND e.kind='validated'
                        AND json_valid(e.payload) AND json_extract(e.payload,'$.docs')=1) THEN 'docs:'||t.status
                    WHEN t.id IS NOT NULL AND EXISTS(SELECT 1 FROM events e WHERE e.task_id=t.id AND e.kind='validated'
                        AND json_valid(e.payload) AND json_extract(e.payload,'$.ci')=1) THEN 'ci:'||t.status
                    WHEN t.id IS NOT NULL AND EXISTS(SELECT 1 FROM events e WHERE e.task_id=t.id AND e.kind='validated'
                        AND json_valid(e.payload) AND json_extract(e.payload,'$.deps')=1) THEN 'deps:'||t.status
                    WHEN t.id IS NOT NULL AND EXISTS(SELECT 1 FROM events e WHERE e.task_id=t.id AND e.kind='validated'
                        AND json_valid(e.payload) AND json_extract(e.payload,'$.release')=1) THEN 'release:'||t.status
                    WHEN t.id IS NOT NULL THEN 'repo:'||t.status
                    WHEN json_extract(o.snapshot,'$.kind')='run' THEN 'ci:succeeded'
                    WHEN o.snapshot IS NOT NULL THEN 'repo:succeeded'
                    ELSE 'chat:succeeded' END) AS facets,
                max(CASE WHEN ?1='' THEN 1 ELSE instr(lower(c.prompt||char(10)||c.answer||
                    char(10)||coalesce(t.question,'')||char(10)||coalesce(o.snapshot,'')),lower(?1))>0 END) AS hit
            FROM chat_turns c LEFT JOIN tasks t ON t.id=c.task_id
            LEFT JOIN sessions s ON s.id=t.session_id LEFT JOIN turn_objects o ON o.turn_id=c.id
            GROUP BY c.thread_id
        ), ids AS (SELECT id FROM grouped UNION SELECT id FROM chat_threads WHERE NOT deleted)
        SELECT ids.id,coalesce(h.title,substr(first.prompt,1,80),h.repository) AS title,
            coalesce(last.created_at,h.created_at) AS updated_at,coalesce(g.turns,0) AS turns,
            coalesce(g.repos,h.repository,'') AS repositories,coalesce(g.facets,'') AS facets,
            coalesce(h.pinned,0) AS pinned,coalesce(h.archived,0) AS archived,coalesce(g.hit,0) AS hit
        FROM ids LEFT JOIN grouped g ON g.id=ids.id LEFT JOIN chat_threads h ON h.id=ids.id
        LEFT JOIN chat_turns first ON first.id=g.first_id LEFT JOIN chat_turns last ON last.id=g.last_id
        ORDER BY pinned DESC,updated_at DESC,g.last_id DESC""",
        (keyword,),
    )
    result = []
    for row in rows:
        item = dict(row)
        for key in ("repositories", "facets"):
            item[key] = item[key].split(",") if item[key] else []
        for key in ("pinned", "archived", "hit"):
            item[key] = bool(item[key])
        result.append(item)
    return result

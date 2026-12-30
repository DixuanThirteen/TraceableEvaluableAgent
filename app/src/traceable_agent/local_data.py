"""仅管理当前历史库和它旁边专用的可再生成文件。"""

import hashlib
import json
from datetime import UTC, datetime, timedelta

from . import evidence
from .history_import import merge
from .storage import VERSION, StorageError, snapshot

FILES = {"cache": ("cache", "*.cache"), "index": ("indexes", "*.idx")}
CATEGORIES = ("chat", "audit", "experiment", *FILES)
# 包括旧版无元数据的会话和仅有失败用量的会话。按最后一次活动整组保留。
_CHATS = """
    SELECT id, max(stamp) AS stamp, count(*) AS n FROM (
        SELECT id,created_at stamp FROM chat_threads WHERE NOT deleted
        UNION ALL SELECT thread_id,created_at FROM chat_turns
        UNION ALL SELECT failed_thread_id,recorded_at FROM model_executions
            WHERE failed_thread_id IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM chat_threads WHERE id=failed_thread_id AND deleted
            )
    ) GROUP BY id
"""


def _files(path, category):
    folder, pattern = FILES[category]
    root = path.parent / folder
    if root.is_symlink() or root.is_junction():
        raise StorageError("数据目录包含链接，已停止清理。")
    for item in root.glob(pattern):
        if not item.is_symlink() and item.is_file():
            stat = item.stat()
            yield item, stat.st_mtime_ns, stat.st_size


def _days(db, category):
    row = db.execute(
        "SELECT days FROM retention WHERE category=?", (category,)
    ).fetchone()
    return row[0] if row else 0


def usage(db, path):
    counts = {"chat": db.execute(f"SELECT count(*) FROM ({_CHATS})").fetchone()[0]}
    experiments = db.execute("SELECT count(*) FROM experiment_tasks").fetchone()[0]
    counts["experiment"] = experiments
    counts["audit"] = (
        db.execute("SELECT count(*) FROM tasks").fetchone()[0] - experiments
    )
    sizes = {}
    for key in FILES:
        files = list(_files(path, key))
        counts[key] = len(files)
        sizes[key] = sum(row[2] for row in files)
    return {
        "path": str(path.resolve()),
        "version": VERSION,
        "bytes": path.stat().st_size,
        "events": db.execute("SELECT count(*) FROM events").fetchone()[0],
        "categories": {
            key: {"count": counts[key], "days": _days(db, key), "bytes": sizes.get(key)}
            for key in CATEGORIES
        },
    }


def _candidates(db, path, category, days):
    cutoff = datetime.now(UTC) - timedelta(days=days) if days else None
    if category in FILES:
        return sorted(
            (str(item.name), stamp, size)
            for item, stamp, size in _files(path, category)
            if not cutoff or stamp < cutoff.timestamp() * 1e9
        )
    expires = cutoff.isoformat() if cutoff else None
    if category == "chat":
        return db.execute(
            f"""SELECT c.id,c.stamp,c.n,h.title,h.repository,h.pinned,h.archived
            FROM ({_CHATS}) AS c LEFT JOIN chat_threads h ON h.id=c.id
            WHERE NOT EXISTS (SELECT 1 FROM pending_turns WHERE thread_id=c.id)
            AND (?1 IS NULL OR julianday(c.stamp)<julianday(?1)) ORDER BY c.id""",
            (expires,),
        ).fetchall()
    # 保留仍被会话引用的任务及其重查祖先，不拆散证据链。
    return db.execute(
        """
        WITH RECURSIVE keep(id) AS (
            SELECT t.id FROM tasks t LEFT JOIN experiment_tasks x ON x.task_id=t.id
            WHERE t.status IN ('running','paused') OR (x.task_id IS NOT NULL) != ?1
              OR (?2 IS NOT NULL AND coalesce(julianday(t.started_at)>=julianday(?2),1))
              OR t.id IN (SELECT task_id FROM receipt_holds)
            UNION SELECT task_id FROM chat_turns WHERE task_id IS NOT NULL
            UNION SELECT l.parent_id FROM task_links l JOIN keep ON l.task_id=keep.id
        )
        SELECT id,started_at,status FROM tasks WHERE id NOT IN (SELECT id FROM keep) ORDER BY id
        """,
        (category == "experiment", expires),
    ).fetchall()


def _delete(db, path, category, rows):
    if category in FILES:
        for name, *_ in rows:
            (path.parent / FILES[category][0] / name).unlink()
        return []
    db.execute("CREATE TEMP TABLE selected_ids(id TEXT PRIMARY KEY)")
    db.executemany("INSERT INTO selected_ids VALUES (?)", ((row[0],) for row in rows))
    if category == "chat":
        db.execute(
            """DELETE FROM model_executions WHERE failed_thread_id IN selected_ids
                      OR turn_id IN (SELECT id FROM chat_turns WHERE thread_id IN selected_ids)"""
        )
        db.execute("DELETE FROM chat_turns WHERE thread_id IN selected_ids")
        db.execute("""INSERT OR REPLACE INTO chat_threads(id,created_at,deleted)
                      SELECT id,CURRENT_TIMESTAMP,1 FROM selected_ids""")
    else:
        for table in ("task_links", "model_executions", "events", "experiment_tasks"):
            db.execute(f"DELETE FROM {table} WHERE task_id IN selected_ids")
        db.execute("DELETE FROM tasks WHERE id IN selected_ids")
        db.execute(
            "DELETE FROM sessions WHERE id NOT IN (SELECT session_id FROM tasks)"
        )
    db.execute("DROP TABLE selected_ids")
    return [row[0] for row in rows] if category == "chat" else []


def manage(db, path, request):
    op = request.get("operation")
    if op == "usage":
        return usage(db, path)
    if op == "export":
        if db.execute("SELECT 1 FROM tasks WHERE status='running'").fetchone():
            raise StorageError("请等待运行中的任务结束后导出。")
        return {"path": snapshot(path)}
    if op == "import":
        return merge(db, path, request.get("source"), request.get("policy"))
    category = request.get("category")
    if category not in CATEGORIES:
        raise StorageError("请选择数据类型。")
    with db:
        db.execute("BEGIN IMMEDIATE")
        if op == "retention":
            days = request.get("days")
            if type(days) is not int or days not in (0, 7, 30, 90, 180, 365):
                raise StorageError("保留期限无效。")
            db.execute(
                "INSERT OR REPLACE INTO retention VALUES (?,?)", (category, days)
            )
            return True
        scope = request.get("scope")
        days = _days(db, category) if scope == "expired" else 0
        if scope not in ("all", "expired") or (scope == "expired" and not days):
            raise StorageError("请先选择清理范围和保留期限。")
        rows = _candidates(db, path, category, days)
        # 重新计算待删集合，预览后追加消息、重命名、置顶或归档都需要重新确认。
        data = json.dumps([category, scope, days, [tuple(row) for row in rows]])
        token = hashlib.sha256(data.encode()).hexdigest()
        if op == "preview":
            return {"count": len(rows), "token": token}
        if (
            op != "delete"
            or request.get("confirmed") is not True
            or request.get("token") != token
        ):
            raise StorageError("尚未确认或数据已变化，请重新预览。")
        digests = []
        if category in ("audit", "experiment"):
            for row in rows:
                digests.extend(
                    d[0]
                    for d in db.execute(
                        "SELECT digest FROM evidence_files JOIN events ON event_id=events.id WHERE task_id=?",
                        (row[0],),
                    )
                )
        result = {"deleted": len(rows), "threads": _delete(db, path, category, rows)}
    evidence.prune(db, path, digests)
    return result

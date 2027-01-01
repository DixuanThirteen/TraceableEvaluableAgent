"""独立通知库。历史导入和回放不会复制目标、授权或唤醒投递。"""

import base64
import hashlib
import hmac
import http.client
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from contextlib import closing, contextmanager
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .catalog import QueryError

STATES = {
    "pending": "待发送",
    "cancelled": "已取消",
    "delivered": "已送达本机通知中心",
    "accepted": "飞书已受理，接收情况待核实",
    "failed": "投递失败",
    "unknown": "投递结果不明，请核对，禁止重发",
    "missed": "已错过",
    "blocked": "授权或任务已变更，需重新审批",
    "sending": "投递中",
}
outbound = ContextVar("outbound", default=None)
HOOK = r"https://open\.feishu\.cn/open-apis/bot/v2/hook/[a-zA-Z0-9-]{16,100}"
ID = r"[0-9a-f]{32}"
SCHEMA = """
CREATE TABLE IF NOT EXISTS destinations(id TEXT PRIMARY KEY,label TEXT, generation TEXT, secret BLOB);
INSERT OR IGNORE INTO destinations VALUES('desktop','本机通知中心',lower(hex(randomblob(16))),NULL);
CREATE TABLE IF NOT EXISTS preferences(singleton INTEGER PRIMARY KEY,enabled INTEGER,catchup INTEGER);
INSERT OR IGNORE INTO preferences VALUES(1,0,0);
CREATE TABLE IF NOT EXISTS messages(
 id TEXT PRIMARY KEY,operation TEXT UNIQUE,source_task TEXT,repository TEXT,target_id TEXT,
 generation TEXT,content TEXT,evidence TEXT,trigger_at TEXT,timezone TEXT,due REAL,catchup INTEGER,
 state TEXT,updated REAL,receipt TEXT, fingerprint TEXT,created REAL);
CREATE INDEX IF NOT EXISTS due_index ON messages(state,due);
CREATE TABLE IF NOT EXISTS inbox(id TEXT PRIMARY KEY,body TEXT,received REAL);
"""


class DeliveryFailed(QueryError):
    """仅在服务已明确拒绝并且回执核验通过时允许重新申请审批。"""

    def __init__(self, result):
        super().__init__("通知未执行或投递失败，请核对重复提交、目标、时间和通知中心。")
        self.result = result


def requested(prompt):
    if not isinstance(prompt, str) or re.search(
        r"禁止|仅预览|只读|(?:勿|别|不|无需)(?:再|立即|自动|直接)?(?:要|用|必|能|准|允许|执行|发|提醒|通知|取消|创建)|如何|怎么|能否|模拟|演示|do not|don't|never (?:send|remind|cancel)",
        prompt,
        re.IGNORECASE,
    ):
        return None
    if re.search(r"(?:取消|撤销).{0,15}提醒|cancel reminder", prompt, re.IGNORECASE):
        return "cancel_reminder"
    if re.search(r"提醒|remind(?:er)?\b", prompt, re.IGNORECASE):
        return "create_reminder"
    if re.search(r"发给|发到|发送|通知到|send (?:a )?message", prompt, re.IGNORECASE):
        return "send_message"
    return None


def bind(name, args, target, prompt):
    dest = args["target_id"]
    explicit = re.search(
        r"(?:发给|发到|发送(?:消息)?(?:到|给|至)|通知到|提醒(?:到|至|给)?|目标\s*ID|(?:message|reminder)\s+to)\s*[:：]?\s*[\x60「“]?([a-z][a-z0-9_-]{0,39})(?![a-z0-9_-])",
        prompt,
        re.IGNORECASE,
    )
    if (
        requested(prompt) != name
        or not re.fullmatch("[a-z][a-z0-9_-]{0,39}", dest)
        or explicit
        and explicit[1] != dest
        or not re.search(
            r"(?<![A-Za-z0-9_-])" + re.escape(dest) + r"(?![A-Za-z0-9_-])", prompt
        )
    ):
        raise ValueError("请明确指定已登记的通知目标 ID 和操作。")
    if name == "cancel_reminder":
        rid = args["reminder_id"]
        if not re.fullmatch(ID, rid) or not re.search(
            r"(?<![a-zA-Z0-9_-])" + rid + r"(?![a-zA-Z0-9_-])", prompt
        ):
            raise ValueError("请核对原提醒 ID。")
    else:
        content = args["content"]
        if not content.strip() or not all(
            c.isprintable() or c in "\n\t" for c in content
        ):
            raise ValueError("请核对通知正文。")
    return dict(args, repository=target["repository"])


def trigger(args):
    try:
        dt = datetime.fromisoformat(args["trigger_at"])
        zone = ZoneInfo(args["timezone"])
        if dt.tzinfo is None or dt.astimezone(zone).isoformat() != dt.isoformat():
            raise ValueError
        return dt.timestamp()
    except (ValueError, ZoneInfoNotFoundError, OverflowError, OSError):
        raise QueryError("触发时间须带正确的时区偏移，且当地时间有效。") from None


@contextmanager
def store(database):
    path = Path(str(database) + ".notifications")
    with closing(sqlite3.connect(path, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        db.executescript(SCHEMA)
        with db:
            db.execute("BEGIN IMMEDIATE")
            # 取得执行权后崩溃的请求可能已出站，不能退回队列。
            db.execute(
                "UPDATE messages SET state='unknown' WHERE state='sending' AND updated<?",
                (time.time() - 120,),
            )
            yield db


def protect(data, encrypt):
    """Windows 用户级 DPAPI。不可用时不降级为明文。"""
    if os.name != "nt":
        raise QueryError("飞书目标需要 Windows 用户凭据保护。")
    import ctypes as c

    class Blob(c.Structure):
        _fields_ = [("size", c.c_uint32), ("data", c.c_void_p)]

    buf = c.create_string_buffer(data)
    source = Blob(len(data), c.addressof(buf))
    result = Blob()
    fn = (
        c.windll.crypt32.CryptProtectData
        if encrypt
        else c.windll.crypt32.CryptUnprotectData
    )
    if not fn(c.byref(source), None, None, None, None, 1, c.byref(result)):
        raise QueryError("无法访问 Windows 通知凭据。")
    try:
        return c.string_at(result.data, result.size)
    finally:
        c.windll.kernel32.LocalFree(c.c_void_p(result.data))


def settings(database, request):
    action = request.get("operation", "list")
    with store(database) as db:
        if action == "preferences":
            enabled, catchup = request["enabled"], request["catchup"]
            if type(enabled) is not bool or type(catchup) is not bool:
                raise ValueError
            db.execute("UPDATE preferences SET enabled=?,catchup=?", (enabled, catchup))
            if not enabled:
                db.execute("UPDATE messages SET state='blocked' WHERE state='pending'")
        elif action in ("save", "remove"):
            dest = request["target_id"]
            if dest == "desktop" or not re.fullmatch("[a-z][a-z0-9_-]{0,39}", dest):
                raise QueryError(
                    "目标 ID 为小写字母开头，最多 40 个英文小写字母、数字、下划线或短横线。"
                )
            db.execute("DELETE FROM destinations WHERE id=?", (dest,))
            db.execute(
                "UPDATE messages SET state='blocked' WHERE state='pending' AND target_id=?",
                (dest,),
            )
            if action == "save":
                label, hook, key = request["label"], request["hook"], request["key"]
                if (
                    not re.fullmatch(HOOK, hook)
                    or not label.isprintable()
                    or not 1 <= len(label.strip()) <= 60
                    or len(key) > 256
                ):
                    raise QueryError("请填写目标名称和有效的飞书群机器人 Webhook。")
                sealed = protect(json.dumps([hook, key]).encode(), True)
                db.execute(
                    "INSERT INTO destinations VALUES(?,?,?,?)",
                    (dest, label, uuid4().hex, sealed),
                )
        elif action != "list":
            raise ValueError
        prefs = db.execute("SELECT * FROM preferences").fetchone()
        targets = [dict(r) for r in db.execute("""SELECT d.id,d.label,
                  (SELECT m.state FROM messages m WHERE m.target_id=d.id AND m.generation=d.generation
                  AND m.state IN ('accepted','delivered') ORDER BY m.updated DESC LIMIT 1) AS verification
                  FROM destinations d ORDER BY d.id""")]
        records = [
            dict(r)
            for r in db.execute(
                """SELECT m.id,m.source_task,m.repository,m.target_id,m.trigger_at,m.timezone,m.state,m.receipt,m.updated,m.evidence,i.body
            FROM messages m LEFT JOIN inbox i ON i.id=m.id ORDER BY m.updated DESC LIMIT 200"""
            )
        ]
        for r in records:
            r["status"] = STATES[r["state"]]
        return {
            "enabled": bool(prefs["enabled"]),
            "catchup": bool(prefs["catchup"]),
            "targets": targets,
            "records": records,
        }


def check(db, name, args):
    dest = db.execute(
        "SELECT * FROM destinations WHERE id=?", (args["target_id"],)
    ).fetchone()
    if not dest or dest["generation"] != args["generation"]:
        raise QueryError("目标未登记或授权已变更，请重新确认。")
    prefs = db.execute("SELECT * FROM preferences").fetchone()
    if name == "create_reminder":
        if not prefs["enabled"]:
            raise QueryError("请先在通知中心开启后台提醒。")
        if trigger(args) <= time.time():
            raise QueryError("触发时间已过，请选择未来的时间。")
        if args["catchup"] != bool(prefs["catchup"]):
            raise QueryError("补发策略已变化，请重新审批。")
    if name == "cancel_reminder":
        row = db.execute(
            "SELECT * FROM messages WHERE id=?", (args["reminder_id"],)
        ).fetchone()
        if not row or any(
            row[k] != args[k]
            for k in ("repository", "source_task", "target_id", "generation")
        ):
            raise QueryError("原提醒、任务与目标不一致。")
        if row["state"] not in ("pending", "cancelled"):
            raise QueryError("提醒已离开待发送队列，不能撤回。")
    return dest


def prepare(run, name, args, previous):
    with store(run.history.path) as db:
        dest = db.execute(
            "SELECT * FROM destinations WHERE id=?", (args["target_id"],)
        ).fetchone()
        if not dest:
            raise QueryError("请先在通知中心登记该目标。")
        args.update(generation=dest["generation"], source_task=run.task_id)
        if name == "cancel_reminder":
            row = db.execute(
                "SELECT * FROM messages WHERE id=?", (args["reminder_id"],)
            ).fetchone()
            if not row:
                raise QueryError("找不到该提醒。")
            args["source_task"] = row["source_task"]
        else:
            links = list(
                dict.fromkeys(
                    d["source_url"]
                    for d in previous
                    if d.get("source_url", "").startswith(
                        "https://github.com/" + args["repository"] + "/"
                    )
                )
            )
            args["evidence"] = "\n".join(links)
            if len(args["evidence"]) > 4096:
                raise QueryError("证据链接过长，请缩小查询范围。")
            if name == "create_reminder":
                args["catchup"] = bool(
                    db.execute("SELECT catchup FROM preferences").fetchone()[0]
                )
        check(db, name, args)


def body(args):
    return "\n".join(s for s in (args["content"], args["evidence"]) if s)


def message_digest(args):
    return hashlib.sha256(
        json.dumps([args["generation"], args["content"], args["evidence"]]).encode()
    ).hexdigest()


def digest(args):
    fields = [
        "repository",
        "source_task",
        "target_id",
        "generation",
        "content",
        "evidence",
        "trigger_at",
        "timezone",
        "catchup",
    ]
    values = [bool(args[k]) if k == "catchup" else args[k] for k in fields]
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()


def valid_receipt(receipt, audit):
    if not isinstance(receipt.get("service_receipt"), str) or not isinstance(
        receipt.get("message_id"), str
    ):
        return False
    if "digest" in audit and receipt.get("digest", audit["digest"]) != audit["digest"]:
        return False
    if (
        "reminder_id" in audit
        and receipt.get("reminder_id", audit["reminder_id"]) != audit["reminder_id"]
    ):
        return False
    name = audit["name"]
    state = receipt.get("delivery")
    if any(
        receipt.get(k) != audit[k]
        for k in ("id", "name", "repository", "target", "source_task")
    ):
        return False
    if receipt.get("status") == "failed":
        return (state == "blocked" and not receipt["service_receipt"]) or (
            state == "failed"
            and re.fullmatch(r"Feishu code=-?[0-9]{1,12}", receipt["service_receipt"])
            is not None
        )
    mid = receipt.get("message_id")
    if (
        receipt.get("status") != "succeeded"
        or not isinstance(mid, str)
        or not re.fullmatch(ID, mid)
    ):
        return False
    if name == "create_reminder":
        return state == "pending" and not receipt["service_receipt"]
    if name == "cancel_reminder":
        return state == "cancelled" and mid == audit.get("reminder_id")
    if audit["target"] == "desktop":
        return state == "delivered" and receipt.get("service_receipt") == mid
    return state == "accepted" and receipt.get("service_receipt") == "Feishu code=0"


def preview(database, tool, args):
    with store(database) as db:
        dest = check(db, tool.name, args)
        target = (
            ("桌面" if dest["id"] == "desktop" else "飞书")
            + " · "
            + dest["label"]
            + " ("
            + dest["id"]
            + ")"
        )
        reason = (
            tool.label
            + " · "
            + args["repository"]
            + "\n来源任务 "
            + args["source_task"]
        )
        if tool.name == "cancel_reminder":
            row = db.execute(
                "SELECT * FROM messages WHERE id=?", (args["reminder_id"],)
            ).fetchone()
            content = (
                "取消 "
                + row["id"]
                + "\n"
                + row["trigger_at"]
                + " "
                + row["timezone"]
                + "\n"
                + body(row)
            )
        else:
            content = body(args)
            if tool.name == "create_reminder":
                reason += (
                    "\n"
                    + args["trigger_at"]
                    + " "
                    + args["timezone"]
                    + (
                        " · 延误 24 小时内补发"
                        if args["catchup"]
                        else " · 延误超过 60 秒标记错过"
                    )
                )
        return {
            "target": target,
            "reason": reason,
            "content": content,
            "impact": tool.impact,
        }


def send_feishu(secret, message):
    hook, key = json.loads(protect(secret, False))
    if not re.fullmatch(HOOK, hook):
        return "blocked", ""
    payload = {"msg_type": "text", "content": {"text": message}}
    if key:
        stamp = str(int(time.time()))
        sign = hmac.digest((stamp + "\n" + key).encode(), b"", "sha256")
        payload.update(timestamp=stamp, sign=base64.b64encode(sign).decode())
    with closing(http.client.HTTPSConnection("open.feishu.cn", timeout=8)) as client:
        started = time.monotonic_ns()
        rows = outbound.get()
        status = None
        try:
            client.request(
                "POST",
                hook.removeprefix("https://open.feishu.cn"),
                json.dumps(payload, ensure_ascii=False).encode(),
                {"Content-Type": "application/json"},
            )
            response = client.getresponse()
            status = response.status
        finally:
            if rows is not None:
                rows.append(
                    {
                        "seq": len(rows) + 1,
                        "status": status,
                        "ms": (time.monotonic_ns() - started) // 1000000,
                    }
                )
        if response.status != 200:
            return "unknown", "HTTP " + str(response.status)
        code = json.loads(response.read(16384)).get("code")
        if type(code) is not int:
            return "unknown", ""
        return ("accepted" if code == 0 else "failed"), "Feishu code=" + str(code)


def deliver(database, mid, approved):
    with store(database) as db:
        row = db.execute(
            "SELECT * FROM messages WHERE id=? AND state='sending'", (mid,)
        ).fetchone()
        if not row:
            raise QueryError("该请求已处理。")
        dest = db.execute(
            "SELECT secret FROM destinations WHERE id=? AND generation=?",
            (approved["target_id"], approved["generation"]),
        ).fetchone()
        if not dest or any(
            row[k] != approved[k]
            for k in (
                "repository",
                "source_task",
                "target_id",
                "generation",
                "content",
                "evidence",
            )
        ):
            db.execute(
                "UPDATE messages SET state='blocked',updated=? WHERE id=?",
                (time.time(), mid),
            )
            return "blocked", ""
        message = body(approved)
        if approved["target_id"] == "desktop":
            db.execute("INSERT INTO inbox VALUES(?,?,?)", (mid, message, time.time()))
            db.execute(
                "UPDATE messages SET state='delivered',receipt=?,updated=? WHERE id=?",
                (mid, time.time(), mid),
            )
            return "delivered", mid
    try:
        state, receipt = send_feishu(dest["secret"], message)
    except QueryError:
        state, receipt = "blocked", ""
    except (OSError, http.client.HTTPException, ValueError, AttributeError, TypeError):
        state, receipt = "unknown", ""
    with store(database) as db:
        db.execute(
            "UPDATE messages SET state=?,receipt=?,updated=? WHERE id=?",
            (state, receipt, time.time(), mid),
        )
    return state, receipt


def execute(database, name, args, op):
    now = time.time()
    receipt = ""
    with store(database) as db:
        check(db, name, args)
        if name == "cancel_reminder":
            mid = args["reminder_id"]
            db.execute(
                "UPDATE messages SET state='cancelled',updated=? WHERE id=? AND state='pending'",
                (now, mid),
            )
            state = "cancelled"
        else:
            mid = uuid4().hex
            due = trigger(args) if name == "create_reminder" else None
            state = "pending" if due else "sending"
            fingerprint = hashlib.sha256(
                json.dumps(
                    [args["repository"].lower(), args["target_id"], body(args), due]
                ).encode()
            ).hexdigest()
            if db.execute(
                """SELECT 1 FROM messages WHERE fingerprint=? AND
                (state IN ('pending','sending','unknown') OR (state IN ('accepted','delivered') AND created>?))""",
                (fingerprint, now - 60),
            ).fetchone():
                raise QueryError("相同内容已提交，请核对通知中心。")
            db.execute(
                "INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    mid,
                    op,
                    args["source_task"],
                    args["repository"],
                    args["target_id"],
                    args["generation"],
                    args["content"],
                    args["evidence"],
                    args.get("trigger_at"),
                    args.get("timezone"),
                    due,
                    args.get("catchup", False),
                    state,
                    now,
                    "",
                    fingerprint,
                    now,
                ),
            )
    if state == "sending":
        state, receipt = deliver(database, mid, args)
    return {
        "id": op,
        "name": name,
        "repository": args["repository"],
        "target": args["target_id"],
        "source_task": args["source_task"],
        "message_id": mid,
        "delivery": state,
        "service_receipt": receipt,
        "status": (
            "succeeded"
            if state in ("cancelled", "delivered", "accepted", "pending")
            else "failed"
        ),
    }


def tick(database):
    """处理一条可执行记录。True 继续排空，None 等待，False 退出。"""
    with store(database) as db:
        if not db.execute("SELECT enabled FROM preferences").fetchone()[0]:
            return False
        pending = db.execute(
            "SELECT * FROM messages WHERE state='pending' ORDER BY due"
        )
        row = pending.fetchone()
        if row is None:
            return False
        now = time.time()
        if row["due"] > now:
            return None
        with closing(
            sqlite3.connect(Path(database).resolve().as_uri() + "?mode=ro", uri=True)
        ) as history:
            # 短延时提醒可能早于来源任务提交终态。等它完成，其他到期任务仍可发送。
            while row is not None and row["due"] <= now:
                if (
                    now - row["due"] > 60
                    or not history.execute(
                        "SELECT 1 FROM tasks WHERE id=? AND status='running'",
                        (row["source_task"],),
                    ).fetchone()
                ):
                    break
                row = pending.fetchone()
            else:
                return None
            pending.close()
            source = history.execute(
                """SELECT 1 FROM tasks t JOIN sessions s ON t.session_id=s.id JOIN events e ON e.task_id=t.id
                WHERE t.id=? AND s.repository=? AND t.status='succeeded'
                AND NOT EXISTS (SELECT 1 FROM receipt_holds h WHERE h.task_id=t.id)
                AND e.kind='evidence' AND json_valid(e.payload) AND json_extract(e.payload,'$.name')='create_reminder' AND json_extract(e.payload,'$.message_id')=?
                AND json_extract(e.payload,'$.id')=? AND json_extract(e.payload,'$.digest')=? AND json_extract(e.payload,'$.delivery')='pending'""",
                (
                    row["source_task"],
                    row["repository"],
                    row["id"],
                    row["operation"],
                    digest(row),
                ),
            ).fetchone()
        state = "sending"
        if not source or trigger(row) != row["due"]:
            state = "blocked"
        elif now - row["due"] > (86400 if row["catchup"] else 60):
            state = "missed"
        db.execute(
            "UPDATE messages SET state=?,updated=? WHERE id=? AND state='pending'",
            (state, now, row["id"]),
        )
    if state == "sending":
        deliver(database, row["id"], row)
    return True


def launch(database):
    if not Path(str(database) + ".notifications").is_file():
        return
    with store(database) as db:
        if not db.execute(
            "SELECT 1 FROM messages,preferences WHERE state='pending' AND enabled=1"
        ).fetchone():
            return
    args = (
        []
        if getattr(sys, "frozen", False)
        else ["-I", "-m", "traceable_agent.notifications"]
    )
    subprocess.Popen(
        [sys.executable, *args, "reminders", str(Path(database).resolve())],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        close_fds=True,
    )


def worker():
    database = Path(sys.argv[-1])
    # 每个历史库仅保留一个执行器。进程终止时操作系统自动释放文件锁。
    with Path(str(database) + ".reminders.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return
        while True:
            try:
                result = tick(database)
                if result is False:
                    break
                if result is True:
                    continue
            except sqlite3.OperationalError as error:
                if getattr(error, "sqlite_errorcode", None) not in (
                    sqlite3.SQLITE_BUSY,
                    sqlite3.SQLITE_LOCKED,
                ):
                    raise
            time.sleep(2)


if __name__ == "__main__":
    worker()

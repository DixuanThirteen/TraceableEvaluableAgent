"""短事务交接运行权。检查点不包含进程对象、密钥、批准证明或写入正文。"""

import hashlib
import json
import os
from time import monotonic, time

from . import orchestration, recovery, threads
from .catalog import QueryError
from .validation import history_results

WAIT_SECONDS = 600
TOTAL_WAIT = 1800
LABELS = {
    "needs_run": "请选择 CI 运行 ID",
    "needs_number": "请补充 PR 编号",
    "awaiting_confirmation": "请确认本次读取",
    "write": "请重新核对写入预览",
    "continue": "已保存读取进度，可继续",
}


class Paused(Exception):
    """已安全交还控制权，由调用方返回任务快照。"""


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, allow_nan=False).encode()
    ).hexdigest()


def config_id(config):
    return digest([config.metadata(), config.base_url, config.api_type])


def window(limit, used, waited, extended, now):
    left = limit - used
    return now + (min(WAIT_SECONDS, TOTAL_WAIT - waited) if extended else left)


def snapshot(run, kind, audit, preview=None):
    state = run.capture()
    now = time()
    used = monotonic() - run.started
    deadline = window(run.limit, used, run.waited, run.initial > 2, now)
    if run.retry_deadline is not None:
        deadline = min(deadline, run.retry_deadline)
    if deadline <= now or used >= run.limit:
        raise TimeoutError
    run.version += 1
    trace = run.execution["trace"]
    state.update(
        format=1,
        task=run.task_id,
        thread=trace["thread_id"],
        config=config_id(run.config),
        scope=trace["scope"],
        kind=kind,
        audit=audit,
        version=run.version,
        selected=run.selected_run,
        limit=run.limit,
        initial=run.initial,
        remaining=run.remaining,
        reserved=run.reserved,
        used=used,
        waited=run.waited,
        since=now,
        deadline=deadline,
        round=run.round,
        confirm=run.confirm_tools,
        manifest=run.manifest,
        interaction=run.wait_version + 1,
    )
    if preview is not None:
        state["preview"] = digest(preview)
        state["binding"] = run.binding
    return state


def pause(run, kind, audit, preview=None):
    state = snapshot(run, kind, audit, preview)
    run.preview = preview
    run.record(
        "awaiting_confirmation" if kind == "write" else kind,
        audit,
        checkpoint=state,
        pause=True,
    )
    raise Paused


def fingerprint(db, task):
    rows = db.execute(
        "SELECT kind,payload FROM events WHERE task_id=? ORDER BY id", (task,)
    )
    return digest([list(row) for row in rows])


def save(db, task, state, paused):
    state["events"] = fingerprint(db, task)
    db.execute(
        "INSERT OR REPLACE INTO checkpoints VALUES (?,?,?,?,?)",
        (
            task,
            state["version"],
            state["deadline"],
            json.dumps(state, ensure_ascii=False),
            digest(state),
        ),
    )
    if paused:
        db.execute(
            "UPDATE tasks SET status='paused',owner_pid=0,detail=?,elapsed_ms=? WHERE id=?",
            (LABELS[state["kind"]], round(state["used"] * 1000), task),
        )
        db.execute("DELETE FROM task_owners WHERE task_id=?", (task,))


def load(db, task):
    row = db.execute(
        "SELECT version,deadline,payload,digest FROM checkpoints WHERE task_id=?",
        (task,),
    ).fetchone()
    if row:
        try:
            version, deadline, payload, checksum = row
            s = json.loads(payload)
            if (
                s["format"] == 1
                and s["task"] == task
                and s["version"] == version
                and s["deadline"] == deadline
                and s["kind"] in LABELS
                and digest(s) == checksum
                and s["events"] == fingerprint(db, task)
            ):
                return s
        except (ValueError, KeyError, TypeError, RecursionError):
            pass
    return None


def public(state):
    info = {
        k: state[k]
        for k in (
            "kind",
            "version",
            "thread",
            "deadline",
            "interaction",
            "initial",
            "confirm",
        )
    }
    info.update(
        remaining=state["remaining"] - state["reserved"],
        full=state["scope"]["mode"] == "full",
        tool=state["audit"].get("name"),
        choices=state["audit"].get("choices"),
        number=state["scope"].get("pr_number"),
        field=state.get("field"),
    )
    return info


def recover(history, task, pid, birth, started):
    """在同一写锁下重新核对所有者，避免把并发领取的执行者当作旧进程。"""
    db = history._db
    with db:
        db.execute("BEGIN IMMEDIATE")
        owner = db.execute(
            """SELECT owner_pid,birth_us FROM tasks LEFT JOIN task_owners
            ON task_id=id WHERE id=? AND status='running'""",
            (task,),
        ).fetchone()
        if (
            not owner
            or tuple(owner) != (pid, birth)
            or not recovery.owner_exited(pid, birth, started)
        ):
            return
        s = load(db, task)
        if s and not recovery.needs_receipt(db, task):
            s["version"] += 1
            s["interaction"] += 1
            s["recovered"] = True
            save(db, task, s, True)
            return
        receipt = db.execute(
            "SELECT payload FROM events WHERE task_id=? AND kind='evidence' ORDER BY id DESC LIMIT 1",
            (task,),
        ).fetchone()
        if receipt and not recovery.needs_receipt(db, task):
            data = json.loads(receipt[0])
            if data.get("type") == "receipt" and data.get("status") in (
                "succeeded",
                "accepted",
                "failed",
            ):
                status = "failed" if data["status"] == "failed" else "succeeded"
                history.finish(
                    task,
                    status,
                    "已核对操作回执 · " + data.get("delivery", data["status"]),
                    None,
                    locked=True,
                )
                return
        history.finish(task, "interrupted", "上次执行意外中断。", None, locked=True)


def expire(history):
    db = history._db
    for (task,) in db.execute("SELECT id FROM tasks WHERE status='paused'").fetchall():
        with db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute(
                "SELECT 1 FROM tasks WHERE id=? AND status='paused'", (task,)
            ).fetchone():
                continue
            s = load(db, task)
            now = time()
            if not s or now < s["since"] or now >= s["deadline"]:
                timeout = s and now >= s["deadline"]
                if timeout and s["initial"] <= 2:
                    s["used"] = s["limit"]
                history.finish(
                    task,
                    "timeout" if timeout else "interrupted",
                    "等待已超时。" if timeout else "检查点或时间异常，无法继续。",
                    round(s["used"] * 1000) if s else None,
                    locked=True,
                    paused=True,
                )


def claim(history, reply, thread, full, config, started):
    db = history._db
    task = reply["id"]
    with db:
        db.execute("BEGIN IMMEDIATE")
        s = load(db, task)
        row = history.get(task)
        if (
            not s
            or not row
            or row["status"] != "paused"
            or thread != s["thread"]
            or any(
                type(reply.get(k)) is not int or reply[k] != s[k]
                for k in ("version", "interaction")
            )
        ):
            raise QueryError("任务已变化或答复失效，请刷新原会话。")
        now = time()
        if now < s["since"] or now >= s["deadline"]:
            raise QueryError("等待已过期，请刷新历史。")
        action = reply.get("decision")
        if action in ("cancel", "decline"):
            if action == "decline":
                db.execute(
                    "INSERT INTO events(task_id,kind,payload,elapsed_ms) VALUES (?,'declined',?,0)",
                    (task, json.dumps(s["audit"])),
                )
            trace = row["trace"]
            last = trace["events"][-1]
            duration = now - s["since"]
            if s["initial"] > 2:
                s["waited"] += duration
            else:
                s["used"] += duration
            declined = action == "decline"
            orchestration.event(
                trace,
                "declined" if declined else "cancel_wait",
                round(s["used"] * 1000),
                node=last["node"],
                round=s["round"],
                interaction=s["interaction"],
                version_id=s["version"],
                wait_ms=round(s["waited"] * 1000),
                interval_ms=round(duration * 1000),
                operation_id=s["audit"].get("id"),
                tool=s["audit"].get("name"),
                attempt=last["attempt"],
                remaining=last["remaining"],
                status="declined" if declined else "cancelled",
            )
            if declined:
                trace["events"][-1]["event_index"] = len(row["events"])
                trace["event_count"] = len(row["events"]) + 1
            db.execute(
                "UPDATE model_executions SET execution=? WHERE task_id=?",
                (json.dumps({**row["execution"], "trace": trace}), task),
            )
            history.finish(
                task,
                "cancelled",
                "已拒绝，保留此前证据。" if action == "decline" else "任务已取消。",
                round(s["used"] * 1000),
                locked=True,
                paused=True,
            )
            return None
        if thread:
            threads.check_thread(db, thread, row["repository"])
            if not db.execute(
                "SELECT 1 FROM pending_turns WHERE task_id=? AND thread_id=?",
                (task, thread),
            ).fetchone():
                raise QueryError("任务与原会话不一致。")
        if (
            not config
            or config_id(config) != s["config"]
            or (s["scope"]["mode"] == "full" and not full)
        ):
            raise QueryError("配置或权限已变化，请恢复原配置和模式后继续。")
        if row.get("invalidEvidence"):
            raise QueryError("证据校验失败。")
        if (
            row.get("needs_receipt")
            or row["trace"]["scope"] != s["scope"]
            or row["repository"].lower() != s["scope"]["repository"].lower()
            or digest(row["question"]) != s["question"]
        ):
            raise QueryError("原任务范围已变化，不能继续。")
        if action not in (
            ("preview", "approve") if s["kind"] == "write" else ("continue",)
        ):
            raise QueryError("答复类型无效。")
        number = reply.get("number")
        if s["kind"] == "needs_run" and (
            type(number) is not int
            or number not in {x["run_id"] for x in s["audit"]["choices"]}
        ):
            raise QueryError("请选择已核实的运行。")
        if s["kind"] == "needs_number" and (
            type(number) is not int or number != s["scope"].get("pr_number")
        ):
            raise QueryError("PR 编号与原任务不一致。")
        if s.get("recovered") and action == "approve":
            raise QueryError("上次批准已失效，请重新预览。")
        try:
            s["previous"] = history_results(
                row["repository"],
                row["question"],
                ((e["kind"], e["payload"]) for e in row["events"]),
                status="paused",
            )
        except (ValueError, TypeError, KeyError) as exc:
            raise QueryError("历史证据已变化。") from exc
        # 启动开销只算在本次运行段，不能同时再计入等待。
        duration = max(0, now - s["since"] - (monotonic() - started))
        s["interval"] = duration
        s["waited" if s["initial"] > 2 else "used"] += duration
        if not db.execute(
            """UPDATE tasks SET status='running',owner_pid=?,detail='' WHERE id=?
            AND status='paused' AND EXISTS(SELECT 1 FROM checkpoints WHERE task_id=? AND version=?)""",
            (os.getpid(), task, task, s["version"]),
        ).rowcount:
            raise QueryError("任务已由其他进程继续。")
        birth = recovery.process_birth(os.getpid())
        if birth is not None:
            db.execute("INSERT OR REPLACE INTO task_owners VALUES (?,?)", (task, birth))
        db.execute("DELETE FROM checkpoints WHERE task_id=?", (task,))
    history._active[task] = (s["scope"]["repository"], config.api_key)
    return row, s

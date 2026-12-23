"""判断原进程是否仍在运行，并从已落库的事件核对外部操作。"""

import json
import os
from datetime import datetime


def process_birth(pid: int) -> int | None:
    """Windows 进程创建时间，单位为自 Unix 纪元起的微秒。无法核实则不猜测。"""
    if os.name != "nt":
        return None
    import _winapi
    import ctypes
    from ctypes import wintypes

    query_limited_information = 0x1000
    try:
        handle = _winapi.OpenProcess(query_limited_information, False, pid)
    except OSError:
        return None
    try:
        created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
        if not ctypes.windll.kernel32.GetProcessTimes(
            wintypes.HANDLE(handle),
            ctypes.byref(created),
            ctypes.byref(exited),
            ctypes.byref(kernel),
            ctypes.byref(user),
        ):
            return None
        ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
        return ticks // 10 - 11644473600000000
    finally:
        _winapi.CloseHandle(handle)


def owner_exited(pid, birth, started_at):
    # Windows 上 os.kill(pid, 0) 可能终止目标进程，只用只读句柄检查。
    try:
        if os.name != "nt":
            os.kill(pid, 0)
            return False
        import _winapi

        handle = _winapi.OpenProcess(_winapi.SYNCHRONIZE, False, pid)
        try:
            if _winapi.WaitForSingleObject(handle, 0) == 0:
                return True
            current = process_birth(pid)
        finally:
            _winapi.CloseHandle(handle)
    except ProcessLookupError:
        return True
    except OSError as error:
        # OpenProcess 找不到该 PID 时返回错误 87，权限不足时保留运行状态。
        return getattr(error, "winerror", None) == 87
    if current is None:
        return False
    if birth is not None:
        return current != birth
    # 旧库没有进程创建标识，仅在进程明显晚于任务创建时判定 PID 已复用。
    try:
        started = datetime.fromisoformat(started_at)
        return (
            started.tzinfo is not None
            and current > (started.timestamp() + 2) * 1_000_000
        )
    except (OSError, OverflowError, ValueError, TypeError):
        return False


def needs_receipt(db, task_id):
    if not db.execute(
        "SELECT 1 FROM events WHERE task_id=? AND kind='write_dispatched' LIMIT 1",
        (task_id,),
    ).fetchone():
        return False
    outstanding = set()
    for kind, value in db.execute(
        """SELECT kind,payload FROM events WHERE task_id=?
           AND kind IN ('write_dispatched','evidence') ORDER BY id""",
        (task_id,),
    ):
        try:
            payload = json.loads(value)
        except (ValueError, TypeError, RecursionError):
            return True
        if not isinstance(payload, dict):
            return True
        key = (payload.get("id"), payload.get("target"))
        if not all(isinstance(part, str) and part.strip() for part in key):
            if kind == "write_dispatched":
                return True
            continue
        if kind == "write_dispatched":
            outstanding.add(key)
        elif payload.get("type") == "receipt" and payload.get("status") in (
            "succeeded",
            "failed",
            "delivered",
        ):
            outstanding.discard(key)
    return bool(outstanding)


def restore_holds(db, task_ids):
    # 旧版在超时、取消和失败时可能漏记。仅补充保护，原事件和终态保持不变。
    for task_id in task_ids:
        if needs_receipt(db, task_id):
            db.execute("INSERT OR IGNORE INTO receipt_holds VALUES (?)", (task_id,))


def terminal_detail(db, task_id, status, detail):
    if needs_receipt(db, task_id):
        db.execute("INSERT OR IGNORE INTO receipt_holds VALUES (?)", (task_id,))
        return "外部操作结果不明，请先核对回执，禁止重复执行。"
    if status == "interrupted":
        last = db.execute(
            """SELECT kind FROM events WHERE task_id=? AND kind IN
               ('awaiting_confirmation','needs_number','confirmed','declined')
               ORDER BY id DESC LIMIT 1""",
            (task_id,),
        ).fetchone()
        if last and last[0] in ("awaiting_confirmation", "needs_number"):
            return "上次执行意外中断，待确认请求已失效。"
    return detail

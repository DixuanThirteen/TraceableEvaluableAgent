"""判断原进程是否仍在运行，并从已落库的事件核对外部操作。"""

import json
import os
from datetime import datetime

from . import notifications
from .catalog import NOTIFY_NAMES
from .ci import job_source
from .validation import check_prompt, extract_pr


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
    repository, question = db.execute(
        "SELECT repository,question FROM sessions JOIN tasks ON session_id=sessions.id WHERE tasks.id=?",
        (task_id,),
    ).fetchone()
    repository = repository.lower()
    expected_target = None
    selected = None
    publishing = False
    notifying = False
    actions = {}
    outstanding = {}
    seen = set()
    for kind, value in db.execute(
        """SELECT kind,payload FROM events WHERE task_id=?
           AND kind IN ('validated','write_dispatched','evidence') ORDER BY id""",
        (task_id,),
    ):
        try:
            payload = json.loads(value)
        except (ValueError, TypeError, RecursionError):
            return True
        if not isinstance(payload, dict):
            return True
        if kind == "evidence" and payload.get("type") != "receipt":
            continue
        if "repository" in payload and (
            not isinstance(payload["repository"], str)
            or payload["repository"].lower() != repository
        ):
            return True
        if kind == "validated":
            if payload.get("notify") is True:
                if payload.get("mode") != "full" or notifying:
                    return True
                notifying = True
                selected = payload.get("target")
                if not payload.get("release"):
                    continue
            if payload.get("release") is True:
                try:
                    selected = payload["target"]
                    if (
                        payload.get("mode") != "full"
                        or selected["repository"].lower() != repository
                        or publishing
                    ):
                        return True
                    check_prompt(selected, selected["repository"], question)
                    publishing = True
                except (KeyError, ValueError, TypeError, AttributeError):
                    return True
                continue
            if (
                isinstance(payload.get("target"), dict)
                and payload["target"].get("kind") == "run"
            ):
                if selected or expected_target or payload.get("mode") != "full":
                    return True
                selected = payload["target"]
                try:
                    check_prompt(selected, selected["repository"], question)
                except (KeyError, TypeError, ValueError):
                    return True
                continue
            number = payload.get("pr_number")
            if type(number) is not int or number < 1 or expected_target is not None:
                return True
            expected_target = f"{repository}#{number}"
            continue
        key = (payload.get("id"), payload.get("target"))
        if not all(isinstance(part, str) and part.strip() for part in key):
            if kind == "write_dispatched":
                return True
            continue
        # 原有无工具名的记录按 ID 和目标配对。具名操作必须同时核对工具、仓库与 PR。
        name = payload.get("name")
        if "name" in payload and (not isinstance(name, str) or not name.strip()):
            return True
        if (
            notifying
            and name not in NOTIFY_NAMES
            and not (publishing and name == "create_release")
        ):
            return True
        if name in NOTIFY_NAMES:
            if (
                not notifying
                or not payload.get("source_task")
                or not payload.get("repository")
                or name != "cancel_reminder"
                and payload["source_task"] != task_id
            ):
                return True
            if kind == "write_dispatched":
                actions[key] = payload
            elif key not in actions or not notifications.valid_receipt(
                payload, actions[key]
            ):
                return True
        if name == "create_release":
            from . import release

            if (
                not publishing
                or "repository" not in payload
                or not release._valid_tag(payload.get("tag"))
                or not release._sha(payload.get("sha"))
                or payload.get("visibility") not in tuple(release.STATES)
                or type(payload.get("create_tag")) is not bool
                or key[1].partition("@")[0].lower() != repository
                or key[1].partition("@")[2] != payload["tag"]
                or selected.get("sha", payload["sha"]) != payload["sha"]
            ):
                return True
            if kind == "write_dispatched":
                actions[key] = payload
            elif (
                key not in actions
                or payload.get("status") not in ("failed", "succeeded")
                or not release.valid_receipt(payload, actions[key])
            ):
                return True
        if name == "rerun_job":
            if (
                not isinstance(selected, dict)
                or selected.get("kind") != "run"
                or "repository" not in payload
            ):
                return True
            rid, jid, attempt, sha = (
                payload.get(k) for k in ("run_id", "job_id", "attempt", "sha")
            )
            if (
                not all(type(n) is int and n > 0 for n in (rid, jid, attempt))
                or str(rid) != selected.get("value")
                or not isinstance(sha, str)
                or len(sha) != 40
                or sha != selected.get("sha", sha)
                or key[1].lower() != job_source(repository, rid, jid)
            ):
                return True
            if kind == "write_dispatched":
                actions[key] = (rid, jid, attempt, sha)
            elif actions.get(key) != (rid, jid, attempt, sha) or payload.get(
                "status"
            ) not in ("accepted", "failed"):
                return True
        if kind == "write_dispatched":
            if key[0] in seen:
                return True
            if (
                name not in NOTIFY_NAMES
                and name not in ("rerun_job", "create_release")
                and (name or "#" in key[1])
            ):
                try:
                    bound_target = f"{repository}#{extract_pr(question, repository)}"
                except ValueError:
                    return True
                if key[1].lower() != bound_target or expected_target not in (
                    None,
                    bound_target,
                ):
                    return True
            seen.add(key[0])
            outstanding[key] = name
        elif (
            payload.get("status") in ("succeeded", "failed", "delivered")
            or name == "rerun_job"
            and payload.get("status") == "accepted"
        ):
            if (
                key not in outstanding
                or outstanding[key] != name
                or (name and "repository" not in payload)
            ):
                return True
            del outstanding[key]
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
               ('awaiting_confirmation','needs_number','needs_run','confirmed','declined')
               ORDER BY id DESC LIMIT 1""",
            (task_id,),
        ).fetchone()
        if last and last[0] in ("awaiting_confirmation", "needs_number", "needs_run"):
            return "上次执行意外中断，待确认请求已失效。"
    return detail

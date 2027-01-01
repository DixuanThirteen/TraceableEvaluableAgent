"""每个桌面子进程处理一次请求，逐行输出 JSON 进度消息和最终结果。"""

import asyncio
import json
import secrets
import sys
from contextlib import suppress
from threading import Thread
from time import monotonic, time

from .catalog import QueryError
from .history import DEFAULT_DATABASE, History
from .model_config import ModelConfigError, resolve_model_config
from .storage import StorageError
from .threads import ThreadError


def _send(**message):
    # 管道默认会缓冲输出，逐行刷新才能让桌面端在查询结束前看到进度。
    print(json.dumps(message, ensure_ascii=False), flush=True)


async def _query(history, request, started, stream, config):
    from .agent import run_query

    loop = asyncio.get_running_loop()
    current = asyncio.current_task()
    task_id = None
    interactive = request.get("interactive") is True
    step = 0
    tool = None
    ticket = None
    decision = None
    preview = choices = None

    def decide(message):
        if (
            decision
            and not decision.done()
            and type(message.get("ticket")) is int
            and message["ticket"] == ticket
        ):
            decision.set_result(message)

    async def ask(run, kind, audit, write=None, options=None):
        nonlocal ticket, decision, preview, choices
        # 一次只允许当前步骤的答复唤醒等待者，控制标识不入库。
        ticket = (secrets.randbits(45) << 8) | ((step + 1) % 256)
        choices = options
        decision = loop.create_future()
        preview = write
        try:
            run.record(kind, audit)
            return await decision
        finally:
            ticket = decision = preview = choices = None

    async def choose_run(run, rows):
        nonlocal tool
        tool = "list_run_jobs"
        reply = await ask(
            run, "needs_run", {"name": tool, "choices": rows}, options=rows
        )
        if reply.get("approve") is True:
            return reply.get("number", False)
        return None

    async def approve_write(run, audit, write):
        nonlocal tool
        tool = audit["name"]
        reply = await ask(run, "awaiting_confirmation", audit, write)
        if audit["name"] == "create_release" and reply.get("edit") is not None:
            return {"edit": reply["edit"]}
        return reply.get("approve") is True and reply.get("number") is None

    async def review(run, name, number, missing):
        nonlocal tool
        tool = name
        if not missing and not request.get("confirm_tools"):
            return True
        reply = await ask(
            run, "needs_number" if missing else "awaiting_confirmation", {"name": name}
        )
        if reply.get("approve") is not True:
            run.record("declined", {"name": name})
            return False
        if number is None:
            if reply.get("number") is not None:
                return False
            run.record("confirmed", {"name": name})
            return True
        if type(reply.get("number")) is not int or reply["number"] != number:
            from .services import QueryError

            raise QueryError("确认编号与已绑定的 PR 不一致，已阻止调用。")
        run.record("confirmed", {"name": name, "pr_number": number})
        return True

    def stop(cancelled):
        if current.done():
            return
        if not cancelled:
            # 父进程断开时先记为中断，后续取消清理就不会把它误标为用户主动取消。
            elapsed = round((monotonic() - started) * 1000)
            history.finish(task_id, "interrupted", "桌面连接已中断。", elapsed)
        current.cancel()

    def watch():
        # 阻塞读取放到守护线程。取消任务及写入 SQLite 都回到创建连接的事件循环执行。
        try:
            while True:
                message = json.loads(stream.readline())
                if (
                    interactive
                    and isinstance(message, dict)
                    and message.get("action") == "decide"
                ):
                    with suppress(RuntimeError):
                        loop.call_soon_threadsafe(decide, message)
                    continue
                cancelled = message == {"action": "cancel"}
                break
        except (OSError, ValueError, RecursionError):
            cancelled = False  # 管道已关闭或控制消息损坏。
        with suppress(RuntimeError):  # 查询结束时事件循环可能已关闭。
            loop.call_soon_threadsafe(stop, cancelled)

    def progress(run, kind):
        nonlocal task_id, step, tool
        identifier = run.task_id
        if kind == "started":
            task_id = identifier
            Thread(target=watch, daemon=True).start()
        extra = {}
        if interactive:
            # started 只表示进程已接管任务。其余通知与已保存的事件一一对应。
            if kind != "started":
                step += 1
            if kind in ("tool_request", "write_dispatched"):
                tool = run.active_tool
            seconds = run.limit - (monotonic() - run.started)
            extra["budget"] = {
                "step": step,
                "remaining": run.remaining - run.reserved,
                "limit": run.initial,
                "milliseconds": max(0, int(seconds * 1000)),
                "tool": tool,
                "ticket": ticket,
            }
            if choices is not None:
                extra["budget"]["choices"] = choices
            if preview is not None:
                extra["budget"]["write"] = preview
            if kind in ("tool_result", "evidence"):
                tool = None
        _send(type="progress", task_id=identifier, kind=kind, **extra)

    try:
        return await run_query(
            history,
            request.get("repository", ""),
            request.get("question", ""),
            durable=request.get("durable") is True,
            resume=request.get("resume"),
            confirm_tools=request.get("confirm_tools") is True,
            started=started,
            on_step=progress,
            config=config,
            github_token=request.get("github_token"),
            thread_id=request.get("thread_id"),
            parent_id=request.get("parent_id"),
            prompt=request.get("prompt"),
            target=request.get("target"),
            review=review if interactive else None,
            choose_run=choose_run if interactive else None,
            full=request.get("full") is True,
            approve_write=approve_write if interactive else None,
        )
    except asyncio.CancelledError:
        return history.get(task_id)


def _dispatch(history, request, started, stream):
    if not isinstance(request, dict):
        raise TypeError
    action = request.get("action")
    if action == "notifications":
        from . import notifications

        return notifications.settings(history.path, request)
    if action == "local_data":
        return history.manage_data(request)
    if action == "tool_catalog":
        from .services import catalog_modules

        return asyncio.run(catalog_modules(request.get("full") is True))
    if action == "pr_tools":
        from .services import tool_catalog

        return asyncio.run(tool_catalog())
    if action == "threads":
        return history.threads(request.get("keyword") or "")
    if action == "change_thread":
        return history.change_thread(
            request["id"], request["operation"], request.get("value")
        )
    if action == "conversation" and isinstance(request.get("id"), str):
        return history.conversation(request["id"])
    if action == "reconcile":
        return history.reconcile(request["id"])
    if action == "history":
        return (
            history.archive(request["filters"])
            if isinstance(request.get("filters"), dict)
            else history.recent(50)
        )
    if action == "show" and isinstance(request.get("id"), str):
        return history.get(request["id"])
    if action == "resume" and not isinstance(request.get("resume"), dict):
        raise ValueError
    if (
        action == "resume"
        or action == "query"
        and isinstance(request.get("question"), str)
    ):
        elapsed = request.get("elapsed_ms", 0)
        if type(elapsed) is not int or elapsed < 0:
            raise ValueError
        started -= elapsed / 1000
        # 用桌面提交时间补计解释器启动耗时，后续仅用单调时钟，避免系统校时影响超时。
        if "submitted_ms" in request:
            submitted = request["submitted_ms"]
            if type(submitted) is not int or submitted < 0:
                raise ValueError
            started = min(started, monotonic() - (time() - submitted / 1000))
        config = resolve_model_config(request) if "model_config" in request else None
        if (
            action != "resume"
            and request.get("thread_id")
            and not isinstance(request.get("prompt"), str)
        ):
            raise ValueError
        return asyncio.run(_query(history, request, started, stream, config))
    raise ValueError


def main(database=DEFAULT_DATABASE):
    # Windows 上父进程可能等 Python 退出后才关闭写端。给守护线程独立缓冲区，
    # 避免解释器退出时等待被阻塞读取占用的 sys.stdin 锁。
    stream = open(sys.stdin.fileno(), "rb", closefd=False)  # noqa: SIM115
    try:
        line = stream.readline()
        started = monotonic()
        request = json.loads(line)
        if isinstance(request, dict) and request.get("action") == "check_model":
            from .probe import check_model

            data = asyncio.run(check_model(resolve_model_config(request)))
        else:
            with History(database) as history:
                data = _dispatch(history, request, started, stream)
    except (ModelConfigError, ThreadError, StorageError, QueryError) as error:
        _send(type="error", message=str(error))
    except (TypeError, ValueError, KeyError, OverflowError):
        _send(type="error", message="请求无效，请检查仓库名（owner/repo）和任务参数。")
    except Exception:  # noqa: BLE001 - 避免将未知异常中的敏感信息写入管道。
        _send(type="error", message="执行失败，请检查本地数据库和应用环境。")
    else:
        if data is None:
            _send(type="error", message="找不到该任务。")
        else:
            _send(type="result", data=data)


if __name__ == "__main__":
    main()

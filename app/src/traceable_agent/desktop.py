"""One JSON-lines request per desktop subprocess, with optional cancellation."""

import asyncio
import json
import sys
from contextlib import suppress
from threading import Thread
from time import monotonic, time

from .history import DEFAULT_DATABASE, History


def _send(**message):
    print(json.dumps(message, ensure_ascii=False), flush=True)


async def _query(history, request, started, stream):
    from .agent import run_query

    loop = asyncio.get_running_loop()
    current = asyncio.current_task()
    task_id = None

    def stop(cancelled):
        if current.done():
            return
        if not cancelled:
            # Preserve an unexpected parent exit before run_query handles cancellation.
            elapsed = round((monotonic() - started) * 1000)
            history.finish(task_id, "interrupted", "桌面连接已中断。", elapsed)
        current.cancel()

    def watch():
        try:
            cancelled = json.loads(stream.readline()) == {"action": "cancel"}
        except (OSError, ValueError, RecursionError):
            cancelled = False  # EOF or a broken control channel.
        with suppress(RuntimeError):  # The query may already have closed the loop.
            loop.call_soon_threadsafe(stop, cancelled)

    def progress(identifier, kind):
        nonlocal task_id
        if kind == "started":
            task_id = identifier
            Thread(target=watch, daemon=True).start()
        _send(type="progress", task_id=identifier, kind=kind)

    try:
        return await run_query(
            history,
            request["repository"],
            request["question"],
            started=started,
            progress=progress,
        )
    except asyncio.CancelledError:
        return history.get(task_id)


def _dispatch(history, request, started, stream):
    if not isinstance(request, dict):
        raise TypeError
    action = request.get("action")
    if action == "history":
        return history.recent(50)
    if action == "show" and isinstance(request.get("id"), str):
        return history.get(request["id"])
    if action == "query" and isinstance(request.get("question"), str):
        elapsed = request.get("elapsed_ms", 0)
        if type(elapsed) is not int or elapsed < 0:
            raise ValueError
        started -= elapsed / 1000
        # Include interpreter startup, then use only the monotonic clock.
        if "submitted_ms" in request:
            submitted = request["submitted_ms"]
            if type(submitted) is not int or submitted < 0:
                raise ValueError
            started = min(started, monotonic() - (time() - submitted / 1000))
        return asyncio.run(_query(history, request, started, stream))
    raise ValueError


def main(database=DEFAULT_DATABASE):
    # A private buffer keeps the daemon reader off sys.stdin's lock. In particular,
    # Python must be able to exit while Windows still has the input pipe open.
    stream = open(sys.stdin.fileno(), "rb", closefd=False)  # noqa: SIM115
    try:
        line = stream.readline()
        started = monotonic()
        request = json.loads(line)
        with History(database) as history:
            data = _dispatch(history, request, started, stream)
    except (TypeError, ValueError, KeyError, OverflowError):
        _send(type="error", message="请求无效，请检查仓库名（owner/repo）和任务参数。")
    except Exception:  # noqa: BLE001 - never send exception details across the pipe.
        _send(type="error", message="执行失败，请检查本地数据库和应用环境。")
    else:
        if data is None:
            _send(type="error", message="找不到该任务。")
        else:
            _send(type="result", data=data)


if __name__ == "__main__":
    main()

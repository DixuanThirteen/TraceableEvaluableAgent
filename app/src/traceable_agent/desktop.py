"""每个桌面子进程处理一次请求，逐行输出 JSON 进度消息和最终结果。"""

import asyncio
import json
import sys
from contextlib import suppress
from threading import Thread
from time import monotonic, time

from .history import DEFAULT_DATABASE, History
from .model_config import ModelConfigError, resolve_model_config


def _send(**message):
    # 管道默认会缓冲输出，逐行刷新才能让桌面端在查询结束前看到进度。
    print(json.dumps(message, ensure_ascii=False), flush=True)


async def _query(history, request, started, stream, config):
    from .agent import run_query

    loop = asyncio.get_running_loop()
    current = asyncio.current_task()
    task_id = None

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
            cancelled = json.loads(stream.readline()) == {"action": "cancel"}
        except (OSError, ValueError, RecursionError):
            cancelled = False  # 管道已关闭或控制消息损坏。
        with suppress(RuntimeError):  # 查询结束时事件循环可能已关闭。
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
            config=config,
            github_token=request.get("github_token"),
        )
    except asyncio.CancelledError:
        return history.get(task_id)


def _dispatch(history, request, started, stream):
    if not isinstance(request, dict):
        raise TypeError
    action = request.get("action")
    if action == "pr_tools":
        from .services import tool_catalog

        return asyncio.run(tool_catalog())
    if action == "threads":
        return history.threads()
    if action == "conversation" and isinstance(request.get("id"), str):
        return history.conversation(request["id"])
    if action == "history":
        return history.recent(50)
    if action == "show" and isinstance(request.get("id"), str):
        return history.get(request["id"])
    if action == "query" and isinstance(request.get("question"), str):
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
        task = asyncio.run(_query(history, request, started, stream, config))
        if request.get("thread_id") and task:
            # 对话保留用户手写的问题，带编号的查询和证据通过任务 ID 找回。
            history.append_turn(
                request["thread_id"],
                request["prompt"],
                task["detail"],
                task["id"],
                secret=config.api_key if config else None,
            )
        return task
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
    except ModelConfigError as error:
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

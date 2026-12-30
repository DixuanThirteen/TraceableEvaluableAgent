"""v0.3.1 持久恢复。临时库、真实本机 MCP、可计数的 GitHub 夹具。"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from test_ci import history as history  # noqa: PLC0414
from test_graph import (
    END,
    JOB,
    OTHER,
    OVERVIEW,
    QUESTION,
    REPO,
    RUN,
    SECOND,
    events,
    first,
    model,
    proposal,
    report,
)
from test_repository import github as github  # noqa: PLC0414

from traceable_agent import agent, checkpoints, notifications, registry, storage
from traceable_agent.catalog import QueryError
from traceable_agent.history import History


def start(h, question=QUESTION, **kw):
    return asyncio.run(
        agent.run_query(
            h, REPO, question, durable=True, thread_id="resume", prompt=question, **kw
        )
    )


def resume(h, t, decision="continue", **values):
    info = t["resume"]
    reply = {
        "id": t["id"],
        "version": info["version"],
        "interaction": info["interaction"],
        "decision": decision,
        "draft": t.get("draft"),
    }
    reply.update(values)
    return asyncio.run(
        agent.run_query(h, "", "", thread_id="resume", full=info["full"], resume=reply)
    )


def choose(h, github, monkeypatch):
    q, _ = github
    q(OVERVIEW)
    q({"workflow_runs": [RUN, OTHER]})

    mock = model(
        monkeypatch,
        first(),
        proposal("list_runs"),
        proposal("list_run_jobs", run_id=SECOND),
        END,
    )
    t = start(h)
    assert t["status"] == "paused", t["detail"]
    assert t["resume"]["remaining"] == 6
    return t, mock


def test_restart_and_race(history, github, monkeypatch):
    t, mock = choose(history, github, monkeypatch)
    github[0](OTHER)
    github[0]({"jobs": [dict(JOB, run_id=SECOND)]})
    assert not history._active
    assert history.conversation("resume")[0]["task"] == t
    for fields in [{"number": 1}, {"version": 0}, {"interaction": 0}]:
        with pytest.raises(QueryError):
            resume(history, t, **fields)

    def run(_):
        with History(history.path) as h:
            try:
                return resume(h, t, number=SECOND)
            except QueryError:
                return None

    with ThreadPoolExecutor(2) as pool:
        winners = [v for v in pool.map(run, range(2)) if v]
    assert len(winners) == 1
    result = winners[0]
    assert result["status"] == "succeeded", result["detail"]
    assert result["id"] == t["id"] and len(history.conversation("resume")) == 1
    assert mock.await_count == 4 and len(github[1]) == 4
    assert [x["remaining"] for x in events(result, "tool_request")] == [7, 6, 5]
    assert not result.get("invalidEvidence")
    report(result)


@pytest.mark.parametrize(
    "action", ["approve", "decline", "cancel", "lost", "change", "preview"]
)
def test_send(history, monkeypatch, action):
    model(
        monkeypatch,
        proposal("send_message", target_id="desktop", content="private-body"),
    )
    t = start(history, "发送消息到 desktop", full=True)
    assert t["status"] == "paused", t["detail"]
    assert t["draft"] == "private-body"
    assert "private-body" not in str(history.get(t["id"]))
    assert b"private-body" not in history.path.read_bytes()
    if action == "lost":
        execute = registry.execute_write

        async def lost(*args):
            async def send(op):
                await args[-1](op)

            return await execute(*args[:-1], send)

        monkeypatch.setattr(registry, "execute_write", lost)
    with History(history.path) as h:
        if action == "preview":
            t = resume(h, t, "preview", draft="new-body")
            assert t["draft"] == "new-body" and t["resume"]["remaining"] == 6
        result = resume(
            h,
            t,
            action if action in ("decline", "cancel") else "approve",
            draft="altered" if action == "change" else t["draft"],
        )
        expected = {
            "decline": "cancelled",
            "cancel": "cancelled",
            "lost": "failed",
            "change": "failed",
        }.get(action, "succeeded")
        assert result["status"] == expected, result["detail"]
        assert bool(result.get("needs_receipt")) == (action == "lost")
        with pytest.raises(QueryError):
            resume(h, t, "approve")
        assert len(notifications.settings(h.path, {})["records"]) == int(
            action in ("approve", "lost", "preview")
        )
        report(result)
        if action == "lost":
            checked = h.reconcile(result["id"])
            assert checked["status"] == "failed" and not checked.get("needs_receipt")
            assert h.reconcile(result["id"]) == checked
            assert len(notifications.settings(h.path, {})["records"]) == 1


@pytest.mark.parametrize(
    "case",
    ["cancel", "expire", "corrupt", "clock", "thread", "export", "version", "missing"],
)
def test_guards(history, github, monkeypatch, case):
    t, mock = choose(history, github, monkeypatch)
    key = t["id"]
    if case == "thread":
        with pytest.raises(QueryError):
            asyncio.run(
                agent.run_query(
                    history,
                    "",
                    "",
                    thread_id="wrong",
                    resume=dict(id=key, **t["resume"]),
                )
            )
        assert history.get(key)["status"] == "paused"
        return
    if case == "cancel":
        assert resume(history, t, "cancel")["status"] == "cancelled"
    if case == "export":
        with History(storage_path := Path(storage.snapshot(history.path))) as copy:
            assert copy.get(key)["status"] == "interrupted"
        assert storage_path.exists()
        return
    if case in ("expire", "clock"):
        monkeypatch.setattr(
            checkpoints,
            "time",
            lambda: t["resume"]["deadline"] if case == "expire" else 1,
        )
    if case in ("corrupt", "version", "missing"):
        with history._db as db:
            db.execute(
                {
                    "corrupt": "UPDATE checkpoints SET payload='{}'",
                    "version": "UPDATE checkpoints SET version=999",
                    "missing": "DELETE FROM events WHERE kind='tool_result'",
                }[case]
            )
    with History(history.path) as fresh:
        assert fresh.get(key)["status"] == {
            "cancel": "cancelled",
            "expire": "timeout",
        }.get(case, "interrupted")
        assert len(events(fresh.get(key), "terminal")) == 1
    assert mock.await_count == 2 and len(github[1]) == 2


def test_read_confirmation(history, github, monkeypatch):
    github[0](OVERVIEW)
    model(monkeypatch, proposal("get_pr_overview"), END)
    t = start(history, "PR #42 · 查看概况", confirm_tools=True)
    assert t["resume"]["kind"] == "needs_number"
    with pytest.raises(QueryError):
        resume(history, t, number=43)
    done = resume(history, t, number=42)
    assert done["status"] == "succeeded", done["detail"]
    assert len(github[1]) == 1


def test_budget_and_backoff(history, github, monkeypatch):
    queue, requests = github
    for _ in range(2):
        queue({}, status=503)
    queue(OVERVIEW)
    model(monkeypatch, first(), END)
    result = start(history)
    assert [
        e["payload"]["delay"] for e in result["events"] if e["kind"] == "read_retry"
    ] == [1, 2], result["detail"]
    assert not result.get("invalidEvidence")
    assert len(requests) == 3 and result["trace"]["remaining"] == 5
    assert agent.retry_delay("GitHub HTTP 429：请至少等待 5 秒后重试。", 0) == 5
    assert agent.retry_delay("GitHub HTTP 403：无权限", 0) is None
    assert checkpoints.window(60, 12, 0, True, 0) == 600
    assert checkpoints.window(60, 20, 300, False, 0) == 40
    assert checkpoints.window(60, 20, 1799, True, 0) == 1


@pytest.mark.parametrize("phase", ["confirmed", "write_dispatched", "evidence"])
def test_crash_before_and_after_dispatch(history, monkeypatch, phase):
    model(
        monkeypatch, proposal("send_message", target_id="desktop", content="crash-test")
    )
    t = start(history, "发送消息到 desktop", full=True)
    # 截取事务刚提交时的磁盘映像，另一个进程按原事件恢复。
    original = history.event
    path = history.path.with_name("snapshot.sqlite")
    import sqlite3
    from contextlib import closing

    def snapshot(*args, **kw):
        ok = original(*args, **kw)
        if args[1] == phase:
            with closing(sqlite3.connect(path)) as dest:
                history._db.backup(dest)
        return ok

    monkeypatch.setattr(history, "event", snapshot)
    assert resume(history, t, "approve")["status"] == "succeeded"
    monkeypatch.setattr(checkpoints.recovery, "owner_exited", lambda *args: True)
    with History(path) as other:
        old = other.get(t["id"])
        assert (
            old["status"]
            == {
                "confirmed": "paused",
                "write_dispatched": "interrupted",
                "evidence": "succeeded",
            }[phase]
        )
        assert bool(old.get("needs_receipt")) == (phase == "write_dispatched")
        if phase == "confirmed":
            with pytest.raises(QueryError):
                resume(other, t, "approve")
            fresh = resume(other, old, "preview", draft="crash-test")
            assert fresh["resume"]["version"] > t["resume"]["version"]
            assert resume(other, fresh, "approve")["status"] == "succeeded"
        else:
            assert len(events(old, "terminal")) == 1
        assert len(notifications.settings(path, {})["records"]) == int(
            phase == "confirmed"
        )


def test_checkpoint_failure_rolls_back(history, github, monkeypatch):
    def fail(*args):
        raise ValueError("test-only")

    monkeypatch.setattr(checkpoints, "save", fail)
    model(monkeypatch, first())
    t = start(history, "PR #42 · 概况", confirm_tools=True)
    assert t["status"] == "failed" and not t.get("resume")
    assert not github[1] and len(events(t, "terminal")) == 1


def test_read_boundary(history, github, monkeypatch):
    import sqlite3
    from contextlib import closing

    path = history.path.with_name("read-boundary.sqlite")
    original = history.event

    def snapshot(*args, **kw):
        ok = original(*args, **kw)
        if args[1] == "tool_result":
            with closing(sqlite3.connect(path)) as dest:
                history._db.backup(dest)
        return ok

    monkeypatch.setattr(history, "event", snapshot)
    github[0](OVERVIEW)
    model(monkeypatch, first(), END, END)
    t = start(history, "PR #42 · 概况")
    monkeypatch.setattr(checkpoints.recovery, "owner_exited", lambda *args: True)
    with History(path) as h:
        old = h.get(t["id"])
        assert old["resume"]["kind"] == "continue"
        done = resume(h, old)
        assert done["status"] == "succeeded" and len(github[1]) == 1


def test_reminder_and_cancel(history, monkeypatch):
    from datetime import UTC, datetime, timedelta

    at = (datetime.now(UTC) + timedelta(minutes=10)).isoformat()
    notifications.settings(
        history.path, {"operation": "preferences", "enabled": True, "catchup": False}
    )
    for action in ("decline", "approve"):
        model(
            monkeypatch,
            proposal(
                "create_reminder",
                target_id="desktop",
                trigger_at=at,
                timezone="UTC",
                content="提醒测试",
            ),
        )
        t = start(history, "创建提醒到 desktop " + at, full=True)
        done = resume(history, t, action)
        assert done["status"] == ("succeeded" if action == "approve" else "cancelled")
    rid = notifications.settings(history.path, {})["records"][0]["id"]
    for action in ("decline", "approve"):
        model(
            monkeypatch,
            proposal("cancel_reminder", target_id="desktop", reminder_id=rid),
        )
        t = start(history, "取消提醒 desktop " + rid, full=True)
        done = resume(history, t, action)
        assert done["status"] == ("succeeded" if action == "approve" else "cancelled")
        assert notifications.settings(history.path, {})["records"][0]["state"] == (
            "cancelled" if action == "approve" else "pending"
        )


@pytest.mark.parametrize("delay", [5, 999])
def test_rate_limit(history, github, monkeypatch, delay):
    import time

    q, requests = github
    q({}, status=429, headers={"Retry-After": str(delay)})
    if delay == 5:
        q(OVERVIEW)
    model(monkeypatch, first(), END)
    start_time = time.monotonic()
    t = start(history, "PR #42 · 概况")
    if delay == 5:
        assert time.monotonic() - start_time >= 5
        assert len(requests) == 2 and t["status"] == "succeeded"
    else:
        assert len(requests) == 1 and "999" in t["detail"]


def test_cancel_backoff(history, github, monkeypatch):
    q, requests = github
    q({}, status=503)
    model(monkeypatch, first())

    async def run():
        outer = asyncio.current_task()

        def progress(run, kind):
            if kind == "read_retry":
                outer.cancel()

        with pytest.raises(asyncio.CancelledError):
            await agent.run_query(
                history, REPO, QUESTION, durable=True, on_step=progress
            )

    asyncio.run(run())
    done = history.get(history.recent()[0]["id"])
    assert done["status"] == "cancelled" and len(requests) == 1
    assert len(events(done, "terminal")) == 1


@pytest.mark.parametrize(
    "case", ["config", "manifest", "offline", "tampered", "owner", "claim"]
)
def test_more_restore_checks(history, github, monkeypatch, case):
    from contextlib import asynccontextmanager

    t, mock = choose(history, github, monkeypatch)
    if case == "config":
        monkeypatch.setenv("LLM_MODEL", "changed")
        with pytest.raises(QueryError, match="配置"):
            resume(history, t, number=SECOND)
    elif case == "manifest":
        original = agent.connect

        @asynccontextmanager
        async def altered(*a, **k):
            async with original(*a, **k) as connection:
                connection[1].modules[0]["tools"][0]["version"] = "incompatible"
                yield connection

        monkeypatch.setattr(agent, "connect", altered)
        done = resume(history, t, number=SECOND)
        assert done["status"] == "failed" and "清单" in done["detail"]
    elif case == "offline":

        @asynccontextmanager
        async def offline(*a, **k):
            raise QueryError("CI 服务未连接。")
            yield

        with monkeypatch.context() as patch:
            patch.setattr(agent, "connect", offline)
            retry = resume(history, t, number=SECOND)
            assert retry["resume"]["deadline"] == t["resume"]["deadline"]
            assert retry["resume"]["version"] > t["resume"]["version"]
        github[0](OTHER)
        github[0]({"jobs": [dict(JOB, run_id=SECOND)]})
        done = resume(history, retry, number=SECOND)
        assert len(github[1]) == 4 and done["trace"]["remaining"] == 5
        return
    elif case == "tampered":
        with history._db as db:
            db.execute(
                "UPDATE events SET payload=replace(payload,?,?) WHERE kind='needs_run'",
                (str(SECOND), "999"),
            )
        with pytest.raises(QueryError):
            resume(history, t, number=999)
    else:
        import time

        from traceable_agent.model_config import resolve_model_config

        reply = {**t["resume"], "id": t["id"], "number": SECOND, "decision": "continue"}
        checkpoints.claim(
            history, reply, "resume", False, resolve_model_config(), time.monotonic()
        )
        if case == "claim":
            monkeypatch.setattr(
                checkpoints.recovery, "owner_exited", lambda *args: True
            )
        with History(history.path) as other:
            assert other.get(t["id"])["status"] == (
                "running" if case == "owner" else "interrupted"
            )
            with pytest.raises(QueryError):
                resume(other, t, number=SECOND)
    assert mock.await_count == 2 and len(github[1]) == 2


@pytest.mark.parametrize(
    "case", ["mode", "generation", "dispatch_fail", "after_cancel"]
)
def test_more_write_guards(history, monkeypatch, case):
    model(
        monkeypatch,
        proposal("send_message", target_id="desktop", content="no-delivery"),
    )
    t = start(history, "发送消息到 desktop", full=True)
    if case == "mode":
        with pytest.raises(QueryError):
            asyncio.run(
                agent.run_query(
                    history,
                    "",
                    "",
                    resume={**t["resume"], "id": t["id"], "decision": "approve"},
                    thread_id="resume",
                )
            )
    elif case == "generation":
        with notifications.store(history.path) as db:
            db.execute("UPDATE destinations SET generation='new' WHERE id='desktop'")
        assert resume(history, t, "approve")["status"] == "failed"
    elif case == "dispatch_fail":
        with history._db as db:
            db.execute(
                """CREATE TEMP TRIGGER refuse BEFORE INSERT ON events WHEN new.kind='write_dispatched'
                BEGIN SELECT RAISE(ABORT,'fixture failure'); END"""
            )
        done = resume(history, t, "approve")
        assert done["status"] == "failed" and not events(done, "write_dispatched")
    else:
        execute = registry.execute_write

        async def cancelled(*args):
            async def send(op):
                raise asyncio.CancelledError

            return await execute(*args[:-1], send)

        monkeypatch.setattr(registry, "execute_write", cancelled)
        with pytest.raises(asyncio.CancelledError):
            resume(history, t, "approve")
        done = history.get(t["id"])
        assert done["status"] == "cancelled" and done["needs_receipt"]
        with pytest.raises(QueryError):
            history.reconcile(t["id"])
    assert not notifications.settings(history.path, {})["records"]


def test_more_timing(history, github, monkeypatch):
    import time

    t, _ = choose(history, github, monkeypatch)
    state = checkpoints.load(history._db, t["id"])
    state.update(limit=60, used=12, waited=0, since=time.time() - 300)
    state.update(deadline=state["since"] + 600)
    with history._db as db:
        checkpoints.save(db, t["id"], state, True)
    before = time.monotonic()
    _, state = checkpoints.claim(
        history,
        {**t["resume"], "id": t["id"], "number": SECOND, "decision": "continue"},
        "resume",
        False,
        agent.resolve_model_config(),
        before,
    )
    assert state["limit"] - state["used"] - 8 == 40
    assert 1499.9 < checkpoints.TOTAL_WAIT - state["waited"] < 1500.1
    assert checkpoints.window(60, 20, 1800, True, 10) == 10


@pytest.mark.parametrize(
    "case", ["batch", "persistent", "over", "invalid", "duplicate"]
)
def test_more_budget(history, github, monkeypatch, case):
    q, requests = github
    if case == "batch":
        pair = first()
        pair["tool_calls"].extend(proposal("list_pr_files", pr_number=42)["tool_calls"])
        q(OVERVIEW, path=f"/repos/{REPO}/pulls/42")
        q([], path=f"/repos/{REPO}/pulls/42/files")
        model(
            monkeypatch,
            pair,
            proposal("send_message", target_id="desktop", content="review"),
        )
        t = start(history, "PR #42 · 列出 CI 运行，把摘要发给 desktop", full=True)
        assert t["status"] == "paused", t["detail"]
        assert t["resume"]["remaining"] == 5
        done = resume(history, t, "decline")
        assert (
            len(requests) == 2
            and done["trace"]["remaining"] == 5
            and not events(done, "write_dispatched")
        )
        return
    if case == "persistent":
        for _ in range(3):
            q({}, status=503)
        model(monkeypatch, first())
        count = 3
    elif case == "over":
        batch = first()
        batch["tool_calls"] *= 9
        model(monkeypatch, batch)
        count = 0
    elif case == "duplicate":
        q(OVERVIEW)
        model(monkeypatch, first(), first())
        count = 1
    else:
        model(monkeypatch, proposal("get_pr_overview", pr_number=77))
        count = 0
    t = start(history)
    assert t["status"] == "failed" and len(requests) == count
    assert (
        t["trace"]["remaining"]
        == {"over": 0, "persistent": 5, "invalid": 7, "duplicate": 6}[case]
    )


def test_more_export(history, github, monkeypatch):
    from test_local_data import manage

    t, _ = choose(history, github, monkeypatch)
    path = manage(history, "export")["path"]
    with History(history.path.with_name("merged.sqlite3")) as destination:
        assert (
            manage(destination, "import", source=str(path), policy="skip")["tasks"] == 1
        )
        imported = destination.recent()[0]
        assert imported["status"] == "interrupted"
        assert not destination.get(imported["id"]).get("resume")
    assert history.get(t["id"])["status"] == "paused"


def test_parallel_out_of_order(history, github, monkeypatch):
    pair = first()
    pair["tool_calls"].extend(proposal("list_pr_files", pr_number=42)["tool_calls"])
    github[0](OVERVIEW)
    github[0]([])
    model(
        monkeypatch,
        pair,
        proposal("send_message", target_id="desktop", content="review"),
    )
    overview_ready = asyncio.Event()
    files_done = asyncio.Event()
    original = agent.call_tool

    async def delayed(session, name, arguments, **options):
        if name == "get_pr_overview":
            result = await original(session, name, arguments, **options)
            overview_ready.set()
            await asyncio.wait_for(files_done.wait(), 3)
            return result
        await asyncio.wait_for(overview_ready.wait(), 3)
        result = await original(session, name, arguments, **options)
        files_done.set()
        return result

    monkeypatch.setattr(agent, "call_tool", delayed)
    t = start(history, "PR #42 · 列出 CI 运行，把摘要发给 desktop", full=True)
    assert t["status"] == "paused", t["detail"]
    assert [e["tool"] for e in events(t, "tool_result")] == [
        "list_pr_files",
        "get_pr_overview",
    ]
    assert not t.get("invalidEvidence")
    with History(history.path) as reopened:
        done = resume(reopened, t, "decline")
    assert len(github[1]) == 2 and len(events(done, "tool_request")) == 2
    assert done["trace"]["remaining"] == 5 and not events(done, "write_dispatched")

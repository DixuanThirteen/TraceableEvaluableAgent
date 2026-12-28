"""经真实 stdio 审批并回查独立的桌面收件箱。"""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from test_ci import JOB, RID, RUN, TARGET, proposal
from test_ci import history as history  # noqa: PLC0414
from test_repository import REPO
from test_repository import github as github  # noqa: PLC0414

from traceable_agent import agent
from traceable_agent import notifications as n
from traceable_agent.catalog import QueryError
from traceable_agent.services import catalog_modules


def test_six_services():
    for full, count in [(True, 24), (False, 19)]:
        modules = asyncio.run(catalog_modules(full))
        assert not any(m["issues"] for m in modules)
        assert len({t["name"] for m in modules for t in m["tools"]}) == count
        assert sum(t["readOnly"] for m in modules for t in m["tools"]) == 19
        if full:
            assert {m["id"]: len(m["tools"]) for m in modules} == {
                "repo": 7,
                "ci": 4,
                "deps": 3,
                "release": 4,
                "docs": 3,
                "notify": 3,
            }


def ask(history, monkeypatch, question, steps, approve=True, target=None, full=True):
    monkeypatch.setattr(agent, "complete", AsyncMock(side_effect=steps))
    confirm = AsyncMock(return_value=approve)
    task = asyncio.run(
        agent.run_query(
            history, REPO, question, target=target, full=full, approve_write=confirm
        )
    )
    return task, confirm


def records(history):
    return n.settings(history.path, {})["records"]


def test_ci_delivery_and_replay(history, github, monkeypatch):
    queue, _ = github
    queue(RUN)
    queue({"jobs": [JOB]})
    task, approval = ask(
        history,
        monkeypatch,
        "检查 CI 失败，把摘要发给 desktop",
        [
            proposal("list_run_jobs", run_id=RID),
            proposal("send_message", target_id="desktop", content="unit 测试失败"),
        ],
        target=TARGET,
    )
    assert task["status"] == "succeeded", task["detail"]
    assert not task.get("needs_receipt") and not task.get("invalidEvidence")
    preview = approval.await_args.args[-1]
    (row,) = records(history)
    assert row["body"] == preview["content"] and "https://github.com/" in row["body"]
    assert row["source_task"] == task["id"] and row["receipt"] == row["id"]


def test_send_duplicate_decline_and_mode(history, monkeypatch):
    def send(**kw):
        return ask(
            history,
            monkeypatch,
            "发送消息到 desktop",
            [proposal("send_message", target_id="desktop", content="本机验收")],
            **kw
        )

    assert send(approve=False)[0]["status"] == "cancelled"
    assert send(full=False)[0]["status"] == "failed"
    assert not records(history)
    first, _ = send()
    assert first["status"] == "succeeded", first["detail"]
    assert send()[0]["status"] == "failed"
    assert len(records(history)) == 1


def create(history, monkeypatch, content="复查"):
    at = (datetime.now(UTC) + timedelta(minutes=5)).isoformat()
    n.settings(
        history.path, {"operation": "preferences", "enabled": True, "catchup": False}
    )
    task, approval = ask(
        history,
        monkeypatch,
        "创建提醒到 desktop " + at,
        [
            proposal(
                "create_reminder",
                target_id="desktop",
                content=content,
                trigger_at=at,
                timezone="UTC",
            )
        ],
    )
    assert task["status"] == "succeeded", task["detail"]
    assert "自动发送" in approval.await_args.args[-1]["impact"]
    return records(history)[0]["id"]


def test_due_after_restart_and_cancel(history, monkeypatch):
    first = create(history, monkeypatch)
    second = create(history, monkeypatch, "另一条")

    def cancel(rid):
        return ask(
            history,
            monkeypatch,
            "取消提醒 desktop " + rid,
            [proposal("cancel_reminder", target_id="desktop", reminder_id=rid)],
        )[0]

    for _ in range(2):
        task = cancel(second)
        assert task["status"] == "succeeded" and not task.get("needs_receipt"), task[
            "detail"
        ]
    with n.store(history.path) as db:
        due = db.execute("SELECT max(due) FROM messages").fetchone()[0]
    with monkeypatch.context() as patch:
        patch.setattr(n.time, "time", lambda: due + 1)
        assert n.tick(history.path)
        assert not n.tick(history.path)
    assert cancel(first)["status"] == "failed"
    rows = {row["id"]: row for row in records(history)}
    assert rows[first]["body"] == "复查" and rows[first]["state"] == "delivered"
    assert rows[second]["state"] == "cancelled" and rows[second]["body"] is None


@pytest.mark.parametrize("failure", ["missed", "modified", "disabled"])
def test_stale_reminders_never_deliver(history, monkeypatch, failure):
    create(history, monkeypatch)
    if failure == "disabled":
        n.settings(
            history.path,
            {"operation": "preferences", "enabled": False, "catchup": False},
        )
    with n.store(history.path) as db:
        due = db.execute("SELECT due FROM messages").fetchone()[0]
        if failure == "modified":
            db.execute("UPDATE messages SET content='更换内容'")
    monkeypatch.setattr(n.time, "time", lambda: due + 65)
    n.tick(history.path)
    assert records(history)[0]["state"] == (
        "missed" if failure == "missed" else "blocked"
    )


def test_target_and_zone_guards():
    with pytest.raises(ValueError):
        n.bind(
            "send_message",
            {"target_id": "other", "content": "x"},
            {"repository": REPO},
            "发送到 desktop",
        )
    with pytest.raises(QueryError):
        n.trigger(
            {"trigger_at": "2030-01-01T10:00:00+00:00", "timezone": "Asia/Shanghai"}
        )
    assert (
        n.trigger(
            {"trigger_at": "2030-01-01T10:00:00+08:00", "timezone": "Asia/Shanghai"}
        )
        > 0
    )
    assert n.requested("文档里怎么发送消息到 desktop") is None
    assert n.requested("不要发送消息到 desktop") is None
    assert n.requested("请勿发送消息到 desktop") is None
    with pytest.raises(ValueError):
        n.bind(
            "send_message",
            {"target_id": "team", "content": "team 更新"},
            {"repository": REPO},
            "发送到 desktop，内容为 team 更新",
        )


def queued(history, due, text):
    task = history.start(REPO, "创建提醒 desktop")
    with n.store(history.path) as db:
        db.execute("UPDATE preferences SET enabled=1")
        generation = db.execute("SELECT generation FROM destinations").fetchone()[0]
    args = {
        "repository": REPO,
        "source_task": task,
        "target_id": "desktop",
        "generation": generation,
        "content": text,
        "trigger_at": due.isoformat(),
        "timezone": "UTC",
        "catchup": False,
        "evidence": "",
    }
    audit = {
        "id": task,
        "name": "create_reminder",
        "target": "desktop",
        "repository": REPO,
        "source_task": task,
        "digest": n.digest(args),
    }
    history.event(
        task, "validated", {"repository": REPO, "mode": "full", "notify": True}, 0
    )
    history.event(task, "confirmed", audit, 1)
    history.event(task, "write_dispatched", audit, 2)
    receipt = n.execute(history.path, "create_reminder", args, task)
    history.event(task, "evidence", dict(type="receipt", **{**audit, **receipt}), 3)
    return task


def test_worker_drains_simultaneous_reminders(history, monkeypatch):
    due = datetime.now(UTC) + timedelta(minutes=2)
    for i in range(36):
        task = queued(history, due, str(i))
        history.finish(task, "succeeded", "已登记", 4)
    clock = [due.timestamp()]
    monkeypatch.setattr(n.sys, "argv", ["reminders", str(history.path)])
    monkeypatch.setattr(n.time, "time", lambda: clock[0])
    monkeypatch.setattr(
        n.time, "sleep", lambda delay: clock.__setitem__(0, clock[0] + delay)
    )
    n.worker()
    assert {r["body"] for r in records(history)} == {str(i) for i in range(36)}


def test_due_before_history_finalized(history, monkeypatch):
    due = datetime.now(UTC) + timedelta(minutes=2)
    first = queued(history, due, "等待任务写入")
    other = queued(history, due, "正常任务")
    history.finish(other, "succeeded", "已登记", 4)
    monkeypatch.setattr(n.time, "time", lambda: due.timestamp() + 1)
    for _ in range(2):
        n.tick(history.path)
    assert {r["state"] for r in records(history)} == {"pending", "delivered"}
    history.finish(first, "succeeded", "已登记", 4)
    n.tick(history.path)
    assert {r["body"] for r in records(history)} == {"正常任务", "等待任务写入"}


def test_changed_after_claim_never_sent(history, monkeypatch):
    due = datetime.now(UTC) + timedelta(minutes=2)
    task = queued(history, due, "确认正文")
    history.finish(task, "succeeded", "已登记", 4)
    monkeypatch.setattr(n.time, "time", lambda: due.timestamp() + 1)
    original = n.deliver

    def changed(*args):
        with n.store(history.path) as db:
            db.execute("UPDATE messages SET content='未经审批'")
        return original(*args)

    monkeypatch.setattr(n, "deliver", changed)
    n.tick(history.path)
    assert records(history)[0]["body"] != "未经审批"


def test_incompatible_import_keeps_receipt_hold(history):
    task = history.start(REPO, "创建提醒 desktop")
    history.event(
        task,
        "validated",
        {"mode": "full", "notify": True, "target": {"kind": "repository"}},
        0,
    )
    history.event(
        task,
        "write_dispatched",
        {
            "id": "op",
            "target": "desktop",
            "name": "rerun_job",
            "repository": REPO,
            "run_id": 1,
            "job_id": 2,
            "attempt": 1,
        },
        1,
    )
    history.finish(task, "failed", "异常回执", 2)
    assert history.get(task)["needs_receipt"]


def test_approved_reminder_two_real_workers(history, monkeypatch):
    import subprocess
    import sys
    from contextlib import ExitStack

    n.settings(
        history.path, {"operation": "preferences", "enabled": True, "catchup": True}
    )
    at = (datetime.now(UTC) + timedelta(seconds=8)).isoformat()
    task, _ = ask(
        history,
        monkeypatch,
        "创建发布复查提醒 desktop " + at,
        [
            proposal(
                "create_reminder",
                target_id="desktop",
                content="复查发布结果",
                trigger_at=at,
                timezone="UTC",
            )
        ],
    )
    assert task["status"] == "succeeded", task["detail"]
    cmd = [
        sys.executable,
        "-I",
        "-m",
        "traceable_agent.notifications",
        "reminders",
        str(history.path),
    ]
    with ExitStack() as stack:
        workers = [
            stack.enter_context(
                subprocess.Popen(
                    cmd, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                )
            )
            for _ in range(2)
        ]
        for worker in workers:
            assert worker.wait(timeout=22) == 0
    (row,) = records(history)
    assert row["state"] == "delivered" and row["body"] == "复查发布结果"
    assert not n.tick(history.path)


def test_cancel_rejects_changed_id_missing_and_expired_proof(history, monkeypatch):
    from time import monotonic

    from traceable_agent.approval import Operation, canonical
    from traceable_agent.services import tool_session

    first = create(history, monkeypatch, "A")
    second = create(history, monkeypatch, "B")
    with n.store(history.path) as db:
        original = db.execute("SELECT * FROM messages WHERE id=?", (first,)).fetchone()
    args = {
        k: original[k] for k in ("repository", "source_task", "target_id", "generation")
    }
    args["reminder_id"] = first

    async def verify():
        async with tool_session(full=True, notify=history.path) as (session, _):
            name = "cancel_reminder"
            mcp, key = session._connections[name]

            def proof(deadline):
                return Operation(
                    "task", "one", name, canonical(args), "notify:write", deadline
                ).proof(key)

            assert (await mcp.call_tool(name, args)).isError
            assert (await mcp.call_tool(name, args, meta=proof(0))).isError
            altered = {**args, "reminder_id": second}
            assert (
                await mcp.call_tool(name, altered, meta=proof(monotonic() + 60))
            ).isError

    asyncio.run(verify())
    assert [r["state"] for r in records(history)] == ["pending", "pending"]


def test_destination_change_invalidates_approval(history, monkeypatch):
    async def approve(*_):
        with n.store(history.path) as db:
            db.execute("UPDATE destinations SET generation=lower(hex(randomblob(16)))")
        return True

    monkeypatch.setattr(
        agent,
        "complete",
        AsyncMock(
            return_value=proposal("send_message", target_id="desktop", content="hello")
        ),
    )
    task = asyncio.run(
        agent.run_query(
            history, REPO, "发送消息到 desktop", full=True, approve_write=approve
        )
    )
    assert task["status"] == "failed" and not records(history)
    assert not any(e["kind"] == "write_dispatched" for e in task["events"])


def test_unknown_delivery_is_never_retried(history, monkeypatch):
    with n.store(history.path) as db:
        db.execute("INSERT INTO destinations VALUES('team','群',?,NULL)", ("d" * 32,))
    args = {
        "repository": REPO,
        "target_id": "team",
        "generation": "d" * 32,
        "source_task": "a" * 32,
        "content": "test",
        "evidence": "",
    }

    def lost(*_):
        raise TimeoutError

    monkeypatch.setattr(n, "send_feishu", lost)
    receipt = n.execute(history.path, "send_message", args, "op")
    assert receipt["delivery"] == "unknown"
    with pytest.raises(QueryError):
        n.execute(history.path, "send_message", args, "again")
    assert not n.tick(history.path)


def test_feishu_signed_transport_and_restricted_target(monkeypatch, history):
    import json
    from unittest.mock import MagicMock

    hook = "https://open.feishu.cn/open-apis/bot/v2/hook/" + "a" * 32
    with pytest.raises(QueryError):
        n.settings(
            history.path,
            {
                "operation": "save",
                "target_id": "group",
                "label": "群",
                "hook": "https://other.invalid",
                "key": "",
            },
        )
    monkeypatch.setattr(n, "protect", lambda data, _: data)
    client = MagicMock()
    client.getresponse.return_value.status = 200
    client.getresponse.return_value.read.return_value = b'{"code":0}'
    monkeypatch.setattr(n.http.client, "HTTPSConnection", lambda host, timeout: client)
    assert n.send_feishu(json.dumps([hook, "private"]), "测试") == (
        "accepted",
        "Feishu code=0",
    )
    payload = json.loads(client.request.call_args.args[2])
    assert (
        payload["content"]["text"] == "测试"
        and payload["sign"]
        and "private" not in str(payload)
    )
    client.getresponse.return_value.read.return_value = b'{"code":19022}'
    assert n.send_feishu(json.dumps([hook, ""]), "测试")[0] == "failed"

"""CI 工具的真实 stdio 协议、来源约束、审批签名和任务回执。"""

import asyncio
import json
from time import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_repository import COMMIT, DATE, PR, REPO, SHA
from test_repository import github as github  # noqa: PLC0414 - 共享本机 GitHub 夹具。

from traceable_agent import agent, ci
from traceable_agent.approval import Operation, canonical
from traceable_agent.catalog import QueryError
from traceable_agent.history import History
from traceable_agent.services import call_tool, tool_session
from traceable_agent.validation import repository_call, valid_result

RID = 12345678901
JID = 99999999999
RUN = {
    "id": RID,
    "run_attempt": 2,
    "head_sha": SHA,
    "head_branch": "main",
    "name": "build",
    "path": ".github/workflows/build.yml",
    "workflow_id": 888,
    "status": "completed",
    "conclusion": "failure",
}
STEP = {
    "number": 2,
    "name": "test",
    "started_at": "2026-01-01T00:00:00Z",
    "completed_at": "2026-01-01T00:00:05Z",
    "status": "completed",
    "conclusion": "failure",
}
JOB = {
    "id": JID,
    "run_id": RID,
    "run_attempt": 2,
    "head_sha": SHA,
    "name": "unit",
    "status": "completed",
    "conclusion": "failure",
    "steps": [STEP],
}
TARGET = {"kind": "run", "value": str(RID), "repository": REPO, "sha": SHA}
ARGS = {"repository": REPO, "run_id": RID, "job_id": JID, "attempt": 2, "head_sha": SHA}


def test_ci_service(github):
    queue, requests = github

    async def test():
        async with tool_session(ci=True) as (session, tools):
            assert len(tools) == 10 and "rerun_job" not in session.tools
            assert not session.modules[1]["issues"]

            async def read(name, **args):
                return await call_tool(session, name, {"repository": REPO, **args})

            queue({"workflow_runs": [RUN]}, more=True)
            runs = await read(
                "list_runs",
                branch="main",
                workflow="build.yml",
                head_sha=SHA,
                status="failure",
            )
            assert runs["meta"]["next_page"] == 2
            assert runs["runs"][0]["run_id"] == RID
            assert requests[-1].path.endswith("/actions/workflows/build.yml/runs")
            assert "head_sha=" + SHA in requests[-1].query
            queue({"workflow_runs": []})
            assert not (await read("list_runs", page=2))["runs"]
            queue(RUN)
            queue(
                {
                    "jobs": [
                        dict(
                            JOB,
                            check_run_url=f"https://api.github.com/repos/{REPO}/check-runs/44",
                        ),
                        dict(JOB, id=2, conclusion="cancelled"),
                        dict(JOB, id=3, conclusion="skipped"),
                    ]
                },
                more=True,
            )
            queue(
                [
                    {
                        "path": "test",
                        "start_line": 1,
                        "annotation_level": "failure",
                        "message": "password=synthetic-private",
                    }
                ]
            )
            data = await read("list_run_jobs", run_id=RID, attempt=2, failed_only=True)
            assert requests[-3].path.endswith(f"/runs/{RID}/attempts/2")
            assert requests[-2].path.endswith("/attempts/2/jobs")
            assert len(data["jobs"]) == 1 and data["meta"]["next_page"] == 2
            assert data["jobs"][0]["steps"][0]["seconds"] == 5
            assert data["jobs"][0]["annotations"][0]["message"] == "[REDACTED]"
            assert not valid_result(
                "list_run_jobs", {"repository": REPO, "run_id": 55}, data
            )
            # 即使仓库授权有效，本页只有成功作业时也不得把重跑入口交给模型。
            queue(dict(RUN, conclusion="success"))
            queue({"jobs": [dict(JOB, conclusion="success")]})
            success = await read("list_run_jobs", run_id=RID)
            assert not valid_result(
                "list_run_jobs",
                {"repository": REPO, "run_id": RID},
                {**success, "can_request_rerun": True},
            )
            queue(RUN)
            queue({"jobs": []})
            assert not (await read("list_run_jobs", run_id=RID, page=2))["jobs"]
            for status, expected in [
                (403, "forbidden"),
                (410, "expired"),
                (404, "missing_or_expired"),
                (204, "empty"),
                (500, "unavailable"),
            ]:
                queue(JOB)
                queue({"message": "synthetic-private"}, status=status)
                log = await read("get_job_log_excerpt", job_id=JID, step=2)
                assert log["log"]["status"] == expected
                assert "synthetic-private" not in str(log)
            for name, args in [
                ("list_runs", {"workflow": "../run.yml"}),
                ("list_run_jobs", {"run_id": 0}),
                ("get_job_log_excerpt", {"job_id": 2, "step": 0}),
            ]:
                with pytest.raises(QueryError):
                    await read(name, **args)
            for name, args in [
                ("list_runs", {}),
                ("list_run_jobs", {"run_id": RID}),
                ("get_job_log_excerpt", {"job_id": JID, "step": 1}),
            ]:
                queue({}, status=403)
                with pytest.raises(QueryError, match="403"):
                    await read(name, **args)
            queue(RUN)
            queue({"jobs": [dict(JOB, run_attempt=1)]})
            with pytest.raises(QueryError):
                await read("list_run_jobs", run_id=RID)
        async with tool_session(ci=True, full=True) as (session, tools):
            assert len(tools) == 11
            assert [
                t["function"]["parameters"]["required"]
                for t in tools
                if t["function"]["name"] == "rerun_job"
            ] == [["job_id"]]
            with pytest.raises(QueryError):
                await session.call_tool("rerun_job", ARGS)
            conn, key = session._connections["rerun_job"]

            async def submit(args, proof):
                return await conn.call_tool("rerun_job", args, meta=proof)

            op = Operation(
                "test",
                "b" * 64,
                "rerun_job",
                canonical(ARGS),
                "actions:write",
                int(time() * 1000) + 10000,
            )
            assert (await submit(ARGS, {})).isError
            assert (await submit(dict(ARGS, attempt=3), op.proof(key))).isError
            refusal = await submit(ARGS, op.proof(key))
            assert not refusal.isError, refusal.content
            assert refusal.structuredContent["status"] == "failed"
            assert "令牌" in refusal.structuredContent["reason"]
            assert (await submit(ARGS, op.proof(key))).isError

    asyncio.run(test())


def proposal(name, **args):
    return {
        "role": "assistant",
        "tool_calls": [
            {
                "id": "request-" + name,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
        ],
    }


@pytest.fixture
def history(monkeypatch, tmp_path):
    monkeypatch.setenv("LLM_API_KEY", "synthetic-secret")
    monkeypatch.setenv("LLM_BASE_URL", "https://mock.test")
    monkeypatch.setenv("LLM_MODEL", "offline")
    with History(tmp_path / "history.sqlite") as db:
        yield db


def test_run_and_commit_chain(github, history, monkeypatch):
    queue, _ = github
    queue(RUN)
    queue({"jobs": [JOB]})
    queue(JOB)
    queue({}, status=403)
    queue(COMMIT)
    monkeypatch.setattr(
        agent,
        "complete",
        AsyncMock(
            side_effect=[
                proposal("list_run_jobs", run_id=RID),
                proposal("get_job_log_excerpt", job_id=JID, step=2),
                proposal("get_commit", sha=SHA),
                {"content": "日志权限不足，已核对提交。"},
            ]
        ),
    )
    task = asyncio.run(
        agent.run_query(
            history, REPO, "查看失败步骤和日志，结合提交解释", target=TARGET
        )
    )
    assert task["status"] == "succeeded", task["detail"]
    assert task["target"] == TARGET
    assert not task.get("invalidEvidence")
    assert len([e for e in task["events"] if e["kind"] == "tool_result"]) == 3


def test_pr_failure_chain_in_history(github, history, monkeypatch):
    queue, requests = github
    queue(
        {
            **PR,
            "head": {"ref": "topic", "sha": SHA},
            "base": {"ref": "main", "sha": "b" * 40},
            "created_at": DATE,
            "updated_at": DATE,
            "commits": 1,
            "comments": 0,
            "changed_files": 2,
            "additions": 4,
            "deletions": 3,
        }
    )
    queue({"workflow_runs": [RUN]})
    queue(RUN)
    queue({"jobs": [JOB]})
    queue(JOB)
    queue({}, status=410)
    queue(COMMIT)
    monkeypatch.setattr(
        agent,
        "complete",
        AsyncMock(
            side_effect=[
                proposal("get_pr_overview", pr_number=42),
                proposal("list_runs", status="failure"),
                proposal("list_run_jobs", run_id=RID, attempt=2),
                proposal("get_job_log_excerpt", job_id=JID, step=2),
                proposal("get_commit", sha=SHA),
                {"content": "CI 失败。日志已过期。"},
            ]
        ),
    )
    task = asyncio.run(agent.run_query(history, REPO, "PR #42 的 CI 为什么失败？"))
    assert task["status"] == "succeeded", task["detail"]
    assert "head_sha=" + SHA in requests[1].query
    assert not task.get("invalidEvidence")
    assert len([e for e in task["events"] if e["kind"] == "tool_result"]) == 5
    assert task["events"][0]["payload"]["ci"]


def test_follow_only_new_attempt(monkeypatch):
    phases = []
    run = SimpleNamespace(
        remaining=6,
        started=ci.monotonic(),
        limit=180,
        record=lambda name, payload: phases.append(name),
    )
    receipt = {
        "target": ci.job_source(REPO, RID, JID),
        "run_id": RID,
        "attempt": 2,
        "sha": SHA,
    }

    def data(attempt, status, conclusion=None):
        return {
            "run": {
                "sha": SHA,
                "attempt": attempt,
                "url": f"run/attempts/{attempt}",
                "status": status,
                "conclusion": conclusion,
            }
        }

    monkeypatch.setattr(ci.asyncio, "sleep", AsyncMock())
    read = AsyncMock(
        side_effect=[
            data(2, "completed", "failure"),
            data(3, "queued"),
            data(3, "in_progress"),
            data(3, "completed", "success"),
        ]
    )
    answer = asyncio.run(ci.follow(run, receipt, read))
    assert phases == [
        "rerun_accepted",
        "rerun_waiting",
        "rerun_running",
        "rerun_completed",
    ]
    assert "结论为成功" in answer and "attempts/3" in answer
    read = AsyncMock(return_value=data(4, "completed", "success"))
    answer = asyncio.run(ci.follow(run, receipt, read))
    assert "成功" not in answer and "单独核对" in answer


def test_no_approval_for_unselected_or_ambiguous_jobs():
    proposal = json.dumps({"job_id": JID})
    job = {
        "job_id": JID,
        "name": "unit",
        "status": "completed",
        "conclusion": "failure",
    }
    result = {
        "jobs": [job, {**job, "job_id": 9, "name": "deploy"}],
        "can_request_rerun": True,
        "run": {"run_id": RID, "sha": SHA, "attempt": 2},
        "meta": {},
    }
    for prompt in ["重跑", "只看日志", "不要重跑 unit", "重跑 deploy"]:
        with pytest.raises(ValueError):
            repository_call("rerun_job", proposal, TARGET, prompt, [result])
    assert repository_call("rerun_job", proposal, TARGET, "重跑 unit", [result]) == ARGS
    result["can_request_rerun"] = False
    with pytest.raises(ValueError):
        repository_call("rerun_job", proposal, TARGET, "重跑 unit", [result])


@pytest.mark.parametrize(
    "prompt",
    [
        "这个 PR 的检查为什么失败？",
        "构建怎么没过？",
        "失败的作业有哪些？",
        "Why did the checks fail?",
    ],
)
def test_ci_prompt_without_acronym(prompt):
    assert ci.requested(prompt, None)
    assert not ci.requested("检查这个 PR 的说明和评论", None)


def test_pr_requires_verified_sha():
    target = {"repository": REPO, "kind": "pr", "value": "9"}
    with pytest.raises(ValueError):
        repository_call("list_runs", "{}", target, "CI", [])
    p = [{"overview": {"head_sha": SHA}}]
    assert repository_call("list_runs", "{}", target, "CI", p)["head_sha"] == SHA
    with pytest.raises(ValueError):
        repository_call(
            "list_runs", json.dumps({"head_sha": "f" * 40}), target, "CI", p
        )
    assert (
        repository_call("get_commit", json.dumps({"sha": SHA[:7]}), target, "CI", p)[
            "sha"
        ]
        == SHA
    )
    with pytest.raises(ValueError):
        repository_call("list_run_jobs", '{"run_id":9}', target, "CI", p)
    with pytest.raises(ValueError):
        repository_call("rerun_job", '{"job_id":1}', TARGET, "重跑", [])


@pytest.mark.parametrize(
    "outcome", ["success", "failure", "decline", "unknown", "forbidden", "poll_error"]
)
@pytest.mark.parametrize("durable", [False, True])
def test_approval_and_tracking(github, history, monkeypatch, outcome, durable):
    queue, requests = github
    queue(RUN)
    queue({"jobs": [JOB, dict(JOB, id=22, name="publish", conclusion="skipped")]})
    if outcome == "poll_error":
        queue({}, status=403)
    if outcome in ("success", "failure"):
        queue(dict(RUN, run_attempt=3, conclusion=outcome))
        queue({"jobs": []})
    monkeypatch.setattr(
        agent,
        "complete",
        AsyncMock(
            side_effect=[
                proposal("list_run_jobs", run_id=RID),
                proposal("rerun_job", job_id=JID),
            ]
        ),
    )
    sent = []

    async def approve(run, audit, preview):
        assert SHA in preview["content"] and "publish" in preview["content"]
        assert str(JID) in preview["target"]
        return outcome != "decline"

    # 模拟有写权限的 GitHub 回执，实际走匿名的回环读取。POST 和授权复核由 Rust 单测覆盖。
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def connect(*args, **kwargs):
        async with tool_session(ci=True, full=True) as (session, tools):
            conn, _ = session._connections["rerun_job"]
            original = conn.call_tool

            async def call(name, arguments, **kw):
                if name != "rerun_job":
                    result = await original(name, arguments, **kw)
                    if name == "list_run_jobs":
                        result.structuredContent["can_request_rerun"] = any(
                            j["conclusion"] == "failure"
                            for j in result.structuredContent["jobs"]
                        )
                    return result
                sent.append(arguments)
                assert arguments == ARGS
                if outcome == "unknown":
                    raise ConnectionError
                receipt = {
                    "repository": REPO,
                    "target": ci.job_source(REPO, RID, JID),
                    "id": kw["meta"]["id"],
                    "run_id": RID,
                    "attempt": 2,
                    "job_id": JID,
                    "sha": SHA,
                    "name": name,
                    "status": "failed" if outcome == "forbidden" else "accepted",
                }
                return SimpleNamespace(isError=False, structuredContent=receipt)

            monkeypatch.setattr(conn, "call_tool", call)
            yield None, session, tools

    monkeypatch.setattr(agent, "connect", connect)
    task = asyncio.run(
        agent.run_query(
            history,
            REPO,
            "重跑失败作业 unit",
            target=TARGET,
            full=True,
            github_token="test-only",
            approve_write=approve,
            durable=durable,
        )
    )
    if durable:
        assert task["status"] == "paused" and not sent, task["detail"]
        info = task["resume"]
        task = asyncio.run(
            agent.run_query(
                history,
                "",
                "",
                full=True,
                github_token="test-only",
                resume={
                    "id": task["id"],
                    "version": info["version"],
                    "interaction": info["interaction"],
                    "decision": "decline" if outcome == "decline" else "approve",
                },
            )
        )
    assert len(sent) == (0 if outcome == "decline" else 1), task["detail"]
    assert bool(task.get("needs_receipt")) == (outcome == "unknown"), task["detail"]
    assert not task.get("invalidEvidence")
    assert "signature" not in str(task) and "test-only" not in str(task)
    if outcome in ("success", "failure"):
        assert task["status"] == "succeeded" and "/attempts/3" in task["detail"]
        assert ("结论为成功" if outcome == "success" else "结论为失败") in task[
            "detail"
        ]
        assert len(requests) == 4
    elif outcome == "poll_error":
        assert task["status"] == "failed" and "已受理" in task["detail"]
    elif outcome == "decline":
        assert task["status"] == "cancelled"
    else:
        assert task["status"] == "failed"

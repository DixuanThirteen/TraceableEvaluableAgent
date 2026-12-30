"""L01–L04 的本地 GitHub、MCP、Agent 与历史回放。"""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from test_ci import history as history  # noqa: PLC0414
from test_ci import proposal
from test_repository import DATE, REPO, SHA, URL
from test_repository import github as github  # noqa: PLC0414

from traceable_agent import agent, release
from traceable_agent.approval import execute_write
from traceable_agent.catalog import RELEASE_NAMES, QueryError
from traceable_agent.services import call_tool, tool_session
from traceable_agent.validation import repository_call, valid_result

BASE = "b" * 40
ARGS = {"repository": REPO, "base_sha": BASE, "target_sha": SHA}
TARGET = {"repository": REPO, "kind": "commit", "value": SHA, "sha": SHA}
WRITE = {
    "target_sha": SHA,
    "tag": "v2",
    "visibility": "draft",
    "body": "初稿",
    "title": "新版",
}
QUESTION = "为当前提交创建远端草稿 v2"
LISTING = {
    "repository": REPO,
    "releases": [],
    "tag": "v2",
    "tag_sha": None,
    "source_url": URL + "/releases",
    "first_release": True,
    "missing": [],
    "incomplete": False,
    "meta": {"page": 1, "next_page": None, "version": "0.2.4", "fetched_at": DATE},
}


def test_release_range_and_bound_history(github, history, monkeypatch):
    queue, _ = github
    target = {
        "kind": "range",
        "value": "v2",
        "base": "v1",
        "valueKind": "tag",
        "baseKind": "tag",
        "repository": REPO,
        "base_sha": BASE,
        "sha": SHA,
    }
    params = {"base_sha": BASE, "target_sha": SHA}
    queue(
        {
            "base_commit": {"sha": BASE},
            "status": "ahead",
            "total_commits": 2,
            "commits": [
                {"sha": s, "commit": {"message": m}}
                for s, m in [("c" * 40, "fix: 配置"), (SHA, "Merge #42")]
            ],
        }
    )
    pr = {
        "number": 42,
        "base": {"repo": {"full_name": REPO}},
        "merged_at": DATE,
        "merge_commit_sha": SHA,
        "title": "配置修正",
    }
    queue([pr])
    queue([pr])
    monkeypatch.setattr(
        agent,
        "complete",
        AsyncMock(
            side_effect=[
                proposal("list_release_changes", **params),
                proposal("draft_changelog", **params),
                {"content": "已生成。"},
            ]
        ),
    )
    task = asyncio.run(agent.run_query(history, REPO, "生成发布说明", target=target))
    assert task["status"] == "succeeded", task["detail"]
    assert task["target"] == target and not task.get("invalidEvidence")
    md = next(
        e["payload"]["markdown"] for e in task["events"] if "markdown" in e["payload"]
    )
    assert "## 修复" in md and md.count("- ") == 1 and md.count("/commit/") == 2
    with pytest.raises(ValueError):
        repository_call(
            "draft_changelog",
            json.dumps(dict(params, base_sha=SHA)),
            target,
            "生成发布说明",
            [],
        )


@pytest.mark.parametrize(
    ("prompt", "expected"),
    [
        ("v2 是什么时候正式发布的？", None),
        ("查看 v2 的正式发布时间", None),
        ("正式发布 v2 是哪天？", None),
        ("准备创建正式发布 v2，先不要发布", None),
        ("请把 v2 正式发布", "published"),
        ("请生成正式发布说明 v2", None),
        ("不要创建正式发布 v2", None),
        ("请将 v2 发布为远端草稿", "draft"),
        ("创建预发布 v2，不要正式发布", "prerelease"),
        ("请在 Agent-CI-Test 创建预发布 v2", "prerelease"),
        ("把草稿发布为正式版 v2", "published"),
        ("创建正式发布 v2", "published"),
        ("创建预发布或正式发布 v2", None),
    ],
)
def test_release_visibility(prompt, expected):
    assert release.requested_visibility(prompt) == expected
    for mode in release.STATES:
        raw = json.dumps(dict(WRITE, visibility=mode))
        if mode == expected:
            assert (
                repository_call("create_release", raw, TARGET, prompt, [LISTING])[
                    "visibility"
                ]
                == mode
            )
        else:
            with pytest.raises(ValueError):
                repository_call("create_release", raw, TARGET, prompt, [LISTING])


def test_repository_name_is_not_a_ci_request():
    repo = "org/Agent-CI-Test"
    for prompt in (
        "在 Agent-CI-Test 创建预发布 v2",
        "在 org/Agent-CI-Test 查询正式发布时间",
    ):
        assert agent._query_types(prompt, TARGET, repo) == (False, False, True)
    assert agent._query_types("检查 CI 运行", TARGET, repo) == (True, False, False)


def test_parallel_release_is_exclusive_for_the_same_tag(history):
    audit = {
        "repository": REPO,
        "tag": "v2",
        "name": "create_release",
        "target": REPO + "@v2",
        "id": "one",
        "sha": SHA,
        "create_tag": True,
        "visibility": "draft",
    }
    task = history.start(REPO, QUESTION)
    assert history.event(task, "write_dispatched", audit, 0)
    with type(history)(history.path) as second:
        other = second.start(REPO.upper(), QUESTION)
        with pytest.raises(QueryError, match="重复提交"):
            second.event(other, "write_dispatched", dict(audit, id="two"), 0)
        assert second.event(
            other,
            "write_dispatched",
            dict(audit, id="three", tag="v3", target=REPO + "@v3"),
            0,
        )


@pytest.mark.parametrize("mode", ["prerelease", "published"])
def test_public_receipt_must_match_exact_tag(mode):
    audit = {
        "name": "create_release",
        "repository": REPO,
        "tag": "v2",
        "sha": SHA,
        "visibility": mode,
        "create_tag": True,
    }
    receipt = dict(
        audit,
        status="succeeded",
        release_id=7,
        tag_created=True,
        url=URL + "/releases/tag/v2",
    )
    assert release.valid_receipt(receipt, audit)
    for wrong in ("v1", "V2", "untagged-1", "v2?other", "v2/../v1", "v2#test"):
        assert not release.valid_receipt(
            dict(receipt, url=URL + "/releases/tag/" + wrong), audit
        )
    for vector in (
        {"release_id": False},
        {"status": "failed"},
        {"tag_created": False},
        {"status": "unknown"},
        {"sha": BASE},
        {"visibility": "draft"},
    ):
        assert not release.valid_receipt({**receipt, **vector}, audit)


def test_releases(github):
    queue, requests = github

    async def run():
        async with tool_session(release=True) as (session, _):
            assert RELEASE_NAMES & session.tools.keys() == RELEASE_NAMES - {
                "create_release"
            }

            async def read(**args):
                return await call_tool(
                    session, "list_releases", dict(repository=REPO, **args)
                )

            queue([])
            assert (await read())["first_release"]
            row = {
                "id": 5,
                "name": "测试",
                "published_at": DATE,
                "tag_name": "v1",
                "draft": False,
                "prerelease": True,
            }
            queue(
                [
                    dict(
                        row,
                        id=i + 8,
                        tag_name=f"v{i+2}",
                        published_at="2026-02-01T00:00:00Z",
                    )
                    for i in range(10)
                ]
                + [row]
            )
            queue({"ref": "refs/tags/v1", "object": {"type": "tag", "sha": BASE}})
            queue({"sha": BASE, "object": {"type": "commit", "sha": SHA}})
            first = (await read(page=2))["releases"][0]
            assert first["first"] and first["sha"] == SHA and first["prerelease"]
            assert requests[-1].path.endswith("/git/tags/" + BASE)
            queue([row])
            queue({}, status=404)
            assert (await read(tag="v2"))["releases"] == []
            for args in [{"tag": "../v1"}, {"page": 0}]:
                with pytest.raises(QueryError):
                    await read(**args)
            queue({}, status=403)
            with pytest.raises(QueryError, match="403"):
                await read()

    asyncio.run(run())


def test_changes_and_draft(github):
    queue, requests = github

    async def run():
        async with tool_session(release=True) as (session, _):
            comparison = {
                "base_commit": {"sha": BASE},
                "status": "ahead",
                "total_commits": 3,
                "commits": [
                    {"sha": s, "commit": {"message": m}}
                    for s, m in [
                        (SHA, "Merge #42"),
                        ("c" * 40, "fix: 修复 #5"),
                        ("d" * 40, "调整配置"),
                    ]
                ],
            }
            queue(comparison)
            pr = {
                "number": 42,
                "base": {"repo": {"full_name": REPO}},
                "merged_at": DATE,
                "merge_commit_sha": SHA,
                "title": "feat: 新功能",
                "body": "closes #5, #5 and other/repo#21\n> fix #99\n<details>other #10</details>\n[#45](https://github.com/other/repo/issues/45)",
            }
            queue([pr, pr, dict(pr, number=23, merged_at=None)])
            queue([])
            queue({}, status=403)
            queue({"number": 5, "title": "确认问题"})
            data = await call_tool(session, "list_release_changes", ARGS)
            assert (
                len(data["pulls"]) == len(data["issues"]) == 1
                and len(data["issues"][0]["references"]) == 2
            )
            assert len(data["excluded"]) >= 3 and data["missing"] and data["incomplete"]
            result = await call_tool(session, "draft_changelog", ARGS)
            assert len(requests) == 5
            assert all(
                s in result["markdown"]
                for s in (
                    "## 新增",
                    "## 修复",
                    "## 变更",
                    "/pull/42",
                    "/issues/5",
                    "/compare/",
                    "仅包含",
                )
            )
            assert not valid_result(
                "draft_changelog", ARGS, dict(result, markdown=result["source_url"])
            )
            result["issues"][0]["references"] = ["https://example.org"]
            assert not valid_result("draft_changelog", ARGS, result)
            queue(dict(comparison, status="identical", commits=[], total_commits=0))
            empty = await call_tool(
                session, "draft_changelog", dict(ARGS, target_sha=BASE)
            )
            assert "没有提交" in empty["markdown"]
            queue({}, status=403)
            with pytest.raises(QueryError, match="403"):
                await call_tool(session, "draft_changelog", ARGS)

    asyncio.run(run())


@pytest.mark.parametrize(
    "override",
    [
        {"tag": "v3"},
        {"target_sha": BASE},
        {"create_tag": True},
        {"body": ""},
        {"visibility": "public"},
        {"visibility": "published"},
    ],
)
def test_bad_proposals(override):
    with pytest.raises(ValueError):
        repository_call(
            "create_release",
            json.dumps({**WRITE, **override}),
            TARGET,
            QUESTION,
            [LISTING],
        )


@pytest.mark.parametrize(
    "change", [{"releases": [{}]}, {"tag_sha": BASE}, {"incomplete": True}]
)
def test_conflicts(change):
    with pytest.raises(ValueError):
        release.bind(
            "create_release", WRITE.copy(), TARGET, QUESTION, [dict(LISTING, **change)]
        )


@pytest.mark.parametrize(
    "mode", ["confirm", "reject", "readonly", "lost", "changed", "replay"]
)
@pytest.mark.parametrize("durable", [False, True])
def test_release_approval(history, monkeypatch, mode, durable):
    monkeypatch.setattr(
        agent,
        "complete",
        AsyncMock(
            side_effect=[
                proposal("list_releases", tag="v2"),
                proposal("create_release", **WRITE),
            ]
        ),
    )

    async def read(session, name, args, before_call):
        before_call()
        return LISTING

    monkeypatch.setattr(agent, "call_tool", read)
    previews = []
    sends = []

    async def approve(run, audit, preview):
        previews.append(preview)
        if mode == "reject":
            return False
        if len(previews) == 1:
            return {"edit": "最终稿"}
        return True

    async def write(self, run, tool, args, number, identifier):
        async def dispatch(op):
            sends.append(op)
            assert json.loads(op.arguments)["body"] == "最终稿"
            return (
                {
                    "id": op.id,
                    "target": REPO + "@v2",
                    "tag": "v2",
                    "sha": BASE if mode == "changed" else SHA,
                    "name": tool.name,
                    "repository": REPO,
                    "visibility": "draft",
                    "create_tag": True,
                    "status": "succeeded",
                    "url": URL + "/releases/tag/untagged-1",
                    "release_id": 3,
                    "tag_created": False,
                }
                if mode != "lost"
                else None
            )

        return await execute_write(run, self, tool, args, number, identifier, dispatch)

    monkeypatch.setattr("traceable_agent.registry.Registry.write", write)
    result = asyncio.run(
        agent.run_query(
            history,
            REPO,
            QUESTION,
            target=TARGET,
            full=mode != "readonly",
            approve_write=approve,
            github_token="synthetic",
            experiment=mode == "replay",
            durable=durable,
        )
    )
    while durable and result["status"] == "paused":
        previews.append(result["preview"])
        assert len(previews) <= 2
        info = result["resume"]
        decision = (
            "decline"
            if mode == "reject"
            else "preview" if len(previews) == 1 else "approve"
        )
        result = asyncio.run(
            agent.run_query(
                history,
                "",
                "",
                full=True,
                github_token="synthetic",
                resume={
                    "id": result["id"],
                    "version": info["version"],
                    "interaction": info["interaction"],
                    "decision": decision,
                    "draft": "最终稿",
                },
            )
        )
    assert not result.get("invalidEvidence")
    if mode == "reject":
        assert result["status"] == "cancelled" and not sends
    elif mode in ("readonly", "replay"):
        assert not previews and not sends
    else:
        assert [p["content"] for p in previews] == ["初稿", "最终稿"]
        assert len(sends) == 1 and "新标签" in previews[0]["impact"]
        assert "最终稿" not in str(result) and "初稿" not in str(result)
        assert bool(result.get("needs_receipt")) == (mode != "confirm")
        assert result["status"] == (
            "succeeded" if mode == "confirm" else "failed"
        ), result["detail"]

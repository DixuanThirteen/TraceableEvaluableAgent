"""固定提交检索、路径拒绝、分页、跨文件冲突及回放。"""

import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest
from test_ci import history as history  # noqa: PLC0414
from test_ci import proposal
from test_repository import REPO, SHA
from test_repository import github as github  # noqa: PLC0414

from traceable_agent import agent, knowledge
from traceable_agent.catalog import QueryError
from traceable_agent.services import call_tool, tool_session
from traceable_agent.validation import repository_call, valid_result

TREE = "b" * 40
BASE = {"repository": REPO, "revision": SHA}
RANGE = {"path": "src/main.ts", "start_line": 1, "end_line": 2}


def entry(path, data=b"", **extra):
    return {
        "path": path,
        "type": "blob",
        "mode": "100644",
        "size": len(data),
        "sha": "d" * 40,
        **extra,
    }


def snapshot(queue, *rows, truncated=False):
    queue({"sha": SHA, "commit": {"tree": {"sha": TREE}}})
    queue({"sha": TREE, "tree": rows, "truncated": truncated})


def test_pr_and_issue_keep_repository_tools():
    for ref in ("PR 42", "PR#42", "Issue 42", "https://github.com/demo/repo/pull/42"):
        assert not knowledge.requested(ref + " 修改了 README 吗", None)
    assert knowledge.requested("README 介绍了哪些启动命令", None)


def test_sensitive_blob_never_enters_evidence(github):
    queue, _ = github

    async def run():
        async with tool_session(docs=True) as (session, _):
            for key in (
                b"ghp_",
                b"Bearer ",
                b"https://open.feishu.cn/open-apis/bot/v2/hook/",
            ):
                raw = b"start\n" + key + b"a" * 36
                for name, path in (
                    ("search_docs", "README.md"),
                    ("search_code", RANGE["path"]),
                ):
                    snapshot(queue, entry(path, raw))
                    queue(raw)
                    data = await call_tool(session, name, dict(BASE, query="start"))
                    assert (
                        data["excluded"] == 1
                        and not data["matches"]
                        and data["incomplete"]
                    )
                snapshot(queue, entry(RANGE["path"], raw))
                queue(raw)
                with pytest.raises(QueryError):
                    await call_tool(session, "read_repo_file", {**BASE, **RANGE})

    asyncio.run(run())


def test_read_and_guard(github):
    queue, requests = github

    async def run():
        async with tool_session(docs=True) as (session, _):

            async def read(**args):
                return await call_tool(
                    session, "read_repo_file", {**BASE, **RANGE, **args}
                )

            for path in (
                "/abs.py",
                "../x.py",
                "d/./x.py",
                "a\\b",
                "https://example.com",
                "%2e%2e/a.py",
                "C:/x.js",
            ):
                with pytest.raises(QueryError):
                    await read(path=path)
            for a, b in [(0, 1), (2, 1), (1, 101)]:
                with pytest.raises(QueryError):
                    await read(start_line=a, end_line=b)
            assert not requests
            for p in [".env", "credentials.json", "dist/a.js", "data.bin", "a.min.js"]:
                snapshot(queue, entry(p))
                with pytest.raises(QueryError):
                    await read(path=p)
            for raw in [b"x", b"\0test", b"\xfe"]:
                snapshot(queue, entry(RANGE["path"], raw))
                queue(raw)
                with pytest.raises(QueryError):
                    await read()
            queue({}, status=403)
            with pytest.raises(QueryError):
                await read()
            snapshot(queue, entry(RANGE["path"], b"main()\nrun()"))
            queue(b"main()\nrun()")
            d = await read()
            assert d["lines"][1] == {"number": 2, "text": "run()"}
            assert not valid_result(
                "read_repo_file", dict(BASE, **RANGE), dict(d, sha="c" * 40)
            )
            bad = deepcopy(d)
            bad["lines"][0]["number"] = 2
            assert not valid_result("read_repo_file", dict(BASE, **RANGE), bad)

    asyncio.run(run())


def test_paging_exclusions_and_empty(github):
    queue, _ = github

    async def run():
        async with tool_session(docs=True) as (session, _):
            raw = b"def start():"
            for page in (1, 2):
                snapshot(
                    queue,
                    *(entry(f"src/{i}.py", raw) for i in range(11)),
                    entry("dist/x.js"),
                    entry("huge.ts", size=200000),
                    entry("file.png"),
                    entry("link.ts", mode="120000"),
                )
                for _ in range(10 if page == 1 else 1):
                    queue(raw)
                args = dict(BASE, page=page, query="start")
                d = await call_tool(session, "search_code", args)
                assert len(d["matches"]) == (10 if page == 1 else 1)
                assert d["meta"]["next_page"] == (2 if page == 1 else None)
                assert d["excluded"] == 4 and d["incomplete"]
                d["matches"][0]["source_url"] = "https://other.invalid"
                assert not valid_result("search_code", args, d)
            snapshot(queue, truncated=True)
            d = await call_tool(session, "search_docs", dict(BASE, query="empty"))
            assert d["incomplete"] and not d["matches"]
            for name in ("search_docs", "search_code"):
                queue({}, status=403)
                with pytest.raises(QueryError):
                    await call_tool(session, name, dict(BASE, query="build"))
                with pytest.raises(QueryError):
                    await call_tool(session, name, dict(BASE, query=" "))

    asyncio.run(run())


def test_onboarding_conflict_and_pinned_replay(history, github, monkeypatch):
    queue, requests = github
    for path, raw in [
        ("README.md", b"# Usage\nnpm test\n"),
        ("package.json", b'{"scripts":{"unit":"jest"}}'),
        ("src/main.ts", b"main()\nrun()"),
        ("src/main.ts", b"main()\nrun()"),
    ]:
        snapshot(queue, entry(path, raw))
        queue(raw)
    mock = AsyncMock(
        side_effect=[
            proposal("search_docs", revision="HEAD", query="test"),
            proposal("search_code", revision="HEAD", query="scripts"),
            proposal("search_code", revision=SHA, query="main"),
            proposal("read_repo_file", revision=SHA, **RANGE),
            {
                "content": "README 建议 npm test，但 package.json 定义的是 npm run unit。入口是 main()。"
            },
        ]
    )
    monkeypatch.setattr(agent, "complete", mock)
    task = asyncio.run(
        agent.run_query(
            history, REPO, "按 README、依赖配置、源码核对如何启动、运行测试和定位入口？"
        )
    )
    assert task["status"] == "succeeded", task["detail"]
    assert not task.get("invalidEvidence")
    assert (
        "README.md#L2-L2" in task["detail"] and "package.json#L1-L1" in task["detail"]
    )
    assert f"/{SHA}/src/main.ts#L1-L2" in task["detail"]
    assert requests[0].path.endswith("/HEAD")
    assert all(r.path.endswith(SHA) for r in requests[3::3])
    target = task["target"]
    with pytest.raises(ValueError):
        repository_call(
            "search_code",
            '{"revision":"eeeeeee","query":"scripts"}',
            target,
            "启动",
            [{"sha": SHA}],
        )
    with pytest.raises(ValueError):
        repository_call(
            "read_repo_file",
            '{"revision":"HEAD","path":"private.py","start_line":1,"end_line":2}',
            target,
            "启动",
            [],
        )

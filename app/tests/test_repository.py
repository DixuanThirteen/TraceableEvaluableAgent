"""R01–R07 通过真实 stdio 连接到本机 Rust 服务，只替换 GitHub 响应。"""

import asyncio
import json
from collections import deque
from http.server import BaseHTTPRequestHandler, HTTPServer
from importlib.metadata import version
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import mcp
import pytest

from traceable_agent import agent, cli
from traceable_agent.catalog import REPO_TOOLS, QueryError
from traceable_agent.services import call_tool, tool_session
from traceable_agent.validation import history_results, valid_result, validate_call

REPO = "owner/repo"
URL = f"https://github.com/{REPO}"
API = f"https://api.github.com/repos/{REPO}"
DATE = "2026-01-01T00:00:00Z"
SHA = "a" * 40
ITEM = {
    "created_at": DATE,
    "repository_url": API,
    "number": 2,
    "title": "路径问题",
    "state": "open",
}
ISSUE = {
    **ITEM,
    "updated_at": DATE,
    "body": "#42 只是文字",
    "comments": 0,
    "labels": [{"name": "bug"}],
    "assignees": [{"login": "jane"}],
}
PR = {**ITEM, "number": 42, "pull_request": {}}
COMMENT = {
    "id": 9,
    "body": "检查此处",
    "user": {"login": "jane"},
    "created_at": DATE,
    "updated_at": DATE,
}
COMMIT = {
    "sha": SHA,
    "author": {"login": "jane"},
    "commit": {"message": "修复", "author": {"date": DATE}},
    "parents": [{"sha": "b" * 40}],
    "files": [{"filename": "src/file", "status": "modified"}],
}


@pytest.fixture
def github(monkeypatch):
    responses = deque()
    by_path = {}
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            requests.append(urlsplit(self.path))
            assert not self.headers.get("Authorization")
            status, data, more, headers = by_path.get(
                requests[-1].path, responses
            ).popleft()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            for key, value in headers.items():
                self.send_header(key, value)
            if more:
                self.send_header("Link", '<https://untrusted.example/>; rel="next"')
            self.end_headers()
            self.wfile.write(
                data if isinstance(data, bytes) else json.dumps(data).encode()
            )

    def queue(data, status=200, more=False, headers=None, *, path=None):
        # 并行请求按路径取响应，同一路径的重试仍按入队顺序处理。
        pending = responses if path is None else by_path.setdefault(path, deque())
        pending.append((status, data, more, headers or {}))

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        stdio = mcp.stdio_client

        def local(params):
            params.env = {
                "TRACEABLE_GITHUB_API": f"http://127.0.0.1:{server.server_port}"
            }
            return stdio(params)

        monkeypatch.setattr(mcp, "stdio_client", local)
        try:
            yield queue, requests
        finally:
            server.shutdown()
            thread.join()
    assert not responses
    assert not any(by_path.values())


def test_repository_evidence_chain(github):
    queue, requests = github

    async def run():
        async with tool_session() as (session, tools):
            assert len(tools) == 7 and not session.modules[0]["issues"]
            assert all(
                "repository" not in fn["function"]["parameters"]["properties"]
                for fn in tools
            )

            async def read(name, **args):
                return await call_tool(session, name, dict(repository=REPO, **args))

            queue(
                {"total_count": 42, "incomplete_results": False, "items": [ITEM]},
                more=True,
            )
            search = await read(
                "search_work_items",
                kind="issue",
                state="open",
                author="jane",
                label="needs review",
                keyword="路径",
                scope="title",
                page=2,
                since=DATE,
            )
            assert search["items"][0]["source_url"] == URL + "/issues/2"
            assert search["meta"]["next_page"] == 3
            assert requests[-1].path == "/search/issues"
            params = parse_qs(requests[-1].query)
            assert params["page"] == ["2"]
            for term in (
                "repo:owner/repo",
                "is:issue",
                "is:open",
                "author:jane",
                'label:"needs review"',
                '"路径"',
                "in:title",
                "created:>=" + DATE,
            ):
                assert term in params["q"][0]

            queue({**ISSUE, "comments": 1})
            queue([COMMENT])
            event = {"event": "cross-referenced", "source": {"issue": PR}}
            other = {
                **PR,
                "repository_url": "https://api.github.com/repos/else/where",
                "repository": {"private": False, "visibility": "public"},
            }
            queue(
                [
                    event,
                    event,
                    {"event": "cross-referenced", "source": {"issue": other}},
                ]
            )
            issue = (await read("get_issue", issue_number=2))["issue"]
            assert issue["labels"] == ["bug"] and issue["assignees"] == ["jane"]
            assert (
                issue["comments"][0]["source_url"] == URL + "/issues/2#issuecomment-9"
            )
            assert [v["number"] for v in issue["linked_prs"]] == [42]
            assert issue["external_sources"] == [
                "https://github.com/else/where/pull/42"
            ]
            assert not any("else/where" in req.path for req in requests)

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
            info = await read("get_pr_overview", pr_number=42)
            assert info["overview"]["head_sha"] == SHA
            assert info["overview"]["base_sha"] == "b" * 40

            queue(
                [
                    {
                        "filename": "src/file",
                        "previous_filename": "old/file",
                        "status": "renamed",
                        "patch": "文" * 900,
                        "additions": 3,
                        "deletions": 2,
                    },
                    {
                        "filename": "src/bin",
                        "status": "added",
                        "additions": 1,
                        "deletions": 0,
                    },
                ],
                more=True,
            )
            files = await read("list_pr_files", pr_number=42)
            assert files["meta"]["directories"] == {"src": 2}
            assert files["incomplete"] and files["meta"]["next_page"] == 2
            assert files["files"][0]["patch"] == "文" * 800
            assert "patch" not in files["files"][1]

            queue(
                [
                    {
                        "id": 42,
                        "user": {"login": "reviewer"},
                        "state": "APPROVED",
                        "submitted_at": DATE,
                    }
                ]
            )
            reviews = await read("list_pr_comments", pr_number=42, scope="reviews")
            assert requests[-1].path.endswith("/pulls/42/reviews")
            assert (
                reviews["comments"][0]["source_url"]
                == URL + "/pull/42#pullrequestreview-42"
            )
            queue({"number": 42})
            queue([{**COMMENT, "path": "src/file", "line": 3, "original_line": 2}])
            inline = await read(
                "list_pr_comments", pr_number=42, scope="inline", page=2
            )
            assert requests[-1].path.endswith("/pulls/42/comments")
            assert inline["comments"][0]["source_url"] == URL + "/pull/42#discussion_r9"
            args = validate_call(
                "list_pr_comments",
                '{"pr_number":42,"scope":"inline","page":2}',
                42,
                REPO,
            )
            events = [
                ("validated", {"pr_number": 42}),
                ("tool_request", {"name": "list_pr_comments", "arguments": args}),
                ("tool_result", inline),
            ]
            assert history_results(REPO, "PR #42", events, status="succeeded") == [
                inline
            ]
            assert not valid_result(
                "list_pr_comments", {**args, "scope": "reviews"}, inline
            )

            queue(COMMIT)
            detail = await read("get_commit", sha=SHA[:7])
            assert detail["commit"]["parents"] == ["b" * 40]
            assert detail["commit"]["files"][0]["filename"] == "src/file"
            queue({"sha": SHA})
            queue([COMMIT, {**COMMIT, "sha": "c" * 40, "author": None}], more=True)
            args = {
                "revision": "main",
                "path": "src/a & b",
                "since": DATE,
                "per_page": 2,
            }
            history = await read("list_path_commits", **args)
            assert parse_qs(requests[-1].query) == {
                "path": [args["path"]],
                "sha": [SHA],
                "since": [DATE],
                "per_page": ["2"],
                "page": ["1"],
            }
            assert (
                history["sample"]["returned"] == 2 and history["meta"]["next_page"] == 2
            )
            assert history["contributors"] == [
                {
                    "login": "jane",
                    "path": args["path"],
                    "commits": [SHA],
                    "commit_count": 1,
                }
            ]
            assert history["reviewer_candidates"] == history["contributors"]
            assert (
                history["reviewer_candidates"][0]["login"]
                != reviews["comments"][0]["author"]
            )
            history["contributors"][0]["commits"] = ["d" * 40]
            assert not valid_result(
                "list_path_commits", dict(repository=REPO, **args), history
            )

    asyncio.run(run())


def test_anonymous_quota_reports_recovery_without_automatic_replay(github):
    queue, requests = github
    queue(
        {"message": "private"},
        status=403,
        headers={"X-RateLimit-Remaining": "0", "Retry-After": "13"},
    )

    async def run():
        async with tool_session() as (session, _):
            with pytest.raises(QueryError) as exc:
                await call_tool(
                    session, "get_pr_overview", {"repository": REPO, "pr_number": 42}
                )
            message = str(exc.value)
            assert "等待 13 秒" in message and "匿名额度" in message
            assert "private" not in message
            assert len(requests) == 1

    asyncio.run(run())


def test_limits_permissions_and_no_guessed_links(github):
    queue, requests = github

    async def run():
        async with tool_session(full=True) as (session, _):
            for spec in REPO_TOOLS:
                assert spec.read_only
                queue({"message": "server-secret"}, status=403)
                with pytest.raises(QueryError, match="403") as error:
                    await call_tool(session, spec.name, spec.entry()["parameters"])
                assert "server-secret" not in str(error.value)
            count = len(requests)
            for name, fields in [
                ("get_pr_overview", {"pr_number": 0}),
                ("list_pr_files", {"pr_number": 1, "page": 31}),
                ("list_pr_comments", {"pr_number": 1, "page": 0}),
                ("search_work_items", {"keyword": 'x" repo:other/repo'}),
                ("search_work_items", {"state": "merged", "kind": "issue"}),
                ("get_issue", {"issue_number": 0}),
                ("get_commit", {"sha": "main"}),
                ("list_path_commits", {"revision": "main", "path": "../file"}),
                (
                    "list_path_commits",
                    {
                        "revision": "main",
                        "path": "file",
                        "since": DATE,
                        "until": "2020-01-01T00:00:00Z",
                    },
                ),
            ]:
                with pytest.raises(QueryError):
                    await call_tool(session, name, dict(repository=REPO, **fields))
            assert len(requests) == count
            queue(ISSUE)
            queue([])
            issue = await call_tool(
                session, "get_issue", {"repository": REPO, "issue_number": 2}
            )
            assert issue["issue"]["linked_prs"] == []
            queue({**ISSUE, "pull_request": {}})
            with pytest.raises(QueryError, match="Issue"):
                await call_tool(
                    session, "get_issue", {"repository": REPO, "issue_number": 2}
                )
            queue({}, status=422)
            with pytest.raises(QueryError, match="完整"):
                await call_tool(
                    session, "get_commit", {"repository": REPO, "sha": "aaaaaaa"}
                )
            queue(
                {
                    "total_count": 1,
                    "incomplete_results": False,
                    "items": [{**ITEM, "repository_url": API + "2"}],
                }
            )
            with pytest.raises(QueryError, match="范围"):
                await call_tool(session, "search_work_items", {"repository": REPO})
            queue([])
            result = await call_tool(
                session,
                "list_path_commits",
                {"repository": REPO, "path": "empty", "revision": SHA},
            )
            assert result["commits"] == result["contributors"] == []
            assert (
                not result["reviewer_candidates"]
                and "无法建议" in result["reviewer_note"]
            )

    asyncio.run(run())


@pytest.mark.parametrize("full", [False, True])
def test_manifest_modes_and_unavailable_targets(github, full):
    queue, requests = github

    async def run():
        async with tool_session(full=full) as (session, tools):
            assert len(tools) == len(session.tools) == 7
            assert set(session.tools) == {spec.name for spec in REPO_TOOLS}
            for spec in REPO_TOOLS:
                args = spec.entry()["parameters"]
                queue({"message": "secret"}, status=404)
                with pytest.raises(QueryError) as error:
                    await call_tool(session, spec.name, args)
                assert "secret" not in str(error.value)
                assert "404" in str(error.value) or "完整" in str(error.value)
                with pytest.raises(QueryError):
                    await call_tool(
                        session, spec.name, {**args, "repository": "other/../repo"}
                    )
                with pytest.raises(QueryError) as bad_input:
                    await call_tool(
                        session, spec.name, {**args, "secret-test-key": True}
                    )
                assert "secret-test-key" not in str(bad_input.value)
            assert len(requests) == 7
            assert all(entry["readOnly"] for entry in session.modules[0]["tools"])
            for entry in session.modules[0]["tools"]:
                assert entry["inputSchema"] == session.tools[entry["name"]].schema()
                assert entry["result"] == session.tools[entry["name"]].result
                assert entry["idempotent"] and entry["version"] == version(
                    "traceable-agent"
                )
                assert entry["errorCodes"] and entry["retry"]

    asyncio.run(run())


def test_paging_clipping_and_replay(github):
    queue, requests = github

    async def run():
        async with tool_session() as (session, _):

            async def read(name, **args):
                return await call_tool(session, name, dict(repository=REPO, **args))

            queue([])
            assert (await read("list_pr_files", pr_number=42))["files"] == []
            queue({"total_count": 0, "incomplete_results": False, "items": []})
            empty = await read("search_work_items", kind="pr", author="jane")
            assert not empty["items"] and not empty["incomplete"]
            queue({"total_count": 1001, "incomplete_results": True, "items": [PR]})
            last = await read("search_work_items", kind="pr", page=50)
            assert last["incomplete"] and last["meta"]["next_page"] is None
            assert last["items"][0]["kind"] == "pr"
            queue({**ISSUE, "comments": 51, "body": "长" * 6001})
            queue([COMMENT])
            queue([], more=True)
            result = await read("get_issue", issue_number=2, page=2)
            assert result["incomplete"] and result["meta"]["next_page"] == 3
            assert len(result["issue"]["body"]) == 6000
            assert requests[-2].query == "per_page=50&page=2"
            assert requests[-1].query == "per_page=100&page=2"
            queue(
                {**COMMIT, "commit": {**COMMIT["commit"], "message": "文" * 6001}},
                more=True,
            )
            result = await read("get_commit", sha=SHA, page=2)
            assert result["incomplete"] and result["meta"]["next_page"] == 3
            assert len(result["commit"]["message"]) == 6000
            assert requests[-1].query == "per_page=100&page=2"
            queue({**COMMIT, "files": [], "parents": []})
            root = await read("get_commit", sha=SHA)
            assert root["commit"]["files"] == root["commit"]["parents"] == []
            queue(
                [
                    {
                        **COMMIT,
                        "author": {"login": "build[bot]"},
                        "commit": {**COMMIT["commit"], "message": "测" * 301},
                    }
                ]
            )
            path = await read(
                "list_path_commits", revision=SHA, path="中文/a#b", per_page=1, page=2
            )
            assert path["incomplete"] and path["meta"]["next_page"] is None
            assert len(path["commits"][0]["message"]) == 300
            assert path["contributors"] and not path["reviewer_candidates"]
            assert parse_qs(requests[-1].query)["page"] == ["2"]

    asyncio.run(run())


def test_wrong_objects_and_duplicate_evidence_are_rejected(github):
    queue, _ = github

    async def run():
        async with tool_session() as (session, _):
            for name, params, body in [
                ("get_pr_overview", {"pr_number": 2}, ISSUE),
                ("get_issue", {"issue_number": 2}, {**ISSUE, "number": 3}),
                ("get_commit", {"sha": "ccccccc"}, COMMIT),
                (
                    "list_path_commits",
                    {"revision": SHA, "path": "src"},
                    [COMMIT, COMMIT],
                ),
                (
                    "search_work_items",
                    {"state": "merged"},
                    {
                        "total_count": 1,
                        "incomplete_results": False,
                        "items": [
                            {
                                **PR,
                                "state": "closed",
                                "pull_request": {"merged_at": None},
                            }
                        ],
                    },
                ),
                (
                    "list_pr_files",
                    {"pr_number": 42},
                    [
                        {
                            "filename": "a",
                            "status": "added",
                            "additions": 1,
                            "deletions": 0,
                        }
                    ]
                    * 2,
                ),
            ]:
                queue(body)
                with pytest.raises(QueryError):
                    await call_tool(session, name, dict(repository=REPO, **params))

    asyncio.run(run())


def test_discussion_budget_keeps_late_reviewer(github):
    queue, _ = github

    async def run():
        async with tool_session() as (session, _):
            queue({"number": 42})
            queue(
                [
                    {**COMMENT, "id": i + 1, "state": "COMMENTED", "body": "文" * 1500}
                    for i in range(10)
                ]
                + [
                    {
                        **COMMENT,
                        "id": 11,
                        "user": {"login": "later"},
                        "state": "APPROVED",
                        "body": "",
                    }
                ]
            )
            result = await call_tool(
                session,
                "list_pr_comments",
                {"repository": REPO, "pr_number": 42, "scope": "reviews"},
            )
            assert result["incomplete"]
            assert sum(len(c["body"]) for c in result["comments"]) == 14000
            assert result["comments"][-1]["author"] == "later"
            assert result["comments"][-1]["state"] == "APPROVED"

    asyncio.run(run())


def test_search_bounds_and_partial_triage(github):
    queue, requests = github

    async def run():
        async with tool_session() as (session, _):
            args = {
                "repository": REPO,
                "kind": "issue",
                "since": DATE,
                "until": "2026-02-01T00:00:00Z",
            }
            response = {"total_count": 1, "incomplete_results": False, "items": [ITEM]}
            queue(response)
            data = await call_tool(session, "search_work_items", args)
            query = parse_qs(requests[-1].query)["q"][0]
            assert query.count("created:") == 1
            assert "created:" + DATE + ".." + args["until"] in query
            assert data["items"][0]["created_at"] == DATE
            queue(
                {**response, "items": [{**ITEM, "created_at": "2026-02-01T00:00:01Z"}]}
            )
            with pytest.raises(QueryError, match="范围"):
                await call_tool(session, "search_work_items", args)

            queue(ISSUE)
            queue([{"event": "cross-referenced", "source": {"issue": PR}}])
            issue = await call_tool(
                session, "get_issue", {"repository": REPO, "issue_number": 2}
            )
            number = issue["issue"]["linked_prs"][0]["number"]
            queue(
                [
                    {
                        "filename": "src/file",
                        "status": "added",
                        "additions": 1,
                        "deletions": 0,
                    }
                ]
            )
            files = await call_tool(
                session, "list_pr_files", {"repository": REPO, "pr_number": number}
            )
            queue([])
            history = await call_tool(
                session,
                "list_path_commits",
                {
                    "repository": REPO,
                    "revision": SHA,
                    "path": files["files"][0]["filename"],
                },
            )
            assert (
                not history["reviewer_candidates"]
                and "无法建议" in history["reviewer_note"]
            )
            queue({"message": "private information"}, status=403)
            with pytest.raises(QueryError, match="403"):
                await call_tool(
                    session,
                    "list_path_commits",
                    {"repository": REPO, "revision": SHA, "path": "src/file"},
                )
            assert files["meta"]["directories"] == {"src": 1}

    asyncio.run(run())


def test_scopes_and_patch_clipping_are_not_lost(capsys):
    def event(scope):
        return {
            "kind": "tool_result",
            "payload": {
                "source_url": URL + "/pull/42",
                "meta": {"scope": scope},
                "comments": [],
                "incomplete": False,
            },
        }

    cli._display(
        {
            "id": "r03",
            "status": "succeeded",
            "detail": "ok",
            "elapsed_ms": 10,
            "events": [event("reviews"), event("inline")],
        }
    )
    text = capsys.readouterr().out
    assert "评审" in text and "行内讨论" in text
    summary = agent._ground_summary(
        "只回答目标分支和文件数",
        "错误",
        {"changed_files": 1, "base_ref": "main"},
        {"incomplete": True, "files": [{"patch_truncated": True}]},
    )
    assert "差异片段" in summary and "仅返回" not in summary


@pytest.mark.parametrize(
    "case", ["search", "issue", "commit", "file", "combined", "partial", "declined"]
)
def test_desktop_repo_query_replay_and_followup(github, tmp_path, monkeypatch, case):
    from unittest.mock import AsyncMock

    from traceable_agent.history import History
    from traceable_agent.llm_chat import chat_messages
    from traceable_agent.threads import ThreadError

    monkeypatch.setenv("LLM_API_KEY", "mock-key")
    monkeypatch.setenv("LLM_BASE_URL", "https://mock.test")
    monkeypatch.setenv("LLM_MODEL", "test")
    queue, requests = github
    target = {"repository": REPO, "kind": "repository", "value": ""}
    prompt = "查提交 aaaaaaa 和 main 下 src/file 的提交历史"
    calls = []
    if case == "search":
        prompt = "有多少未关闭的 Issue？"
        calls.append(("search_work_items", {"kind": "issue", "state": "open"}))
        queue({"total_count": 1, "items": [ITEM], "incomplete_results": False})
    if case in ("issue", "declined"):
        target.update(kind="issue", value="2")
        prompt = "这个Issue做了什么"
        calls.append(("get_issue", {"issue_number": 2}))
        if case == "issue":
            queue(ISSUE)
            queue([])
    if case in ("commit", "combined", "partial"):
        if case == "commit":
            target.update(kind="commit", value=SHA[:7], sha=SHA)
            prompt = "改了什么？"
        calls.append(("get_commit", {"sha": SHA[:7]}))
        queue(COMMIT)
    if case in ("file", "combined", "partial"):
        if case == "file":
            target.update(
                kind="file", base="main", baseKind="branch", value="src/file", sha=SHA
            )
            prompt = "谁改过？"
        calls.append(("list_path_commits", {"revision": "main", "path": "src/file"}))
        if case == "partial":
            queue({}, status=403)
        else:
            if case == "combined":
                queue({"sha": SHA})
            queue([COMMIT])

    responses = [
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": f"c{i}",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
                for i, (name, args) in enumerate(calls)
            ],
        },
        {"role": "assistant", "content": "答复"},
    ]
    model = AsyncMock(side_effect=responses)
    review = AsyncMock(return_value=case != "declined")
    monkeypatch.setattr(agent, "complete", model)
    path = tmp_path / "desktop.db"
    with History(path) as history:
        task = asyncio.run(
            agent.run_query(
                history,
                REPO,
                prompt,
                prompt=prompt,
                target=target,
                thread_id="conversation",
                review=review,
            )
        )
    expected = {"partial": "failed", "declined": "cancelled"}.get(case, "succeeded")
    assert task["status"] == expected, task["detail"]
    assert task["target"] == target
    assert {
        t["function"]["name"] for t in model.await_args_list[0].args[1]["tools"]
    } == {t.name for t in REPO_TOOLS}
    assert review.await_count == len(calls)
    with History(path) as history:
        turns = history.chat_context("conversation", None)
        assert turns[0]["task"] == task
        results = [e["payload"] for e in task["events"] if e["kind"] == "tool_result"]
        if case == "declined":
            assert not requests and not results
            return
        if case == "partial":
            assert len(results) == 1 and "403" in task["detail"]
            return
        assert len(results) == len(calls)
        if case == "file":
            assert results[0]["sample"]["revision"] == SHA
        citations = []
        chat_messages(turns, "刚才的结果呢？", evidence=citations)
        assert citations[0][1] == task["id"]
        with history._db:
            history._db.execute(
                """UPDATE events SET payload=json_set(payload,'$.source_url',?)
                   WHERE task_id=? AND kind='tool_result'""",
                ("https://github.com/other/repo/issues/2", task["id"]),
            )
        turns = history.chat_context("conversation", None)
        assert turns[0]["task"]["invalidEvidence"] is True
        assert "target" not in turns[0]["task"]
        with pytest.raises(ThreadError):
            chat_messages(turns, "刚才的结果呢？")


@pytest.mark.parametrize(
    ("kind", "name", "args"),
    [
        ("issue", "get_issue", '{"issue_number":3}'),
        ("issue", "get_issue", '{"issue_number":true}'),
        ("issue", "get_issue", '{"issue_number":2,"issue_number":2}'),
        ("issue", "get_issue", '{"repository":"other/name","issue_number":2}'),
        ("repository", "get_pr_overview", '{"pr_number":2}'),
        ("repository", "get_commit", '{"sha":"abcdef0"}'),
        ("repository", "search_work_items", '{"kind":"issue","page":51}'),
        ("file", "list_path_commits", '{"revision":"other","path":"src/file"}'),
        ("file", "list_path_commits", '{"revision":"main","path":"src/other"}'),
        (
            "file",
            "list_path_commits",
            '{"revision":"main","path":"src/file","per_page":true}',
        ),
    ],
)
def test_repository_call_blocks_conflicting_or_untrusted_parameters(kind, name, args):
    from traceable_agent.validation import repository_call

    target = {
        "repository": REPO,
        "kind": kind,
        "value": {"file": "src/file", "repository": "", "issue": "2"}[kind],
        "sha": SHA,
        "base": "main",
    }
    with pytest.raises(ValueError):
        repository_call(name, args, target, "Issue #2", [])


def test_issue_only_allows_same_repository_linked_pr():
    from traceable_agent.validation import repository_call

    target = {"repository": REPO, "kind": "issue", "value": "2"}
    previous = [
        {
            "issue": {
                "linked_prs": [{"number": 42}],
                "external_sources": ["https://github.com/other/repo/pull/5"],
            }
        }
    ]
    assert repository_call(
        "get_pr_overview", '{"pr_number":42}', target, "查关联 PR", previous
    ) == {"repository": REPO, "pr_number": 42}
    for number in (5, 2, 77):
        with pytest.raises(ValueError):
            repository_call(
                "get_pr_overview",
                json.dumps({"pr_number": number}),
                target,
                "查关联 PR",
                previous,
            )


@pytest.mark.parametrize("wrong", [SHA, SHA[:7], "main"])
def test_path_revision_does_not_follow_unrelated_commit(wrong):
    from traceable_agent.validation import repository_call

    target = {"repository": REPO, "kind": "repository", "value": ""}
    prompt = f"提交 {SHA[:7]} 改了什么？再查 master 分支上 README 的提交历史"
    args = {"revision": wrong, "path": "README"}
    with pytest.raises(ValueError, match="指定分支"):
        repository_call(
            "list_path_commits", json.dumps(args), target, prompt, [{"commit": COMMIT}]
        )
    args["revision"] = "master"
    assert (
        repository_call(
            "list_path_commits", json.dumps(args), target, prompt, [{"commit": COMMIT}]
        )["revision"]
        == "master"
    )

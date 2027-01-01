"""D01–D03 over real MCP stdio with isolated GitHub and OSV responses."""

import asyncio
import json
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import mcp
import pytest
from test_ci import history as history  # noqa: PLC0414 - 共享离线历史库夹具。
from test_ci import proposal
from test_repository import DATE, PR, REPO, SHA

from traceable_agent import agent, deps
from traceable_agent.catalog import DEPS_NAMES, QueryError
from traceable_agent.services import call_tool, tool_session
from traceable_agent.validation import repository_call, valid_result

BASE = "b" * 40
ROOT = Path(__file__).resolve().parents[2]
MANIFEST = "web/package.json"
LOCK = "web/package-lock.json"
PACKAGE = {"ecosystem": "npm", "package_name": "shared", "version": "2.0.0"}
ADVISORY = {
    "id": "TEST-1",
    "modified": DATE,
    "affected": [
        {
            "package": {"ecosystem": "npm", "name": "other"},
            "ranges": [{"type": "SEMVER", "events": [{"fixed": "5.0.0"}]}],
        },
        {
            "package": {"ecosystem": "npm", "name": "shared"},
            "ranges": [
                {"type": "SEMVER", "events": [{"introduced": "0"}, {"fixed": "2.0.1"}]}
            ],
        },
    ],
}


@pytest.fixture
def api(monkeypatch):
    files = {}
    queries = []

    def snapshot(sha, version, extra):
        files[sha, MANIFEST] = {"dependencies": {"a": "^1", "b": "^1", extra: "^1"}}
        files[sha, LOCK] = {
            "lockfileVersion": 3,
            "packages": {
                "node_modules/a": {"version": "1.0.0", "dependencies": {"shared": "*"}},
                "node_modules/b": {"version": "1.0.0", "dependencies": {"shared": "*"}},
                "node_modules/" + extra: {"version": "1.0.0"},
                "node_modules/shared": {"version": version, "dependencies": {"a": "*"}},
                "node_modules/b/node_modules/shared": {"version": "3.0.0"},
            },
        }

    snapshot(BASE, "1.0.0", "former")
    snapshot(SHA, "2.0.0", "current")
    files["osv"] = {"vulns": [ADVISORY]}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def send(self, value):
            self.send_response(value if type(value) is int else 200)
            self.end_headers()
            self.wfile.write(
                value if isinstance(value, bytes) else json.dumps(value).encode()
            )

        def do_GET(self):
            parsed = urlsplit(self.path)
            if "compare" in files:
                if "/compare/" in parsed.path:
                    return self.send(files["compare"])
                if parsed.path.endswith("/pulls"):
                    return self.send(files["pulls"])
                if parsed.path.endswith("/pulls/42/files"):
                    return self.send(
                        [
                            {
                                "filename": MANIFEST,
                                "status": "modified",
                                "additions": 1,
                                "deletions": 1,
                            }
                        ]
                    )
            if parsed.path == f"/repos/{REPO}/pulls/42":
                self.send(
                    {
                        **PR,
                        "head": {"ref": "topic", "sha": SHA},
                        "base": {"ref": "main", "sha": BASE},
                        "created_at": DATE,
                        "updated_at": DATE,
                        "commits": 1,
                        "comments": 0,
                        "changed_files": 2,
                        "additions": 4,
                        "deletions": 3,
                    }
                )
                return
            assert self.headers["Accept"] == "application/vnd.github.raw+json"
            path = parsed.path.removeprefix(f"/repos/{REPO}/contents/")
            sha = parse_qs(parsed.query)["ref"][0]
            self.send(files.get((sha, path), 404))

        def do_POST(self):
            assert self.path == "/v1/query"
            assert not self.headers.get("Authorization")
            queries.append(
                json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            )
            self.send(files["osv"])

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        stdio = mcp.stdio_client

        def local(params):
            url = f"http://127.0.0.1:{server.server_port}"
            params.env = {"TRACEABLE_GITHUB_API": url, "TRACEABLE_OSV_API": url}
            return stdio(params)

        monkeypatch.setattr(mcp, "stdio_client", local)
        try:
            yield files, queries
        finally:
            server.shutdown()
            thread.join()


def test_graph_and_versions(api):
    files, _ = api

    async def run():
        async with tool_session(deps=True) as (session, _):
            assert DEPS_NAMES <= session.tools.keys()

            async def inspect(**kw):
                return await call_tool(
                    session,
                    "inspect_dependencies",
                    dict(repository=REPO, sha=SHA, manifest_path=MANIFEST, **kw),
                )

            rows = (await inspect(package_name="shared"))["dependencies"]
            assert len(rows) == 2
            assert {r["version"] for r in rows} == {"2.0.0", "3.0.0"}
            assert all(not r["direct"] and r["chains"][0][0] == "." for r in rows)
            assert {r["name"] for r in (await inspect())["dependencies"]} == {
                "current",
                "a",
                "b",
            }

            async def diff(**kw):
                return await call_tool(
                    session,
                    "diff_lockfile",
                    dict(repository=REPO, manifest_path=MANIFEST, **kw),
                )

            data = await diff(pr_number=42)
            assert {c["name"]: c["kind"] for c in data["changes"]} == {
                "current": "added",
                "former": "removed",
                "shared": "upgraded",
            }
            assert (await diff(base_sha=SHA, head_sha=BASE))["changes"][-1][
                "kind"
            ] == "downgraded"
            assert (await diff(base_sha=SHA, head_sha=SHA))["status"] == "unchanged"
            files[BASE, MANIFEST]["dependencies"]["a"] = "^2"
            files[BASE, LOCK] = files[SHA, LOCK]
            assert (await diff(base_sha=BASE, head_sha=SHA))["changes"][0][
                "kind"
            ] == "changed"
            with pytest.raises(QueryError, match="混用"):
                await diff(base_sha=BASE, head_sha=SHA, pr_number=42)
            for value, reason in [
                (404, "缺少文件"),
                (403, "403"),
                ({"lockfileVersion": 5}, "不支持"),
            ]:
                files[SHA, LOCK] = value
                with pytest.raises(QueryError, match=reason):
                    await diff(base_sha=BASE, head_sha=SHA)
            files[SHA, MANIFEST] = {"dependencies": {f"x{i}": "*" for i in range(21)}}
            files[SHA, LOCK] = {"lockfileVersion": 2, "packages": {}}
            assert (await inspect())["meta"]["next_page"] == 2
            page = await inspect(page=2)
            assert len(page["dependencies"]) == 1 and page["incomplete"]
            assert page["dependencies"][0]["version"] is None

    asyncio.run(run())


def test_project_manifests(api):
    files, _ = api
    for path in [
        MANIFEST,
        LOCK,
        "app/pyproject.toml",
        "app/uv.lock",
        "Cargo.toml",
        "Cargo.lock",
        "crates/desktop/Cargo.toml",
        "crates/mcp-server/Cargo.toml",
    ]:
        files[SHA, path] = (ROOT / path).read_bytes()

    async def run():
        async with tool_session(deps=True) as (session, _):
            for path, pkg in [
                (MANIFEST, "vue"),
                ("app/pyproject.toml", "mcp"),
                ("Cargo.toml", "rmcp"),
                ("crates/mcp-server/Cargo.toml", "reqwest"),
            ]:
                args = {
                    "repository": REPO,
                    "manifest_path": path,
                    "sha": SHA,
                    "package_name": pkg,
                }
                data = await call_tool(session, "inspect_dependencies", args)
                item = data["dependencies"][0]
                assert item["version"] and item["direct"] and item["declared"]
                data["sources"][1] += "x"
                assert not valid_result("inspect_dependencies", args, data)

    asyncio.run(run())


def test_osv(api):
    files, queries = api

    async def run():
        async with tool_session(deps=True) as (session, _):

            async def read(**kw):
                return await call_tool(
                    session,
                    "check_vulnerabilities",
                    {"repository": REPO, **PACKAGE, **kw},
                )

            for version in ["", "^2.0.0"]:
                assert (await read(version=version))["status"] == "unknown"
            assert not queries
            result = await read()
            assert result["status"] == "matched"
            assert result["advisories"][0]["fixed_versions"] == ["2.0.1"]
            answer = deps.summary("安全", [result])
            assert "从最早版本起" in answer and "修复（不含） 2.0.1" in answer
            assert "https://osv.dev/vulnerability/TEST-1" in answer
            assert "5.0.0" not in answer
            assert queries == [
                {"package": {"name": "shared", "ecosystem": "npm"}, "version": "2.0.0"}
            ]
            result["advisories"][0]["source_url"] = "https://untrusted.example"
            assert not valid_result(
                "check_vulnerabilities", dict(repository=REPO, **PACKAGE), result
            )
            for response, expected in [
                ({}, "not_found"),
                ({"vulns": []}, "not_found"),
                (403, "unknown"),
                (503, "unknown"),
                ({"vulns": [{}]}, "unknown"),
                ({"error": "invalid", "vulns": [ADVISORY]}, "unknown"),
                ({"next_page_token": "x", "vulns": []}, "unknown"),
            ]:
                files["osv"] = response
                data = await read()
                assert data["status"] == expected
                assert "确定安全" not in deps.summary("确定安全", [data])
            with pytest.raises(QueryError):
                await read(ecosystem="invalid")

    asyncio.run(run())


def test_advisory_range_boundaries_and_explicit_versions():
    record = {
        "ranges": [
            {"events": [{"introduced": "1.2.0"}, {"last_affected": "1.3.1"}]},
            {"events": [{"introduced": "2.0.0"}, {"limit": "3.0.0"}]},
        ],
        "versions": ["1.0.1", "1.0.3"],
    }
    scope = deps._affected(record)
    assert "起始（含） 1.2.0" in scope and "最后受影响（含） 1.3.1" in scope
    assert "上限（不含） 3.0.0" in scope
    record["ranges"] = []
    assert deps._affected(record) == "列明版本 1.0.1、1.0.3"


@pytest.mark.parametrize(
    "path", ["./web/package.json", "web/package-lock.json", "./web/package-lock.json"]
)
def test_pr_canonical_manifest(path):
    target = {"repository": REPO, "kind": "pr", "value": "42"}

    def bind(**args):
        return repository_call(
            "diff_lockfile",
            json.dumps(args),
            target,
            "比较 web/package-lock.json 依赖变化",
            [],
        )

    assert bind(manifest_path=path) == {
        "repository": REPO,
        "pr_number": 42,
        "manifest_path": MANIFEST,
    }
    for bad in (
        "../web/package.json",
        "/web/package-lock.json",
        "other/package.json",
        "web/../package-lock.json",
        "web/",
        "/package.json",
    ):
        with pytest.raises(ValueError):
            bind(manifest_path=bad)
    with pytest.raises(ValueError):
        bind(manifest_path=path, pr_number=43)
    with pytest.raises(ValueError):
        bind(manifest_path=path, pr_number=42, base_sha=BASE, head_sha=SHA)


def test_pr_drift_and_file_binding():
    first = {"pr_number": 42, "overview": {"base_sha": BASE, "head_sha": SHA}}
    with pytest.raises(ValueError, match="变化"):
        deps.check_chain(
            [first], {"pr_number": 42, "base_sha": BASE, "head_sha": "c" * 40}
        )
    target = {"kind": "file", "value": LOCK, "sha": SHA, "repository": REPO}
    args = {"manifest_path": MANIFEST, "sha": SHA[:7]}
    assert (
        repository_call(
            "inspect_dependencies", json.dumps(args), target, "列出直接依赖", []
        )["sha"]
        == SHA
    )
    for path in ("../package.json", "package.json", "other/package.json"):
        with pytest.raises(ValueError):
            repository_call(
                "inspect_dependencies",
                json.dumps({**args, "manifest_path": path}),
                target,
                "列出直接依赖",
                [],
            )


@pytest.mark.parametrize("pr", [True, False])
def test_agent_chain(api, history, monkeypatch, pr):
    target = (
        None
        if pr
        else {
            "repository": REPO,
            "kind": "range",
            "base": "main",
            "baseKind": "branch",
            "value": "v1",
            "valueKind": "tag",
            "sha": SHA,
            "base_sha": BASE,
        }
    )
    question = (
        "PR #42 " if pr else ""
    ) + "比较 web/package.json 依赖变化，检查引入链与漏洞"
    diff = {"pr_number": 42} if pr else {"base_sha": BASE, "head_sha": SHA}
    monkeypatch.setattr(
        agent,
        "complete",
        AsyncMock(
            side_effect=[
                proposal("diff_lockfile", manifest_path=MANIFEST, **diff),
                proposal(
                    "inspect_dependencies",
                    manifest_path=MANIFEST,
                    sha=SHA,
                    package_name="shared",
                ),
                proposal("check_vulnerabilities", **PACKAGE),
                {"content": "shared 存在已知公告。"},
            ]
        ),
    )
    task = asyncio.run(agent.run_query(history, REPO, question, target=target))
    assert task["status"] == "succeeded", task["detail"]
    assert not history.get(task["id"]).get("invalidEvidence")
    assert len([e for e in task["events"] if e["kind"] == "tool_result"]) == 3
    assert ". → a@1.0.0 → shared@2.0.0" in task["detail"]
    assert "影响范围" in task["detail"] and "TEST-1" in task["detail"]
    if pr:
        tools = agent.complete.await_args_list[0].args[1]["tools"]
        assert [t["function"]["name"] for t in tools] == ["diff_lockfile"]
        params = tools[0]["function"]["parameters"]
        assert set(params["properties"]) == {
            "manifest_path",
            "page",
            "pr_number",
            "tool_ranking",
        }
        assert params["properties"]["tool_ranking"]["maxItems"] == 1
        assert params["properties"]["pr_number"]["enum"] == [42]
    for name, args in [
        ("inspect_dependencies", {"sha": "c" * 40, "manifest_path": MANIFEST}),
        ("check_vulnerabilities", deepcopy(PACKAGE)),
    ]:
        with pytest.raises(ValueError):
            repository_call(
                name,
                json.dumps(args),
                target or {"repository": REPO, "kind": "pr", "value": "42"},
                question,
                [],
            )


def test_unknown_version_requires_no_sha_or_external_request(api, history, monkeypatch):
    _, requests = api
    target = {"kind": "repository", "value": "", "repository": REPO}
    prompt = "查 npm 包 shared 的漏洞公告。我不知道锁定版本，请核对能否得出结论，不要猜测版本。"
    monkeypatch.setattr(
        agent,
        "complete",
        AsyncMock(
            side_effect=[
                proposal(
                    "check_vulnerabilities", ecosystem="npm", package_name="shared"
                ),
                {"content": "确定安全"},
            ]
        ),
    )
    task = asyncio.run(agent.run_query(history, REPO, prompt, target=target))
    assert task["status"] == "succeeded" and "版本不明" in task["detail"]
    assert "确定安全" not in task["detail"] and not requests
    assert [
        t["function"]["name"]
        for t in agent.complete.await_args_list[0].args[1]["tools"]
    ] == ["check_vulnerabilities"]
    assert not deps.advisory_only("查 PR #42 的依赖漏洞", target)
    assert not deps.advisory_only("查 123abcd 的依赖漏洞", target)
    assert not history.get(task["id"]).get("invalidEvidence")


def test_chain_kept_when_model_includes_safety_caveat(api, history, monkeypatch):
    files, _ = api
    files["osv"] = {}
    target = {
        "kind": "file",
        "value": MANIFEST,
        "repository": REPO,
        "sha": SHA,
        "base": "main",
        "baseKind": "branch",
    }
    monkeypatch.setattr(
        agent,
        "complete",
        AsyncMock(
            side_effect=[
                proposal(
                    "inspect_dependencies",
                    sha=SHA,
                    manifest_path=MANIFEST,
                    package_name="shared",
                ),
                proposal("check_vulnerabilities", **PACKAGE),
                {
                    "content": "引入者是 a。\n. → a@1.0.0 → shared@2.0.0 未检出不能证明安全。"
                },
            ]
        ),
    )
    task = asyncio.run(
        agent.run_query(history, REPO, "查 shared 的依赖路径和漏洞公告", target=target)
    )
    assert task["status"] == "succeeded", task["detail"]
    assert "已核实的上游包 · a@1.0.0" in task["detail"]
    assert "锁定版本 2.0.0" in task["detail"]
    assert ". → a@1.0.0 → shared@2.0.0" in task["detail"]
    assert "未检出公告，不能证明安全" in task["detail"]
    assert "shared@3.0.0" not in task["detail"]
    assert not history.get(task["id"]).get("invalidEvidence")

"""通过真实 SDK 和 Rust MCP 子进程执行命令行查询，模型与 GitHub 由本机 HTTP 服务模拟。"""

import asyncio
import io
import json
import logging
import os
import re
import sqlite3
import subprocess
import sys
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from time import monotonic

import mcp
import pytest

from traceable_agent import agent, cli, desktop, llm_chat, services
from traceable_agent.history import History
from traceable_agent.model_config import resolve_model_config

SOURCE = "https://github.com/owner/repo/pull/42"
PULL = "/repos/owner/repo/pulls/42"
COMMENTS = "/repos/owner/repo/issues/42/comments?per_page=50"
NEXT = '<https://api.github.com/example?page=2>; rel="next"'
PR = {
    "number": 42,
    "title": "完善搜索",
    "body": "支持中文\n控制字符\x1b[31m",
    "state": "closed",
    "draft": False,
    "user": {"login": "author"},
    "head": {"sha": "a" * 40, "ref": "search", "repo": {"full_name": "author/repo"}},
    "base": {"sha": "b" * 40, "ref": "main", "repo": {"full_name": "owner/repo"}},
    "created_at": "2026-01-01T00:00:00Z",
    "updated_at": "2026-01-05T00:00:00Z",
    "merged": True,
    "merged_at": "2026-01-04T00:00:00Z",
    "merged_by": {"login": "maintainer"},
    "commits": 3,
    "changed_files": 2,
    "additions": 18,
    "deletions": 5,
}
COMMENT = {
    "id": 811,
    "user": {"login": "reviewer"},
    "body": "请补充测试\x1b[2J",
    "created_at": "2026-01-02T00:00:00Z",
    "updated_at": "2026-01-03T00:00:00Z",
    "html_url": SOURCE + "#issuecomment-811",
}


class FakeAPIs(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def respond(self, data, status=200, link=None):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        if self.server.echo and self.headers.get("Authorization"):
            self.send_header("X-Request-Id", self.headers["Authorization"])
        if link:
            self.send_header("Link", link)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.server.paths.append(self.path)
        self.server.github_auth.append(self.headers.get("Authorization"))
        if self.path == PULL:
            count = 51 if self.server.more_comments else len(self.server.comments)
            return self.respond({**PR, "comments": count})
        if self.path == COMMENTS:
            return self.respond(
                self.server.comments,
                status=self.server.comments_status,
                link=NEXT if self.server.more_comments else None,
            )
        if self.path != PULL + "/files?per_page=100":
            return self.respond({}, status=404)
        self.respond(
            [
                {
                    "filename": "新文件",
                    "status": "renamed",
                    "previous_filename": "旧文件",
                    "additions": 3,
                    "deletions": 2,
                }
            ],
            link=NEXT,
        )

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append(request)
        self.server.routes.append((self.path, self.headers.get("Authorization")))
        if self.path == "/missing-model/chat/completions":
            return self.respond({"error": {"message": "Unknown model: abc"}}, 404)
        if self.path == "/missing-route/chat/completions":
            return self.respond({"error": {"message": "Unknown route"}}, 404)
        if self.path.startswith("/probe"):
            truncated = self.path.startswith("/probe-short/") or (
                self.path.startswith("/probe-tool-short/") and "tools" in request
            )
            msg = {"role": "assistant", "content": "OK"}
            if truncated:
                msg["content"] = "O"
            if "tools" in request:
                msg = {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "id": 7 if self.path.startswith("/probe-id/") else "test-1",
                            "type": "function",
                            "function": {
                                "name": "connection_ping",
                                "arguments": '{"number":7}',
                            },
                        }
                    ],
                }
            return self.respond(
                {
                    "id": "probe",
                    "object": "chat.completion",
                    "created": 1,
                    "model": "mock",
                    "choices": [
                        {
                            "index": 0,
                            "message": msg,
                            "finish_reason": "length" if truncated else "stop",
                        }
                    ],
                }
            )
        if self.path == "/redirect/chat/completions":
            self.send_response(307)
            self.send_header("Location", "/other/chat/completions")
            self.end_headers()
            return
        if self.path == "/denied/chat/completions":
            return self.respond(
                {"error": self.headers.get("Authorization")}, status=401
            )
        if self.path == "/unsupported/chat/completions":
            return self.respond(
                {
                    "error": {
                        "param": "reasoning_effort",
                        "message": self.headers.get("Authorization"),
                    }
                },
                status=400,
            )
        messages = request["messages"]
        # 根据本轮对话中已有的工具结果推进预设调用序列，历史请求不影响下一次查询。
        step = sum(m["role"] == "tool" for m in messages)
        if step < len(self.server.calls):
            question = next(m["content"] for m in messages if m["role"] == "user")
            number = int(re.search(r"#(\d+)", question)[1])
            message = {
                "role": "assistant",
                "reasoning_content": "internal-reasoning",
                "tool_calls": [
                    {
                        "id": f"call-{step + 1}",
                        "type": "function",
                        "function": {
                            "name": self.server.calls[step],
                            "arguments": json.dumps({"pr_number": number}),
                        },
                    }
                ],
            }
        else:
            message = {
                "role": "assistant",
                "content": "<thinking>internal-block</thinking>模拟模型摘要",
                "reasoning": "internal-extra",
            }
            if self.server.echo:
                message["content"] += self.headers.get("Authorization", "")
        self.respond(
            {
                "id": "local-test",
                "object": "chat.completion",
                "model": self.server.served_model or request["model"],
                "usage": self.server.usage,
                "created": 1,
                "choices": [
                    {
                        "index": 0,
                        "message": message,
                        "finish_reason": (
                            "length"
                            if self.server.truncate_at == step
                            else "tool_calls" if "tool_calls" in message else "stop"
                        ),
                    }
                ],
            }
        )


@contextmanager
def _server():
    with ThreadingHTTPServer(("127.0.0.1", 0), FakeAPIs) as server:
        server.requests = []
        server.truncate_at = None
        server.routes = []
        server.echo = False
        server.served_model = None
        server.usage = None
        server.paths = []
        server.github_auth = []
        server.calls = ["list_pr_files"]
        server.comments = [COMMENT]
        server.comments_status = 200
        server.more_comments = False
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.parametrize("step", [0, 1])
def test_truncated_query_never_succeeds_or_dispatches_cut_off_calls(
    apis, tmp_path, step
):
    apis.truncate_at = step
    apis.usage = {"prompt_tokens": 40, "completion_tokens": 12, "total_tokens": 52}
    with History(tmp_path / "truncated.db") as history:
        task = asyncio.run(
            agent.run_query(history, "owner/repo", "PR #42 改了哪些文件？")
        )
        assert task["status"] == "failed" and "截断" in task["detail"]
        assert bool(task.get("has_result")) == bool(step)
        assert len(apis.requests) == step + 1
        assert [e["kind"] for e in task["events"]].count("tool_request") == step
        call = task["execution"]["calls"][-1]
        assert call["finishReason"] == "length" and call["totalTokens"] == 52


def test_truncated_chat_marks_partial_text_and_excludes_it_from_followup(apis):
    apis.calls = []
    apis.truncate_at = 0
    execution = {}
    answer = llm_chat.ask_model("第一轮", execution=execution)
    assert "模拟模型摘要" in answer and "截断" in answer
    turn = {"prompt": "第一轮", "answer": answer, "task": None, "execution": execution}
    assert llm_chat.chat_messages([turn], "追问") == [
        {"role": "user", "content": "追问"}
    ]


@pytest.fixture
def second_model():
    with _server() as server:
        yield server


@pytest.fixture
def apis(monkeypatch):
    if not services.SERVER.is_file():
        pytest.fail("请先运行 cargo build --locked -p traceable-mcp-server")
    with _server() as server:
        url = f"http://127.0.0.1:{server.server_port}"
        monkeypatch.setenv("LLM_API_KEY", "local-test-credential")
        monkeypatch.setenv("LLM_BASE_URL", url + "/v1")
        monkeypatch.setenv("LLM_MODEL", "mock-model")
        monkeypatch.setenv("NO_PROXY", "127.0.0.1")
        stdio = mcp.stdio_client

        def local_stdio(params):
            # 仅向本次测试的 Rust 子进程传入本地地址，保留真实的初始化与工具发现流程。
            params.env = {"TRACEABLE_GITHUB_API": url}
            return stdio(params)

        monkeypatch.setattr(mcp, "stdio_client", local_stdio)
        yield server


@pytest.mark.parametrize("budget,kept", [(8192, 2), (4096, 1), (2048, 0)])
def test_chat_reports_only_evidence_sent_after_trimming(
    apis, tmp_path, monkeypatch, capsys, budget, kept
):
    db = tmp_path / "history.sqlite3"
    monkeypatch.setattr(llm_chat, "DEFAULT_DATABASE", db)
    apis.calls = []
    ids = []
    with History(db) as history:
        # 两轮的回复和证据完全相同，裁剪后只能关联保留下来的任务。
        for _ in range(2):
            task = history.start("owner/repo", "PR #42 · files", thread_id="t")
            ids.append(task)
            args = {"repository": "owner/repo", "pr_number": 42}
            history.event(task, "validated", args, 0)
            history.event(
                task, "tool_request", {"name": "list_pr_files", "arguments": args}, 0
            )
            history.event(
                task,
                "tool_result",
                {
                    **args,
                    "source_url": SOURCE,
                    "incomplete": False,
                    "files": [
                        {"filename": "file-marker-" + "x" * 2400, "status": "added"}
                    ],
                },
                1,
            )
            history.finish(task, "succeeded", "ok", 2)
            history.append_turn("t", "files", "ok", task)
    request = {
        "thread_id": "t",
        "prompt": "继续",
        "model_config": {
            "api_key": "local-test-credential",
            "base_url": f"http://127.0.0.1:{apis.server_port}/v1",
            "model": "mock",
            "api_type": "chat_completions",
            "thinking": "default",
            "generation": {"maxTokens": 128, "contextLength": budget},
        },
    }
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(request)))
    llm_chat.main()
    reply = json.loads(capsys.readouterr().out)
    sent = json.dumps(apis.requests[0]["messages"])
    assert sent.count("file-marker-") == kept
    assert not any(identifier in sent for identifier in ids)
    assert reply["execution"]["evidenceTaskIds"] == ids[len(ids) - kept :]
    with History(db) as history:
        assert history.conversation("t")[-1]["execution"] == reply["execution"]


@pytest.fixture
def command(monkeypatch, tmp_path, capsys):
    db = tmp_path / "records.sqlite3"

    def run(*args, code=0):
        monkeypatch.setattr(
            sys, "argv", ["traceable-agent", "--database", str(db), *args]
        )
        assert cli.main() == code, capsys.readouterr()
        return capsys.readouterr().out

    return run


def test_catalog_is_discovered_without_model_or_github_requests(apis, monkeypatch):
    monkeypatch.delenv("LLM_API_KEY")
    tools = asyncio.run(services.tool_catalog())
    assert {tool["name"] for tool in tools} == {
        "get_pr_overview",
        "list_pr_files",
        "list_pr_comments",
        "search_work_items",
        "get_issue",
        "get_commit",
        "list_path_commits",
    }
    assert all(tool["description"] for tool in tools)
    assert not apis.requests and not apis.paths


@pytest.mark.parametrize(
    "path,service,reply,tools,count",
    [
        ("probe", "ok", "ok", "ok", 2),
        ("probe-short", "ok", "length", "pending", 1),
        ("probe-tool-short", "ok", "ok", "length", 2),
        ("probe-id", "ok", "ok", "unsupported", 2),
        ("missing-model", "ok", "model", "pending", 1),
        ("missing-route", "address", "pending", "pending", 1),
        ("denied", "ok", "auth", "pending", 1),
        ("redirect", "address", "pending", "pending", 1),
        ("unsupported", "ok", "parameters", "pending", 1),
    ],
)
def test_manual_model_check(apis, monkeypatch, path, service, reply, tools, count):
    from traceable_agent.probe import check_model

    monkeypatch.setenv("LLM_BASE_URL", f"http://127.0.0.1:{apis.server_port}/{path}")
    check = asyncio.run(check_model(resolve_model_config()))
    assert check == {"service": service, "reply": reply, "tools": tools}
    assert not apis.paths
    assert len(apis.requests) == count
    assert "tools" not in apis.requests[0]


@pytest.mark.parametrize("fault", ["disconnect", "schema", "duplicate", "unknown"])
def test_pr_query_survives_isolated_service_fault(apis, command, monkeypatch, fault):
    from fixture_mcp import fixture_service

    monkeypatch.setattr(
        services, "BUILTINS", (*services.BUILTINS, fixture_service(fault))
    )
    apis.calls = ["list_pr_files"]
    output = command("query", "--full", "--repo", "owner/repo", "PR #42 改了什么？")
    task = json.loads(command("show", output.split()[0]))
    events = {e["kind"]: e["payload"] for e in task["events"]}
    assert "awaiting_confirmation" not in events
    assert events["mcp_ready"]["issues"]
    assert "other_tool" not in events["mcp_ready"]["tools"]
    assert apis.paths == [PULL + "/files?per_page=100"]
    assert task["status"] == "succeeded"


def test_pr_decline_stops_before_github(apis, command, monkeypatch):
    apis.calls = ["list_pr_files"]
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdin, "readline", lambda: "no")
    output = command(
        "query", "--confirm-tools", "--repo", "owner/repo", "PR #42 改了什么？", code=1
    )
    assert "cancelled" in output and not apis.paths and len(apis.requests) == 1


def test_github_credential_bootstrap_is_not_a_tool(apis, monkeypatch):
    token = "synthetic-github-credential"
    stdio = mcp.stdio_client

    def verify_transport(params):
        assert token not in str(params)
        assert params.args == ["--github-stdin"]
        return stdio(params)

    async def discover():
        async with services.tool_session(token) as (_, tools):
            assert len(tools) == 7
            assert token not in str(tools)

    monkeypatch.setattr(mcp, "stdio_client", verify_transport)
    asyncio.run(discover())
    assert not apis.requests and not apis.paths


def test_chat_completions_preserves_model_specific_effort(second_model):
    second_model.calls = []
    profile = {
        "base_url": f"http://127.0.0.1:{second_model.server_port}/v1",
        "api_type": "chat_completions",
        "api_key": "local-test-credential",
    }
    for model, effort in [
        ("provider/DeepSeek-Flash", "max"),
        ("other-model", "xhigh"),
        ("other-model", "ultra"),
    ]:
        config = resolve_model_config(
            {"model_config": {**profile, "model": model, "thinking": effort}}
        )
        llm_chat.ask_model("hello", config=config)
        request = second_model.requests[-1]
        assert request["model"] == model
        assert request["reasoning_effort"] == effort
        assert "thinking" not in request


def test_off_sampling_usage_and_chat_history(
    second_model, tmp_path, monkeypatch, capsys
):
    second_model.calls = []
    second_model.served_model = "actual-revision"
    second_model.usage = {
        "prompt_tokens": 45,
        "completion_tokens": 12,
        "total_tokens": 57,
        "completion_tokens_details": {"reasoning_tokens": 7},
        "reasoning": "internal-usage",
    }
    db = tmp_path / "chat.sqlite3"
    monkeypatch.setattr(llm_chat, "DEFAULT_DATABASE", db)
    fields = {
        "base_url": f"http://127.0.0.1:{second_model.server_port}/v1",
        "api_type": "chat_completions",
        "model": "generic",
        "thinking": "off",
        "api_key": "local-test-credential",
        "generation": {
            "timeoutSeconds": 19,
            "temperature": 0,
            "topP": 0.8,
            "maxTokens": 64,
            "contextLength": 4096,
        },
    }
    request = {"thread_id": "thread", "prompt": "hello", "model_config": fields}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(request)))
    llm_chat.main()
    reply = json.loads(capsys.readouterr().out)
    assert reply["answer"] == "模拟模型摘要"
    assert measured(reply["execution"], "chat") == {
        **fields["generation"],
        "evidenceTaskIds": [],
        "model": "generic",
        "thinking": "off",
        "calls": [
            {
                "model": "actual-revision",
                "promptTokens": 45,
                "completionTokens": 12,
                "totalTokens": 57,
                "reasoningTokens": 7,
            }
        ],
    }
    (sent,) = second_model.requests
    assert sent["reasoning_effort"] == "none"
    assert (
        sent["max_tokens"] == 64 and sent["temperature"] == 0 and sent["top_p"] == 0.8
    )
    assert set(sent) == {
        "model",
        "reasoning_effort",
        "max_tokens",
        "temperature",
        "top_p",
        "messages",
    }
    with History(db) as history:
        assert history.conversation("thread")[0]["execution"] == reply["execution"]
    assert b"internal-" not in db.read_bytes()
    assert b"local-test-credential" not in db.read_bytes()
    config = resolve_model_config(
        {"model_config": {**fields, "model": "DeepSeek-flash", "generation": {}}}
    )
    llm_chat.ask_model("hello", config=config)
    assert second_model.requests[-1]["thinking"] == {"type": "disabled"}
    assert "reasoning_effort" not in second_model.requests[-1]


def test_unsupported_effort_reports_safe_error_without_replaying_failure(
    second_model, tmp_path, monkeypatch, capsys
):
    db = tmp_path / "failure.sqlite3"
    monkeypatch.setattr(llm_chat, "DEFAULT_DATABASE", db)
    second_model.calls = []
    url = f"http://127.0.0.1:{second_model.server_port}"
    fields = {
        "base_url": url + "/unsupported",
        "api_type": "chat_completions",
        "model": "generic",
        "thinking": "high",
        "api_key": "local-test-credential",
    }
    request = {"thread_id": "retry", "prompt": "failed", "model_config": fields}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(request)))
    with pytest.raises(SystemExit) as exit_info:
        llm_chat.main()
    assert exit_info.value.code == 1
    output = capsys.readouterr()
    assert "跟随模型默认" in json.loads(output.out)["error"]
    assert "local-test-credential" not in output.out + output.err
    with History(db) as history:
        assert history.conversation("retry") == []
    with sqlite3.connect(db) as connection:
        (stored,) = connection.execute(
            "SELECT execution FROM model_executions WHERE failed_thread_id='retry'"
        ).fetchone()
    connection.close()
    assert measured(json.loads(stored), "chat", "failed")["calls"] == [
        {
            "model": "generic",
            "http_status": 400,
            "promptTokens": None,
            "completionTokens": None,
            "totalTokens": None,
        }
    ]
    assert b"local-test-credential" not in db.read_bytes()
    request["prompt"] = "retry"
    fields.update(thinking="default", base_url=url + "/v1")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(request)))
    llm_chat.main()
    assert json.loads(capsys.readouterr().out)["answer"] == "模拟模型摘要"
    retry = second_model.requests[-1]
    assert "reasoning_effort" not in retry and "failed" not in str(retry)


def test_desktop_snapshot_and_redacted_history(
    apis, second_model, command, tmp_path, monkeypatch, capsys, caplog
):
    # 模拟两个不同 API 根地址和一套无关的 SDK 环境变量。
    key = "session-credential"
    raw = {
        "base_url": f"http://127.0.0.1:{second_model.server_port}/other/",
        "api_type": "chat_completions",
        "model": "second-model",
        "thinking": "medium",
        "api_key": key,
    }
    monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", "authorization: Bearer unrelated-key")
    caplog.set_level(logging.DEBUG)
    for name in ("openai._base_client", "httpcore2.http11"):
        caplog.set_level(logging.DEBUG, logger=name)
    apis.echo = second_model.echo = True
    db = tmp_path / "records.sqlite3"
    monkeypatch.setattr(llm_chat, "DEFAULT_DATABASE", db)
    apis.calls = second_model.calls = []
    for selection in ({}, {"model_config": raw}):
        chat = {"thread_id": "thread", "prompt": "hello", **selection}
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(chat)))
        llm_chat.main()
        output = capsys.readouterr()
        assert json.loads(output.out)["answer"] == "模拟模型摘要Bearer [REDACTED]"
        assert not output.err

    # 模拟桌面进程在收到结果前一直持有控制管道，保留实际的 Agent、MCP 和 GitHub 请求。
    second_model.calls = ["list_pr_files"]
    request = {
        "action": "query",
        "repository": "owner/repo",
        "question": "PR #42 改了什么？",
        "thread_id": "thread",
        "prompt": "PR 文件",
        "model_config": raw,
    }
    spawn = mcp.client.stdio._create_platform_compatible_process
    environments = []

    async def capture_environment(*args, **kwargs):
        environments.append(kwargs["env"])
        return await spawn(*args, **kwargs)

    monkeypatch.setattr(
        mcp.client.stdio, "_create_platform_compatible_process", capture_environment
    )
    read_fd, write_fd = os.pipe()
    with History(db) as history, os.fdopen(read_fd, "rb", buffering=0) as reader:
        try:
            task = desktop._dispatch(history, request, monotonic(), reader)
        finally:
            os.close(write_fd)
        assert task["status"] == "succeeded"
        assert task["detail"] == "模拟模型摘要[REDACTED]"
        assert [
            e["payload"]["model"]
            for e in task["events"]
            if e["kind"] == "model_request"
        ] == ["second-model"] * 2
        assert len(history.conversation("thread")) == 3

    assert apis.routes == [("/v1/chat/completions", "Bearer local-test-credential")]
    assert second_model.routes == [("/other/chat/completions", f"Bearer {key}")] * 3
    assert apis.github_auth == [None] and not second_model.paths
    (first,) = apis.requests
    assert first["model"] == "mock-model" and "reasoning_effort" not in first
    assert "thinking" not in first
    assert all(
        r["model"] == "second-model" and r["reasoning_effort"] == "medium"
        for r in second_model.requests
    )
    output = capsys.readouterr()
    exported = command("show", task["id"])
    assert json.loads(exported) == task
    assert len(environments) == 1
    assert not any(name.startswith(("LLM_", "OPENAI_")) for name in environments[0])
    for secret in (key, "local-test-credential", "unrelated-key"):
        assert secret.encode() not in db.read_bytes()
        assert secret not in exported + output.out + output.err + caplog.text
        assert secret not in json.dumps(apis.requests + second_model.requests)
        assert secret not in str(environments)


@pytest.mark.parametrize("path,status", [("redirect", 307), ("denied", 401)])
def test_no_model_redirect_or_error_echo(apis, monkeypatch, path, status):
    monkeypatch.setenv("LLM_BASE_URL", f"http://127.0.0.1:{apis.server_port}/{path}")
    with pytest.raises(services.QueryError) as error:
        llm_chat.ask_model("hello")
    assert str(error.value) == f"模型服务返回 HTTP {status}。"
    assert error.value.__context__ is None
    assert len(apis.requests) == 1


@pytest.mark.skipif(
    not os.getenv("TRACEABLE_TEST_RESOURCE_DIR"), reason="需要指定 Windows 安装目录"
)
def test_installed_chat_and_reopen(apis, tmp_path):
    # 普通聊天与查询协议不同。以本机模拟模型验证安装包中的两个入口共用同一个库。
    runtime = Path(os.environ["TRACEABLE_TEST_RESOURCE_DIR"]) / "runtime"
    agent = runtime / "agent/traceable-agent.exe"
    data = tmp_path / "独立 数据"
    apis.calls = []

    def invoke(request, *args):
        result = subprocess.run(
            [agent, *args],
            cwd=tmp_path,
            env={
                **os.environ,
                "TRACEABLE_AGENT_DATA_DIR": str(data),
                "TRACEABLE_MCP_SERVER": str(runtime / "traceable-mcp-server.exe"),
            },
            input=json.dumps(request, ensure_ascii=False) + "\n",
            capture_output=True,
            encoding="utf-8",
            timeout=30,
            check=True,
        )
        return json.loads(result.stdout)

    prompt = "安装后还能看到这条消息吗？"
    reply = invoke({"thread_id": "test", "prompt": prompt}, "chat")
    assert reply["answer"] == "模拟模型摘要"
    assert apis.requests[0]["messages"][-1]["content"] == prompt
    rows = invoke({"action": "conversation", "id": "test"})["data"]
    assert rows[0]["prompt"] == prompt and rows[0]["answer"] == reply["answer"]
    assert rows[0]["execution"] == reply["execution"]
    assert len(apis.requests) == 1 and not apis.paths
    assert b"local-test-credential" not in (data / "history.sqlite3").read_bytes()


def test_experiment_validates_all_questions_before_sending(apis, command):
    command("experiment", "--repo", "owner/repo", "PR #42 文件", "缺少编号", code=2)
    assert not apis.requests and not apis.paths
    assert not command("history")


def test_experiment_applies_one_override_to_every_call(apis, command):
    output = command(
        "experiment",
        "--repo",
        "owner/repo",
        "--thinking",
        "low",
        "PR #42 改了哪些文件？",
        "PR #42 有没有重命名？",
    )
    assert output.count("模拟模型摘要") == 2
    assert len(apis.requests) == 4
    assert all(request["reasoning_effort"] == "low" for request in apis.requests)
    rows = command("history").splitlines()
    assert len(rows) == 2
    for row in rows:
        task = json.loads(command("show", row.split()[0]))
        assert task["execution"]["thinking"] == "low"
        assert len(task["execution"]["calls"]) == 2


def test_cli_query_then_reopen_history(apis, command, monkeypatch, tmp_path):
    db = tmp_path / "records.sqlite3"
    apis.usage = {"prompt_tokens": 150, "completion_tokens": 28, "total_tokens": 178}
    apis.served_model = "actual-model"

    output = command("query", "--repo", "owner/repo", "PR #42 改了哪些文件？")
    assert "模拟模型摘要" in output
    assert "renamed" in output and "旧文件 -> 新文件" in output
    assert "结果不完整" in output and "https://github.com/owner/repo/pull/42" in output
    first, second = apis.requests
    functions = [tool["function"] for tool in first["tools"]]
    assert len(functions) == 3
    assert {fn["name"] for fn in functions} == {
        "get_pr_overview",
        "list_pr_files",
        "list_pr_comments",
    }
    for fn in functions:
        expected = {"pr_number"}
        if fn["name"] != "get_pr_overview":
            expected.add("page")
        if fn["name"] == "list_pr_comments":
            expected.add("scope")
        assert set(fn["parameters"]["properties"]) == expected | {"tool_ranking"}
        assert fn["parameters"]["required"] == ["pr_number", "tool_ranking"]
        assert fn["parameters"]["additionalProperties"] is False
    assert second["messages"][-1]["tool_call_id"] == "call-1"
    assert second["messages"][-2]["reasoning_content"] == "internal-reasoning"
    assert json.loads(second["messages"][-1]["content"])["incomplete"] is True

    failure = command("query", "--repo", "owner/repo", "PR #99 改了哪些文件？", code=1)
    assert "404" in failure
    monkeypatch.delenv("LLM_API_KEY")
    recent = command("history")
    for out, status in [(output, "succeeded"), (failure, "failed")]:
        task_id = out.split()[0]
        assert task_id in recent
        task = json.loads(command("show", task_id))
        assert task["status"] == status
        assert task["elapsed_ms"] >= 0
        assert measured(task["execution"], "decision") == {
            "model": "mock-model",
            "thinking": "default",
            "timeoutSeconds": 45,
            "calls": [
                {
                    "model": "actual-model",
                    "promptTokens": 150,
                    "completionTokens": 28,
                    "totalTokens": 178,
                }
            ]
            * (2 if status == "succeeded" else 1),
        }
        events = {e["kind"]: e["payload"] for e in task["events"]}
        assert events["model_request"]["model"] == "mock-model"
        assert events["tool_request"]["arguments"]["repository"] == "owner/repo"
        if status == "succeeded":
            assert events["tool_result"]["files"][0]["previous_filename"] == "旧文件"
        else:
            assert "404" in events["error"]["message"]
    assert apis.paths == [
        "/repos/owner/repo/pulls/42/files?per_page=100",
        "/repos/owner/repo/pulls/99/files?per_page=100",
    ]
    assert b"local-test-credential" not in db.read_bytes()
    assert b"internal-reasoning" not in db.read_bytes()
    assert b"internal-" not in db.read_bytes()


def test_overview_and_discussion_survive_two_tool_calls_and_reopen(apis, command):
    apis.calls = ["get_pr_overview", "list_pr_comments"]
    apis.more_comments = True
    output = command("query", "--repo", "owner/repo", "PR #42 的概况和讨论是什么？")
    assert apis.paths == [PULL, COMMENTS]
    assert "模拟模型摘要" in output and "完善搜索" in output
    assert "已合并" in output and "@maintainer" in output and "@author" in output
    assert "author/repo:search -> owner/repo:main" in output
    assert "3 次提交" in output and "+18 -5" in output
    assert "@reviewer" in output and COMMENT["updated_at"] in output
    assert COMMENT["html_url"] in output and "结果不完整" in output
    assert "支持中文" in output and "请补充测试" in output
    assert "\x1b" not in output and r"\x1b[31m" in output and r"\x1b[2J" in output

    task = json.loads(command("show", output.split()[0]))
    events = task["events"]
    calls = [e["payload"] for e in events if e["kind"] == "tool_request"]
    assert [call["name"] for call in calls] == apis.calls
    for call in calls:
        assert call["arguments"] == {"repository": "owner/repo", "pr_number": 42}
    overview, discussion = [e["payload"] for e in events if e["kind"] == "tool_result"]
    assert overview["source_url"] == discussion["source_url"] == SOURCE
    assert overview["overview"]["state"] == "merged"
    assert overview["overview"]["body"] == PR["body"]
    assert discussion["incomplete"] is True
    assert discussion["comments"][0]["body"] == COMMENT["body"]
    assert discussion["comments"][0]["source_url"] == COMMENT["html_url"]
    assert apis.requests[-1]["messages"][-1]["tool_call_id"] == "call-2"


def test_empty_discussion_and_non_pr_issue(apis, command):
    apis.calls = ["list_pr_comments"]
    apis.comments = []
    output = command("query", "--repo", "owner/repo", "PR #42 有哪些评论？")
    assert "0 条评论" in output and "结果不完整" not in output and SOURCE in output
    failure = command("query", "--repo", "owner/repo", "PR #99 主讨论区", code=1)
    assert "404" in failure
    # GitHub 的评论接口也接受普通 Issue 编号，必须先确认 PR 存在。
    assert apis.paths == [PULL, COMMENTS, "/repos/owner/repo/pulls/99"]


def test_discussion_failure_keeps_prior_overview_visible(apis, command):
    apis.calls = ["get_pr_overview", "list_pr_comments"]
    apis.comments_status = 403
    output = command("query", "--repo", "owner/repo", "PR #42 概况和评论", code=1)
    assert "403" in output and "任务未完成" in output
    assert "完善搜索" in output and SOURCE in output
    assert "请补充测试" not in output
    assert apis.paths == [PULL, COMMENTS]


def test_legacy_file_events_keep_only_latest_result_and_escape_paths(capsys):
    def result(path):
        return {
            "kind": "tool_result",
            "payload": {
                "source_url": SOURCE,
                "incomplete": False,
                "files": [{"filename": path, "status": "modified"}],
            },
        }

    cli._display(
        {
            "id": "task-1",
            "status": "succeeded",
            "elapsed_ms": 15,
            "detail": "完成\n第二行",
            "events": [result("旧结果"), result("新文件\n\x1b[2J")],
        }
    )
    output = capsys.readouterr().out
    assert "完成\n第二行" in output
    assert "旧结果" not in output and r"新文件\n\x1b[2J" in output
    assert "\x1b" not in output and output.count(SOURCE) == 1


def test_live_followup_after_two_chat_turns(apis, tmp_path, monkeypatch, capsys):
    db = tmp_path / "thread.sqlite3"
    monkeypatch.setattr(llm_chat, "DEFAULT_DATABASE", db)
    apis.calls = ["list_pr_files"]

    def query(prompt):
        with History(db) as history:
            return asyncio.run(
                agent.run_query(
                    history,
                    "owner/repo",
                    "PR #42 · " + prompt,
                    thread_id="one",
                    prompt=prompt,
                )
            )

    initial = query("变更文件")
    assert initial["status"] == "succeeded"
    apis.calls = []
    for prompt in ("你好", "刚才的文件在哪个目录"):
        monkeypatch.setattr(
            sys,
            "stdin",
            io.StringIO(json.dumps({"thread_id": "one", "prompt": prompt})),
        )
        llm_chat.main()
        reply = json.loads(capsys.readouterr().out)
        assert len(apis.paths) == 1 and "tools" not in apis.requests[-1]
    assert reply["execution"]["evidenceTaskIds"] == [initial["id"]]
    assert "新文件" in str(apis.requests[-1]["messages"])
    apis.calls = ["get_pr_overview"]
    latest = query("现在合并了吗")
    assert latest["id"] != initial["id"] and latest["status"] == "succeeded"
    assert apis.paths == [PULL + "/files?per_page=100", PULL]
    assert (
        next(e["payload"] for e in latest["events"] if e["kind"] == "tool_result")[
            "overview"
        ]["state"]
        == "merged"
    )


def measured(execution, purpose, status="succeeded"):
    calls = execution["calls"]
    assert len({c["request_id"] for c in calls}) == len(calls)
    for c in calls:
        assert c["request_id"] and c["purpose"] == purpose
        assert c["duration_ms"] >= 0 and c["ended_ms"] >= c["started_ms"]
        assert c["status"] == status
        assert c["usage_source"] == ("unknown" if status == "failed" else "provider")
    fields = {
        "request_id",
        "purpose",
        "duration_ms",
        "started_ms",
        "ended_ms",
        "status",
        "usage_source",
    }
    return {
        **execution,
        "calls": [{k: v for k, v in c.items() if k not in fields} for c in calls],
    }

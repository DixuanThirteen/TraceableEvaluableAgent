"""通过真实 SDK 和 Rust MCP 子进程执行命令行查询，模型与 GitHub 由本机 HTTP 服务模拟。"""

import asyncio
import json
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import mcp
import pytest

from traceable_agent import cli, services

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
    "head": {"ref": "search", "repo": {"full_name": "author/repo"}},
    "base": {"ref": "main", "repo": {"full_name": "owner/repo"}},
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
        if link:
            self.send_header("Link", link)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.server.paths.append(self.path)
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
                }
            ],
            link=NEXT,
        )

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append(request)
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
            message = {"role": "assistant", "content": "模拟模型摘要"}
        self.respond(
            {
                "id": "local-test",
                "object": "chat.completion",
                "model": request["model"],
                "created": 1,
                "choices": [
                    {
                        "index": 0,
                        "message": message,
                        "finish_reason": (
                            "tool_calls" if "tool_calls" in message else "stop"
                        ),
                    }
                ],
            }
        )


@pytest.fixture
def apis(monkeypatch):
    if not services.SERVER.is_file():
        pytest.fail("请先运行 cargo build --locked -p traceable-mcp-server")
    with ThreadingHTTPServer(("127.0.0.1", 0), FakeAPIs) as server:
        server.requests = []
        server.paths = []
        server.calls = ["list_pr_files"]
        server.comments = [COMMENT]
        server.comments_status = 200
        server.more_comments = False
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
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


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
    }
    assert all(tool["description"] for tool in tools)
    assert not apis.requests and not apis.paths


def test_cli_query_then_reopen_history(apis, command, monkeypatch, tmp_path):
    db = tmp_path / "records.sqlite3"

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
        assert list(fn["parameters"]["properties"]) == ["pr_number"]
        assert fn["parameters"]["required"] == ["pr_number"]
        assert fn["parameters"]["additionalProperties"] is False
    assert second["messages"][-1]["tool_call_id"] == "call-1"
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

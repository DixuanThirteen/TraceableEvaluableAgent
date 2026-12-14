"""Exercise both real SDKs over HTTP and stdio, without external services."""

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import mcp
import pytest

from traceable_agent import cli, services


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
        if self.path != "/repos/owner/repo/pulls/42/files?per_page=100":
            return self.respond({}, status=404)
        self.respond(
            [
                {
                    "filename": "新文件",
                    "status": "renamed",
                    "previous_filename": "旧文件",
                }
            ],
            link='<https://api.github.com/example?page=2>; rel="next"',
        )

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append(request)
        last = request["messages"][-1]
        if last["role"] == "user":
            number = int(last["content"].split("#")[1].split()[0])
            message = {
                "role": "assistant",
                "reasoning_content": "internal-reasoning",
                "tool_calls": [
                    {
                        "id": "call-1",
                        "type": "function",
                        "function": {
                            "name": "list_pr_files",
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
        url = f"http://127.0.0.1:{server.server_port}"
        monkeypatch.setenv("LLM_API_KEY", "local-test-credential")
        monkeypatch.setenv("LLM_BASE_URL", url + "/v1")
        monkeypatch.setenv("LLM_MODEL", "mock-model")
        monkeypatch.setenv("NO_PROXY", "127.0.0.1")
        stdio = mcp.stdio_client

        def local_stdio(params):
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


def test_cli_query_then_reopen_history(apis, monkeypatch, tmp_path, capsys):
    db = tmp_path / "records.sqlite3"

    def command(*args, code=0):
        monkeypatch.setattr(
            sys, "argv", ["traceable-agent", "--database", str(db), *args]
        )
        assert cli.main() == code, capsys.readouterr()
        return capsys.readouterr().out

    output = command("query", "--repo", "owner/repo", "PR #42 改了哪些文件？")
    assert "模拟模型摘要" in output
    assert "renamed" in output and "旧文件 -> 新文件" in output
    assert "结果不完整" in output and "https://github.com/owner/repo/pull/42" in output
    first, second = apis.requests
    assert first["tools"][0]["function"]["name"] == "list_pr_files"
    assert list(first["tools"][0]["function"]["parameters"]["properties"]) == [
        "pr_number"
    ]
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

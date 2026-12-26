"""真实模型及公开 GitHub 桌面协议验收。显式 --live 才会调用计费模型。"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from traceable_agent.llm_chat import ask_model
from traceable_agent.model_config import resolve_model_config
from traceable_agent.validation import history_results


def invoke(**request):
    with subprocess.Popen(
        [sys.executable, "-X", "utf8", "-m", "traceable_agent.desktop"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        encoding="utf-8",
    ) as proc:

        def send(data):
            proc.stdin.write(json.dumps(data) + "\n")
            proc.stdin.flush()

        send(request)
        for line in proc.stdout:
            res = json.loads(line)
            if res["type"] == "progress":
                ticket = res.get("budget", {}).get("ticket")
                if ticket is not None:
                    assert res["budget"]["tool"] == "get_issue" and not res[
                        "budget"
                    ].get("write")
                    send({"action": "decide", "ticket": ticket, "approve": True})
                continue
            if res["type"] == "error":
                raise ValueError(res["message"])
            return res["data"]
        raise RuntimeError(proc.wait())


OCTO = "octocat/Hello-World"
CLI = "cli/cli"
CASES = [
    (CLI, "pr", "15407", "这个 PR 合并到哪个分支了？", "get_pr_overview"),
    (CLI, "pr", "15407", "它都改了哪些文件？", "list_pr_files"),
    (CLI, "pr", "15407", "谁批准了这个 PR？请查看评审结论。", "list_pr_comments"),
    (
        CLI,
        "repository",
        "",
        "查一下最近打开且还没关闭的 Issue，列出前三个编号和标题。",
        "search_work_items",
    ),
    (OCTO, "issue", "12038", "这个Issue做了什么", "get_issue"),
    (OCTO, "commit", "7fd1a60", "这个提交具体改了哪些文件？", "get_commit"),
    (
        OCTO,
        "file",
        "README",
        "最近谁修改了这个文件？只看最近5次提交。",
        "list_path_commits",
    ),
    (
        CLI,
        "issue",
        "15390",
        "这个 Issue 有哪些关联 PR？再查关联 PR 是否合并。",
        "get_issue",
    ),
]


def quota_wait(detail):
    """只读验收最多等一次短限流。普通权限错误、未知恢复时间或长等待都直接报告。"""
    if not re.match(
        r"GitHub HTTP (403|429)：(?:API 请求额度已用尽|请求触发 GitHub API 速率限制)",
        detail,
    ):
        return None
    seconds = re.search(r"等待 (\d+) 秒", detail)
    reset = re.search(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)（北京时间 UTC\+8）", detail)
    if not (seconds or reset):
        return None
    delay = int(seconds[1]) if seconds else 0
    if reset:
        when = datetime.fromisoformat(reset[1]).replace(
            tzinfo=timezone(timedelta(hours=8))
        )
        delay = max(delay, when.timestamp() - time.time())
    return int(delay) + 1 if delay < 60 else None


def check(i):
    repo, kind, value, prompt, want = CASES[i - 1]
    target = {"repository": repo, "kind": kind, "value": value}
    if kind in ("commit", "file"):
        target.update(sha="7fd1a60b01f91b314f59955a4e4d4e80d8edf11d")
    if kind == "file":
        target.update(base="master", baseKind="branch")
    thread = "qa" + str(i)
    request = {
        "action": "query",
        "repository": repo,
        "thread_id": thread,
        "question": "PR #" + value + " · " + prompt if kind == "pr" else prompt,
        "target": None if kind == "pr" else target,
        "prompt": prompt,
        "interactive": True,
        "confirm_tools": i == 5,
    }
    t = invoke(**request)
    if t["status"] == "failed" and not any(
        e["kind"] in ("tool_result", "write_dispatched") for e in t["events"]
    ):
        wait = quota_wait(t["detail"])
        if wait is not None:
            print(i, "GitHub 限流，等待", wait, "秒后复验一次", flush=True)
            time.sleep(wait)
            t = invoke(**request)
    events = t["events"]
    tools = [e["payload"]["name"] for e in events if e["kind"] == "tool_request"]
    print(i, t["status"], tools, t["detail"][:220], flush=True)
    assert t["status"] == "succeeded" and want in tools
    turns = invoke(action="conversation", id=thread)
    assert turns[-1]["task"] == t and not t.get("invalidEvidence")
    if kind != "pr":
        assert t["target"] == target
        assert (
            len(next(e for e in events if e["kind"] == "mcp_ready")["payload"]["tools"])
            == 7
        )
    results = history_results(
        t["repository"],
        t["question"],
        ((e["kind"], e["payload"]) for e in events),
        status=t["status"],
    )
    assert len(results) == len(tools)
    result = results[tools.index(want)]
    if i == 1:
        assert result["overview"]["base_ref"] == "trunk" and "trunk" in t["detail"]
    if i == 2:
        assert len(result["files"]) == 2 and "helper_config" in t["detail"]
    if i == 3:
        assert result["meta"]["scope"] == "reviews" and "bagtoad" in t["detail"].lower()
    if i == 4:
        assert (
            result["filters"]["kind"] == "issue"
            and result["filters"]["state"] == "open"
        )
    if i == 5:
        assert any(e["kind"] == "confirmed" for e in events)
        execution = {}
        cfg = replace(resolve_model_config(), thinking="off", max_tokens=512)
        title = result["issue"]["title"]
        follow = ask_model(
            "刚才的 Issue 的原始标题是什么？只输出原文。",
            turns,
            config=cfg,
            execution=execution,
        )
        print("标题", title[:120], "追问", follow[:150], flush=True)
        assert execution.get("evidenceTaskIds") == [t["id"]] and title in follow
    if i == 6:
        assert result["commit"]["sha"] == target["sha"]
    if i == 7:
        assert (
            result["sample"]["revision_sha"] == target["sha"]
            and result["sample"]["path"] == "README"
        )
    if i == 8:
        assert "get_pr_overview" in tools and results[-1]["pr_number"] == 15407
    print(i, "verified", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("cases", type=int, nargs="*", choices=range(1, 9))
    options = parser.parse_args()
    failures = []
    with tempfile.TemporaryDirectory() as directory:
        os.environ["TRACEABLE_AGENT_DATA_DIR"] = directory
        for case in options.cases or range(1, 9):
            try:
                check(case)
            except (
                AssertionError,
                ValueError,
                RuntimeError,
                KeyError,
                IndexError,
            ) as error:
                failures.append(case)
                print(case, type(error).__name__, flush=True)
    if failures:
        raise SystemExit(f"验收未通过 {failures}")

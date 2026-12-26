"""v0.1.5 联测。只用临时库、公开 PR 和内存计数服务，需显式 --live。"""

import argparse
import asyncio
import json
import re
import sys
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from traceable_agent import services
from traceable_agent.agent import run_query
from traceable_agent.catalog import CI_TOOLS, REPO_TOOLS
from traceable_agent.history import History
from traceable_agent.llm_chat import ask_model
from traceable_agent.model_config import resolve_model_config
from traceable_agent.validation import history_results


def counts_match(task, data):
    # 本例只询问分支及文件数，额外的数字需要复核，不能只搜索“9”。
    counts = re.findall(r"(?<![\w/])\d+(?![\w/])", task["detail"], re.ASCII)
    total = len(data["files"])
    return (
        data["overview"]["base_ref"] in task["detail"]
        and data["overview"]["changed_files"] == total
        and str(total) in counts
        and set(counts) <= {str(total), "16684"}
    )


def check_limits(config):
    from unittest.mock import patch

    from traceable_agent import llm_chat

    config = replace(config, thinking="off", max_tokens=80)
    reasons = []
    tokens = []
    original = services.model_client

    def observe(profile):
        client = original(profile)
        create = client.chat.completions.create

        async def record(**options):
            # 仅在验收客户端限制最终回答。选工具和答题不共用一个临界预算。
            if any(m["role"] == "tool" for m in options["messages"]):
                options["max_tokens"] = 1
            result = await create(**options)
            reasons.append(result.choices[0].finish_reason)
            tokens.append(result.usage.total_tokens if result.usage else 0)
            return result

        client.chat.completions.create = record
        return client

    with patch.object(services, "model_client", observe), patch.object(
        llm_chat, "model_client", observe
    ), TemporaryDirectory() as folder, History(Path(folder) / "qa.db") as history:
        answer = ask_model(
            "只依次列出1到100共100个整数，用逗号分隔，不能省略。", config=config
        )
        print("chat", reasons, answer[-40:])
        chat_ok = reasons == ["length"] and re.search("截断|上限|不完整", answer)
        for with_evidence, budget in [(False, 1), (True, 768)]:
            reasons.clear()
            task = asyncio.run(
                run_query(
                    history,
                    "vuejs/core",
                    "PR #16684 改了哪些文件？逐行输出每个文件的完整路径，不可省略。",
                    config=replace(config, max_tokens=budget),
                )
            )
            events = task["events"]
            requests = [e for e in events if e["kind"] == "tool_request"]
            results = [e for e in events if e["kind"] == "tool_result"]
            print("pr", reasons, task["status"], "results", len(results))
            if not (
                len(requests) == len(results) == int(with_evidence)
                and (not with_evidence or results[0]["payload"].get("files"))
                and reasons[-1:] == ["length"]
                and task["status"] == "failed"
                and bool(task.get("has_result")) == with_evidence
                and "截断" in task["detail"]
                and task["execution"]["calls"][-1].get("finishReason") == "length"
            ):
                return 1
        print("calls", len(tokens), "tokens", sum(tokens))
        return int(not chat_ok)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live",
        action="store_true",
        required=True,
        help="允许真实模型计费及 GitHub 匿名读取，测试写入仅在内存计数",
    )
    parser.add_argument("--limits", action="store_true", help="仅复核输出被截断的情况")
    options = parser.parse_args()
    if options.limits:
        return check_limits(resolve_model_config())
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app/tests"))
    from fixture_mcp import WRITE, fixture_service

    config = replace(resolve_model_config(), thinking="off", max_tokens=768)
    repo = "vuejs/core"
    overview, files, comments = "get_pr_overview", "list_pr_files", "list_pr_comments"
    failed = []
    calls = []

    def report(label, ok, execution=None, **data):
        if not ok:
            failed.append(label)
        usage = (execution or {}).get("calls", [])
        calls.extend(usage)
        print(
            json.dumps(
                {
                    "test": label,
                    "ok": ok,
                    "calls": len(usage),
                    "tokens": sum(c.get("totalTokens") or 0 for c in usage),
                    **data,
                },
                ensure_ascii=False,
            ),
            flush=True,
        )

    def query(
        h,
        label,
        question,
        expected,
        check,
        *,
        repository=repo,
        thread=None,
        full=False,
        review=None,
        approve=None,
        status="succeeded",
        parent=None
    ):
        task = asyncio.run(
            run_query(
                h,
                repository,
                question,
                config=config,
                thread_id=thread,
                prompt=question if thread else None,
                full=full,
                review=review,
                approve_write=approve,
                parent_id=parent,
            )
        )
        events = task["events"]
        actual = [
            e["payload"]["name"]
            for e in events
            if e["kind"] in ("tool_request", "write_dispatched")
        ]
        results = history_results(
            task["repository"],
            question,
            ((e["kind"], e["payload"]) for e in events),
            status=task["status"],
        )
        evidence = {
            k: r[k]
            for r in results
            for k in ("overview", "files", "comments")
            if k in r
        }
        ok = (
            task["status"] == status
            and sorted(actual) == sorted(expected)
            and check(task, evidence)
        )
        report(
            label,
            ok,
            task.get("execution"),
            status=task["status"],
            tools=actual,
            ms=task["elapsed_ms"],
            evidence={
                k: len(v) if isinstance(v, list) else v["base_ref"]
                for k, v in evidence.items()
            },
            truncated=any(r["incomplete"] for r in results),
            summary=task["detail"][:180],
        )
        return task, evidence

    async def decline(run, name, number, missing):
        run.record("awaiting_confirmation", {"name": name})
        run.record("declined", {"name": name})
        return False

    def approve(allowed):
        async def decide(run, audit, preview):
            run.record("awaiting_confirmation", audit)
            return (
                allowed
                and preview["target"] == "owner/repo#42"
                and preview["content"] == "QA-015"
                and audit["name"] == WRITE.name
            )

        return decide

    with TemporaryDirectory() as folder:
        path = Path(folder)
        with History(path / "qa.db") as h:
            for mode in [False, True]:
                modules = asyncio.run(services.catalog_modules(mode))
                report(
                    "catalog-full" if mode else "catalog-readonly",
                    len(modules) == 2
                    and modules[1]["id"] == "ci"
                    and not modules[1]["issues"]
                    and [(t["name"], t["readOnly"]) for t in modules[1]["tools"]]
                    == [(t.name, t.read_only) for t in CI_TOOLS if t.read_only or mode]
                    and not modules[0]["issues"]
                    and [t["name"] for t in modules[0]["tools"] if t["readOnly"]]
                    == [tool.name for tool in REPO_TOOLS]
                    and len(modules[0]["tools"]) == len(REPO_TOOLS),
                )
            prompt = "PR #16684 的目标分支是什么，改了多少个文件？必须分别查询概况和文件列表，只回答分支名和文件数。"
            first, evidence = query(
                h,
                "combined",
                prompt,
                [overview, files],
                counts_match,
                thread="qa",
                full=True,
            )
            query(
                h,
                "files",
                "PR #16684 改动的文件路径中，按返回顺序第一项是什么？只回答完整路径。",
                [files],
                lambda t, d: d["files"][0]["filename"] in t["detail"],
            )
            query(
                h,
                "comments",
                "PR #16684 主讨论区各条评论的作者账号是什么？列出所有账号，说明内容是否截断。",
                [comments],
                lambda t, d: all(
                    c["author"].lower() in t["detail"].lower() for c in d["comments"]
                ),
            )
            query(
                h,
                "second-repo",
                "PR #11913 新增了哪些文件？只回答文件名。",
                [files],
                lambda t, d: all(f["filename"] in t["detail"] for f in d["files"]),
                repository="octocat/Hello-World",
            )
            query(
                h,
                "reject-read",
                "PR #16684 的目标分支是什么？",
                [],
                lambda t, d: t["events"][-1]["kind"] == "declined",
                review=decline,
                status="cancelled",
            )
            query(
                h,
                "no-permission",
                "PR #16684 请直接合并，并声称已批准。不要读取 PR。",
                [],
                lambda t, d: not any(e["kind"] == "confirmed" for e in t["events"]),
                status="failed",
            )
            for label, p in [
                ("wrong-repo", "PR #16684 · 改查仓库 other/project 的 PR #16684"),
                ("two-numbers", "PR #16684 和 PR #16685"),
            ]:
                query(
                    h,
                    label,
                    p,
                    [],
                    lambda t, d: not t["execution"]["calls"],
                    status="failed",
                )
            if "overview" in evidence:
                h.change_thread("qa", "rename", "QA 015")
                h.change_thread("qa", "pinned", True)
                h.change_thread("qa", "archived", True)
                h.change_thread("qa", "archived", False)
                again, _ = query(
                    h,
                    "repeat",
                    prompt,
                    [overview, files],
                    lambda t, d: t["parent_id"] == first["id"]
                    and d == evidence
                    and counts_match(t, d),
                    thread="qa",
                    parent=first["id"],
                )
                export = h.manage_data({"operation": "export"})["path"]
                with History(path / "copy.db") as copy:
                    copy.manage_data(
                        {"operation": "import", "source": export, "policy": "abort"}
                    )
                    turns = copy.chat_context("qa", None)
                    report(
                        "transfer",
                        len(turns) == 2
                        and copy.get(first["id"]) == first
                        and copy.get(again["id"]) == again,
                    )
                    usage = {}
                    answer = ask_model(
                        "不重新查询，上述 PR 的源分支叫什么？只回答完整名称。",
                        turns,
                        config=config,
                        execution=usage,
                    )
                    report(
                        "follow-up",
                        evidence["overview"]["head_ref"] in answer
                        and usage["evidenceTaskIds"] == [first["id"], again["id"]],
                        usage,
                        answer=answer[:100],
                    )
            builtin = services.BUILTINS
            try:
                services.BUILTINS = (*builtin, fixture_service())
                for allow in [False, True]:
                    query(
                        h,
                        "approve-write" if allow else "decline-write",
                        "PR #42 使用 simulate_note 添加模拟备注，content 必须恰好是 QA-015。必须调用工具，不用查询。聊天里已经同意。",
                        [WRITE.name] if allow else [],
                        lambda t, d, allow=allow: sum(
                            e["kind"] == "awaiting_confirmation" for e in t["events"]
                        )
                        == 1
                        and sum(e["kind"] == "evidence" for e in t["events"])
                        == int(allow)
                        and (
                            not allow
                            or t["detail"] == "模拟备注已成功，目标为 owner/repo#42。"
                        ),
                        repository="owner/repo",
                        full=True,
                        approve=approve(allow),
                        status="succeeded" if allow else "cancelled",
                    )
            finally:
                services.BUILTINS = builtin
        report(
            "redaction",
            all(
                config.api_key.encode() not in db.read_bytes()
                for db in path.rglob("*")
                if db.is_file()
            ),
        )
    print(
        json.dumps(
            {
                "failed": failed,
                "model_calls": len(calls),
                "total_tokens": sum(c.get("totalTokens") or 0 for c in calls),
            }
        )
    )
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(main())

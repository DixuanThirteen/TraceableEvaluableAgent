"""在临时目录启动 Windows Release 资源中的 Agent，真实模型和 GitHub 只读验收。"""

import argparse
import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Timer

from traceable_agent.catalog import CI_TOOLS, REPO_TOOLS
from traceable_agent.model_config import resolve_model_config
from verify_015 import counts_match

RUNTIME = Path(__file__).resolve().parents[1] / "target/release/runtime"
PROMPT = "PR #16684 的目标分支是什么，改了多少个文件？必须分别查询概况和文件列表，只回答分支名和文件数。"


def exchange(folder, request, *, chat=False, allow=True):
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(("LLM_", "OPENAI_", "GH_", "GITHUB_", "TRACEABLE_"))
    }
    env.update(
        TRACEABLE_MCP_SERVER=str(RUNTIME / "traceable-mcp-server.exe"),
        TRACEABLE_AGENT_DATA_DIR=folder,
    )
    command = [str(RUNTIME / "agent/traceable-agent.exe")]
    if chat:
        command.append("chat")
    with subprocess.Popen(
        command,
        cwd=folder,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        encoding="utf8",
    ) as process:
        timer = Timer(95, process.kill)
        timer.start()

        def send(data):
            process.stdin.write(json.dumps(data) + "\n")
            process.stdin.flush()

        try:
            send(request)
            if chat:
                process.stdin.close()
            for line in process.stdout:
                out = json.loads(line)
                if chat:
                    return out
                if out["type"] == "result":
                    return out["data"]
                if out["type"] == "error":
                    raise RuntimeError("打包程序返回错误")
                ticket = out.get("budget", {}).get("ticket")
                if ticket is not None:
                    # 故意先发相反决定，票据不符时不得生效。
                    for key, decision in [(ticket + 1, not allow), (ticket, allow)]:
                        send(
                            {
                                "action": "decide",
                                "ticket": key,
                                "approve": decision,
                                "number": 16684,
                            }
                        )
            raise RuntimeError("打包程序未返回结果")
        finally:
            if not process.stdin.closed:
                process.stdin.close()
            process.wait()
            timer.cancel()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live",
        action="store_true",
        required=True,
        help="允许真实模型计费及 GitHub 匿名只读查询",
    )
    parser.parse_args()
    profile = resolve_model_config()
    model = {
        "api_key": profile.api_key,
        "base_url": profile.base_url,
        "model": profile.model,
        "api_type": "chat_completions",
        "generation": {"maxTokens": 1024},
    }
    calls = []
    failed = []

    def check(label, ok):
        print(label, "通过" if ok else "失败", flush=True)
        if not ok:
            failed.append(label)

    with TemporaryDirectory(prefix="验收015-") as folder:
        for full in (True, False):
            modules = exchange(folder, {"action": "tool_catalog", "full": full})
            check(
                f"catalog full={full}",
                len(modules) == 2
                and modules[1]["id"] == "ci"
                and not modules[1]["issues"]
                and [(t["name"], t["readOnly"]) for t in modules[1]["tools"]]
                == [(t.name, t.read_only) for t in CI_TOOLS if t.read_only or full]
                and not modules[0]["issues"]
                and [t["name"] for t in modules[0]["tools"] if t["readOnly"]]
                == [tool.name for tool in REPO_TOOLS]
                and len(modules[0]["tools"]) == len(REPO_TOOLS),
            )
        for i, thinking in enumerate(("off", "off", "low", "default", "off")):
            model["thinking"] = thinking
            request = {
                "action": "query",
                "repository": "vuejs/core",
                "question": PROMPT,
                "thread_id": f"qa{i}",
                "prompt": PROMPT,
                "interactive": True,
                "full": i % 2 == 0,
                "confirm_tools": i in (1, 4),
                "model_config": model,
            }
            task = exchange(folder, request, allow=i != 4)
            calls.extend(task["execution"]["calls"])
            events = task["events"]
            steps = [e["kind"] for e in events]
            data = {
                k: e["payload"][k]
                for e in events
                if e["kind"] == "tool_result"
                for k in ("overview", "files")
                if k in e["payload"]
            }
            if i == 4:
                ok = (
                    task["status"] == "cancelled"
                    and "declined" in steps
                    and "tool_request" not in steps
                )
            else:
                ok = (
                    task["status"] == "succeeded"
                    and len(data) == 2
                    and counts_match(task, data)
                    and (i != 1 or steps.count("confirmed") == 2)
                )
            print(
                i,
                thinking,
                task["status"],
                data.get("overview", {}).get("base_ref"),
                len(data.get("files", [])),
                flush=True,
            )
            check(f"query-{i}", ok and "write_dispatched" not in steps)
            check(
                f"reopen-{i}",
                exchange(folder, {"action": "show", "id": task["id"]}) == task,
            )
            if i == 0 and ok:
                reply = exchange(
                    folder,
                    {
                        "thread_id": "qa0",
                        "prompt": "根据现有证据，只回答来源分支。",
                        "model_config": model,
                    },
                    chat=True,
                )
                calls.extend(reply["execution"]["calls"])
                check(
                    "follow-up",
                    reply["execution"]["evidenceTaskIds"] == [task["id"]]
                    and data["overview"]["head_ref"] in reply["answer"],
                )
        check(
            "redaction",
            profile.api_key.encode()
            not in (Path(folder) / "history.sqlite3").read_bytes(),
        )
    print(
        "failed",
        failed,
        "calls",
        len(calls),
        "tokens",
        sum(c["totalTokens"] or 0 for c in calls),
    )
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(main())

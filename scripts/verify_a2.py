"""显式开启后，用配置好的模型服务和一个公开 PR 复验 A2。仅打印状态和用量。"""

import argparse
import asyncio
import json
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from traceable_agent.agent import run_query
from traceable_agent.history import History
from traceable_agent.llm_chat import ask_model
from traceable_agent.model_config import ModelConfigError, resolve_model_config
from traceable_agent.services import QueryError


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live",
        required=True,
        action="store_true",
        help="允许真实模型计费及公开 GitHub 只读请求",
    )
    parser.add_argument("--only", choices=["chat", "pr"])
    args = parser.parse_args()
    config = resolve_model_config()
    with TemporaryDirectory() as directory, History(
        Path(directory) / "verify.db"
    ) as history:
        if args.only != "pr":
            execution = {}
            prompt = "只用数字回答，二加三等于几？"
            answer = ask_model(
                prompt,
                config=replace(config, thinking="off", max_tokens=64),
                execution=execution,
            )
            history.append_turn(
                "test", prompt, answer, execution=execution, secret=config.api_key
            )
            turn = history.conversation("test")[0]
            ok = "5" in turn["answer"] and len(turn["execution"]["calls"]) == 1
            print(json.dumps({"chat": ok, "execution": turn["execution"]}), flush=True)
            if not ok:
                return 1
        if args.only != "chat":
            task = asyncio.run(
                run_query(
                    history,
                    "vuejs/core",
                    "PR #16684 的目标分支是什么？只回答目标分支名。",
                    config=replace(config, thinking="low", max_tokens=1024),
                )
            )
            overview = next(
                (
                    event["payload"]["overview"]
                    for event in task["events"]
                    if event["kind"] == "tool_result" and "overview" in event["payload"]
                ),
                None,
            )
            ok = bool(
                task["status"] == "succeeded"
                and overview
                and overview["base_ref"] in task["detail"]
            )
            print(
                json.dumps(
                    {
                        "pr": ok,
                        "status": task["status"],
                        "overview": bool(overview),
                        "steps": [event["kind"] for event in task["events"]],
                        "error": task["detail"] if task["status"] == "failed" else None,
                        "execution": task.get("execution"),
                    }
                )
            )
            if not ok:
                return 1
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ModelConfigError, QueryError) as error:
        raise SystemExit(str(error)) from None

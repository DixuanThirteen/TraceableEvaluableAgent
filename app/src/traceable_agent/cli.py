"""CLI for online queries and offline inspection of SQLite history."""

import argparse
import asyncio
import json
import sqlite3
import sys
from pathlib import Path
from time import monotonic

from .history import History

ROOT = Path(__file__).resolve().parents[3]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="traceable-agent", description="查询 GitHub 公开仓库的 PR 变更文件"
    )
    parser.add_argument(
        "--database",
        type=Path,
        default=ROOT / "data/local/history.sqlite3",
        help="SQLite 文件，默认为项目下的 data/local/history.sqlite3",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    query = commands.add_parser("query", help="在线查询一个 PR")
    query.add_argument("--repo", required=True, help="绑定的公开仓库 owner/repo")
    query.add_argument("question", help="例如 PR #42 改了哪些文件？")
    commands.add_parser("history", help="列出最近 20 条任务")
    show = commands.add_parser("show", help="按任务 ID 查看完整记录（JSON）")
    show.add_argument("id")
    return parser


def _safe_text(value: str) -> str:
    return "".join(c if c.isprintable() else ascii(c)[1:-1] for c in value)


def _display(task: dict):
    print(f"{task['id']}  {task['status']}  {task['elapsed_ms']} ms")
    print(_safe_text(task["detail"]))
    # File paths and links come directly from the tool, even if summarization fails.
    for event in reversed(task["events"]):
        if event["kind"] == "tool_result":
            result = event["payload"]
            print(result["source_url"])
            if result["incomplete"]:
                print("注意：结果不完整，仅展示部分变更文件。")
            print(f"已取得 {len(result['files'])} 个文件")
            for file in result["files"]:
                name = _safe_text(file["filename"])
                if old := file.get("previous_filename"):
                    name = f"{_safe_text(old)} -> {name}"
                print(f"{_safe_text(file['status']):10}  {name}")
            break


def main() -> int:
    started = monotonic()
    if hasattr(sys.stdout, "reconfigure") and not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8")
    args = _parser().parse_args()
    try:
        with History(args.database) as history:
            if args.command == "history":
                for task in history.recent():
                    print(
                        task["id"],
                        task["started_at"],
                        task["status"],
                        task["repository"],
                        _safe_text(task["question"]),
                    )
            elif args.command == "show":
                task = history.get(args.id)
                if not task:
                    print("找不到该任务。", file=sys.stderr)
                    return 1
                print(json.dumps(task, ensure_ascii=False, indent=2))
            else:
                from .agent import run_query

                task = asyncio.run(
                    run_query(history, args.repo, args.question, started=started)
                )
                _display(task)
                return 0 if task["status"] == "succeeded" else 1
    except KeyboardInterrupt:
        print("任务已取消。", file=sys.stderr)
        return 130
    except (sqlite3.Error, OSError) as error:
        print(f"无法访问本地执行记录：{error}", file=sys.stderr)
        return 1
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

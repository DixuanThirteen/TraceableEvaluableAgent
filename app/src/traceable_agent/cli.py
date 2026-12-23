"""命令行入口。在线查询 PR，或离线查看 SQLite 中的任务与事件。"""

import argparse
import asyncio
import json
import sqlite3
import sys
from pathlib import Path
from time import monotonic

from .history import DEFAULT_DATABASE, History


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="traceable-agent",
        description="查询 GitHub 公开仓库的 PR 概况、变更文件和主讨论区",
    )
    parser.add_argument(
        "--database",
        type=Path,
        default=DEFAULT_DATABASE,
        help="SQLite 文件，默认为项目下的 data/local/history.sqlite3",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    query = commands.add_parser("query", help="在线查询一个 PR")
    query.add_argument("--repo", required=True, help="绑定的公开仓库 owner/repo")
    query.add_argument(
        "question", help="在问题中指定一个 PR，例如“PR #42 的主讨论区有哪些评论？”"
    )
    experiment = commands.add_parser(
        "experiment", help="冻结一次模型配置，依次运行一组 PR 问题"
    )
    experiment.add_argument("--repo", required=True, help="公开仓库 owner/repo")
    experiment.add_argument("--thinking", help="本批次的思考方式，省略时使用模型默认值")
    experiment.add_argument("questions", nargs="+", help="每项问题须指定一个 PR 编号")
    commands.add_parser("history", help="列出最近 20 条任务")
    show = commands.add_parser("show", help="按任务 ID 查看完整记录（JSON）")
    show.add_argument("id")
    return parser


def _safe_text(value: str) -> str:
    # 评论、文件名和模型回复都可能包含终端控制字符，显示时转义，保留原始证据。
    return "".join(c if c.isprintable() else ascii(c)[1:-1] for c in value)


def _line(text: str):
    print(_safe_text(text))


def _body(text: str):
    for line in text.splitlines():
        _line(f"  {line}")


def _overview(pr: dict):
    state = {"open": "开放中", "closed": "已关闭", "merged": "已合并"}.get(
        pr["state"], "未知"
    )
    if pr["draft"]:
        state += " · 草稿"
    _line(f"PR 概况 · {pr['title']}  [{state}]  @{pr['author']}")
    head = pr["head_repo"] or "来源仓库不可用"
    _line(f"{head}:{pr['head_ref']} -> {pr['base_repo']}:{pr['base_ref']}")
    _line(f"创建于 {pr['created_at']}  更新于 {pr['updated_at']}")
    if pr["merged_at"]:
        by = f"  合并人 @{pr['merged_by']}" if pr["merged_by"] else ""
        _line(f"合并于 {pr['merged_at']}{by}")
    _line(
        f"{pr['commits']} 次提交 · {pr['changed_files']} 个文件 · "
        f"+{pr['additions']} -{pr['deletions']} · {pr['comments']} 条主讨论区评论"
    )
    _body(pr["body"] or "暂无描述。")


def _files(files: list[dict]):
    print(f"已取得 {len(files)} 个文件")
    for file in files:
        name = _safe_text(file["filename"])
        if old := file.get("previous_filename"):
            name = f"{_safe_text(old)} -> {name}"
        print(f"{_safe_text(file['status']):10}  {name}")


def _comments(comments: list[dict]):
    print(f"主讨论区 · 已取得 {len(comments)} 条评论")
    for comment in comments:
        date = comment["created_at"]
        if comment["updated_at"] != date:
            date += f"  编辑于 {comment['updated_at']}"
        _line(f"@{comment['author']}  {date}  {comment['source_url']}")
        _body(comment["body"])


def _display(task: dict):
    print(f"{task['id']}  {task['status']}  {task['elapsed_ms']} ms")
    for line in task["detail"].splitlines():
        _line(line)
    # 每类工具只展示最近一次取得的证据。后续调用失败时，已取得的结果仍可核对。
    # 通过结果字段识别类型，兼容旧版仅含文件列表的记录。
    sections = {
        "overview": ("PR 概况", _overview),
        "files": ("变更文件", _files),
        "comments": ("主讨论区评论", _comments),
    }
    results = {}
    for event in task["events"]:
        if event["kind"] == "tool_result":
            payload = event["payload"]
            for key in sections:
                if key in payload:
                    results[key] = payload
    if not results:
        return
    if task["status"] != "succeeded":
        print("任务未完成，以下为已取得的工具结果。")
    _line(next(iter(results.values()))["source_url"])
    for key, result in results.items():
        label, render = sections[key]
        if result["incomplete"]:
            print(f"注意，结果不完整，仅展示部分{label}。")
        render(result[key])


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
            elif args.command == "experiment":
                from .experiment import Experiment

                batch = Experiment.freeze(thinking=args.thinking)
                succeeded = asyncio.run(
                    batch.run(history, args.repo, args.questions, on_result=_display)
                )
                return 0 if succeeded else 1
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

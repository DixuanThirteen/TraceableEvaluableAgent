"""命令行入口。在线查询 PR，或离线查看 SQLite 中的任务与事件。"""

import argparse
import asyncio
import json
import os
import sqlite3
import sys
from contextlib import suppress
from pathlib import Path
from threading import Thread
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
    query = commands.add_parser("query", help="在线查询 PR、GitHub Actions 或发布版本")
    query.add_argument(
        "--full", action="store_true", help="完整模式，每项写入仍须在终端单独批准"
    )
    query.add_argument(
        "--confirm-tools", action="store_true", help="逐次确认只读工具调用"
    )
    catalog = commands.add_parser("tools", help="核对本机内置工具清单")
    catalog.add_argument("--full", action="store_true", help="显示完整模式的工具")
    query.add_argument("--run", help="指定 GitHub Actions 运行 ID")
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
    if pr.get("head_sha") and pr.get("base_sha"):
        _line(f"head {pr['head_sha']}  base {pr['base_sha']}")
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
        counts = (
            f"  +{file['additions']} -{file['deletions']}"
            if "additions" in file and "deletions" in file
            else ""
        )
        print(f"{_safe_text(file['status']):10}  {name}{counts}")


def _comments(comments: list[dict], scope="discussion"):
    label = {"reviews": "评审", "inline": "行内讨论"}.get(scope, "主讨论区")
    print(f"{label} · 已取得 {len(comments)} 条评论")
    for comment in comments:
        date = comment["created_at"]
        if comment["updated_at"] != date:
            date += f"  编辑于 {comment['updated_at']}"
        _line(f"@{comment['author']}  {date}  {comment['source_url']}")
        if scope == "reviews":
            _line(comment["state"])
        if scope == "inline":
            _line(
                f"{comment['path']}  行号 {comment['line'] or comment['original_line'] or '未知'}"
            )
        _body(comment["body"])
        if comment.get("body_truncated"):
            print("正文已截断，请查看原文。")


def _display(task: dict):
    print(f"{task['id']}  {task['status']}  {task['elapsed_ms']} ms")
    for line in task["detail"].splitlines():
        _line(line)
    # 每类工具只展示最近一次取得的证据。后续调用失败时，已取得的结果仍可核对。
    # 通过结果字段识别类型，兼容旧版仅含文件列表的记录。
    sections = {
        "overview": ("PR 概况", _overview),
        "files": ("变更文件", _files),
        "comments": ("讨论与评审", _comments),
    }
    results = {}
    for event in task["events"]:
        if event["kind"] == "tool_result":
            payload = event["payload"]
            if (
                "releases" in payload
                or "target_sha" in payload
                and "commits" in payload
            ):
                _line(payload["source_url"])
                if "markdown" in payload:
                    for line in payload["markdown"].splitlines():
                        _line(line)
                else:
                    for key in (
                        "releases",
                        "commits",
                        "pulls",
                        "issues",
                        "excluded",
                        "missing",
                    ):
                        for row in payload.get(key, []):
                            _line(json.dumps(row, ensure_ascii=False))
            if "matches" in payload or "lines" in payload and "path" in payload:
                _line(json.dumps(payload, ensure_ascii=False))
            if any(k in payload for k in ("dependencies", "changes", "advisories")):
                _line(payload["source_url"])
                _line(payload["meta"]["fetched_at"])
                for row in payload.get("advisories", []):
                    _line(row["source_url"])
            if "runs" in payload or "jobs" in payload or "log" in payload:
                _line(payload["source_url"])
            for key in sections:
                if key in payload:
                    meta = payload.get("meta", {})
                    results[
                        (key, meta.get("scope", "discussion"), meta.get("page", 1))
                    ] = payload
    if not results:
        return
    if task["status"] != "succeeded":
        print("任务未完成，以下为已取得的工具结果。")
    _line(next(iter(results.values()))["source_url"])
    for (key, _, _), result in results.items():
        label, render = sections[key]
        if result["incomplete"]:
            print(f"注意，结果不完整，仅展示部分{label}。")
        if key == "comments":
            render(result[key], result.get("meta", {}).get("scope", "discussion"))
        else:
            render(result[key])


async def _ask(run, audit, lines):
    run.record("awaiting_confirmation", audit)
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        return False
    for line in lines:
        _line(line)
    print("输入 allow 允许本次，其他输入拒绝", flush=True)
    return await _read_decision() == "allow"


async def _choose_run(run, rows):
    run.record("needs_run", {"name": "list_run_jobs", "choices": rows})
    for r in rows:
        _line(
            " · ".join(
                str(r.get(k) or "未知")
                for k in (
                    "run_id",
                    "workflow",
                    "branch",
                    "updated_at",
                    "status",
                    "conclusion",
                )
            )
        )
    print("输入一个 CI 运行 ID，留空取消", flush=True)
    answer = await _read_decision()
    if not answer:
        return None
    return (
        int(answer)
        if answer.isascii() and answer.isdigit() and len(answer) <= 16
        else False
    )


async def _read_decision():
    loop = asyncio.get_running_loop()
    future = loop.create_future()

    def read():
        try:
            approved = sys.stdin.readline().strip()
        except (ValueError, OSError):
            approved = ""
        with suppress(RuntimeError):
            loop.call_soon_threadsafe(
                lambda: None if future.done() else future.set_result(approved)
            )

    # 任务超时后不等待阻塞在终端上的读取线程。
    Thread(target=read, daemon=True).start()
    return await future


async def _approve_write(run, audit, preview):
    return await _ask(
        run,
        audit,
        [
            "写入审批 · " + audit["name"],
            "原因 · " + preview["reason"],
            "目标 · " + preview["target"],
            "最终内容 · " + json.dumps(preview["content"], ensure_ascii=False),
            "影响 · " + preview["impact"],
        ],
    )


async def _review(run, name, number, missing):
    audit = {"name": name, "pr_number": number}
    ok = await _ask(
        run,
        audit,
        [
            f"只读查询 · {name} · {run.history.repository_for(run.task_id)}"
            + (f"#{number}" if number else "")
        ],
    )
    run.record("confirmed" if ok else "declined", audit)
    return ok


def main() -> int:
    started = monotonic()
    if hasattr(sys.stdout, "reconfigure") and not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8")
    args = _parser().parse_args()
    try:
        if args.command == "tools":
            from .services import catalog_modules

            modules = asyncio.run(catalog_modules(args.full))
            print(json.dumps(modules, ensure_ascii=False, indent=2))
            return 0 if any(m["tools"] for m in modules) else 1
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
                from . import deps, knowledge, release
                from .agent import run_query
                from .ci import requested

                target = None
                if args.run is not None:
                    target = {"repository": args.repo, "kind": "run", "value": args.run}
                elif requested(args.question, None) or deps.requested(
                    args.question, None
                ):
                    from .validation import extract_pr

                    try:
                        extract_pr(args.question, args.repo)
                    except ValueError:
                        target = {
                            "repository": args.repo,
                            "kind": "repository",
                            "value": "",
                        }
                task = asyncio.run(
                    run_query(
                        history,
                        args.repo,
                        args.question,
                        started=started,
                        full=args.full,
                        target=target,
                        github_token=(
                            os.getenv("TRACEABLE_GITHUB_TOKEN")
                            if requested(args.question, target)
                            or deps.requested(args.question, target)
                            or release.requested(args.question, target)
                            or knowledge.requested(args.question, target)
                            else None
                        ),
                        approve_write=_approve_write,
                        choose_run=(
                            _choose_run
                            if sys.stdin.isatty() and sys.stdout.isatty()
                            else None
                        ),
                        review=_review if args.confirm_tools else None,
                    )
                )
                if task["status"] == "succeeded" and any(
                    e["kind"] == "evidence"
                    and e["payload"].get("delivery") == "pending"
                    for e in task["events"]
                ):
                    from . import notifications

                    notifications.launch(history.path)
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

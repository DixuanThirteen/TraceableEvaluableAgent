"""从问题独立提取 PR 编号，核对模型参数及 MCP 返回的证据来源。"""

import json
import re
from collections import Counter
from datetime import datetime
from urllib.parse import quote

from . import ci, deps, knowledge, notifications, release
from .catalog import (
    CI_NAMES,
    CI_TOOLS,
    DEPS_NAMES,
    DEPS_TOOLS,
    DOCS_NAMES,
    DOCS_TOOLS,
    NOTIFY_NAMES,
    NOTIFY_TOOLS,
    PR_TOOLS,
    RELEASE_NAMES,
    RELEASE_TOOLS,
    REPO_TOOLS,
)

MAX_PR_NUMBER = 2_147_483_647
_SPECS = {
    tool.name: tool
    for tool in REPO_TOOLS
    + CI_TOOLS
    + DEPS_TOOLS
    + RELEASE_TOOLS
    + DOCS_TOOLS
    + NOTIFY_TOOLS
}
TOOL_RESULTS = {tool.name: tool.result for tool in PR_TOOLS}


_FILE_STATUSES = {
    "added",
    "removed",
    "modified",
    "renamed",
    "copied",
    "changed",
    "unchanged",
}

_OWNER = re.compile(r"[a-zA-Z0-9]+(?:-[a-zA-Z0-9]+)*")
_REPO = re.compile(r"[a-zA-Z0-9._-]{1,100}")
_SLUG = r"[a-z0-9-]+/[a-z0-9._-]+"
# a/b 也可能是分支名或文件路径。只有 GitHub 链接和明确提到仓库或 PR 的上下文才算仓库引用。
_REPO_MENTION = re.compile(
    rf"github\.com/({_SLUG})(?![\w.-])|(?<![\w./-])({_SLUG})(?![\w./-])",
    re.ASCII | re.IGNORECASE,
)
_REPO_BEFORE = re.compile(
    r"(?:仓库|项目|\brepo(?:sitory)?)\s*[:：]?\s*$", re.IGNORECASE | re.ASCII
)
_REPO_AFTER = re.compile(
    r"\s*(?:的\s*)?(?:仓库|项目|#\s*\d|pr\b|pr\d|issue\b|issue\d|pull request\b)",
    re.IGNORECASE | re.ASCII,
)
_PR_REFERENCE = re.compile(
    rf"(?:github\.com/{_SLUG}/pull/|(?<!\w)pr\s*|#\s*)(\d+)(?!\w|\.\d)",
    re.ASCII | re.IGNORECASE,
)
# “PR 12、13”中第二个编号省略了前缀，仍需识别为多个 PR。
_NEXT_NUMBER = re.compile(
    r"\s*(?:、|,|，|和|与|及|and)\s*(\d+)(?!\w|\.\d)", re.ASCII | re.IGNORECASE
)


def validate_repository(repository: str) -> str:
    if isinstance(repository, str):
        owner, _, repo = repository.partition("/")
        if (
            len(owner) <= 39
            and _OWNER.fullmatch(owner)
            and _REPO.fullmatch(repo)
            and repo not in {".", ".."}
        ):
            return repository
    raise ValueError("请以 owner/repo 格式指定一个 GitHub 公开仓库。")


def extract_pr(question: str, repository: str) -> int:
    validate_repository(repository)
    if not isinstance(question, str) or not question.strip():
        raise ValueError("请提供包含 PR 编号的问题。")
    _check_repository(question, repository)
    numbers = set()
    for match in _PR_REFERENCE.finditer(question):
        while match:
            digits = match[1]
            if len(digits) > 10 or not 1 <= int(digits) <= MAX_PR_NUMBER:
                raise ValueError(f"PR 编号必须是 1 到 {MAX_PR_NUMBER} 之间的整数。")
            numbers.add(int(digits))
            match = _NEXT_NUMBER.match(question, match.end())
    if not numbers:
        raise ValueError("请提供 PR 编号，例如 PR #42。")
    if len(numbers) != 1:
        raise ValueError("请只选择一个 PR 编号。")
    return numbers.pop()


def _check_repository(question, repository):
    for match in _REPO_MENTION.finditer(question):
        link, slug = match.groups()
        if not (
            link
            or _REPO_BEFORE.search(question[: match.start()])
            or _REPO_AFTER.match(question, match.end())
        ):
            continue
        if (slug or link).lower() != repository.lower():
            raise ValueError("只能查询当前绑定的仓库，暂不支持跨仓库查询。")


def valid_call_id(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def validate_call(name: str, arguments: str, pr_number: int, repository: str) -> dict:
    if not isinstance(name, str) or name not in TOOL_RESULTS:
        raise ValueError("模型请求了未注册的工具。")

    args, fields = _arguments(name, arguments)
    for field in ("page", "scope"):
        if field not in args:
            continue
        value = args[field]
        if field == "page" and (
            type(value) is not int or not 1 <= value <= fields[field]["maximum"]
        ):
            raise ValueError("页码超出允许范围。")
        if field == "scope" and value not in fields[field]["enum"]:
            raise ValueError("请指定有效的 PR 讨论范围。")
    number = args.get("pr_number")
    # Python 的 bool 是 int 的子类，必须严格检查类型，防止 true 被当作编号 1。
    if type(number) is not int or not 1 <= number <= MAX_PR_NUMBER:
        raise ValueError("工具参数 pr_number 必须是有效的正整数。")
    if number != pr_number:
        raise ValueError("模型提取的 PR 编号与问题不符，已阻止调用。")
    return {"repository": validate_repository(repository), **args}


def _arguments(name, arguments):
    # 普通 JSON 解码会覆盖重名键。保留键值对，确保重复的 pr_number 也会被拒绝。
    if not isinstance(arguments, str) or not arguments.strip():
        raise ValueError("工具参数必须是 JSON 字符串。")
    try:
        pairs = json.loads(arguments, object_pairs_hook=tuple)
    except (ValueError, RecursionError):
        raise ValueError("工具参数必须是合法的 JSON 对象。") from None
    if not isinstance(pairs, tuple) or len(dict(pairs)) != len(pairs):
        raise ValueError("工具参数必须是没有重复字段的对象。")
    args = dict(pairs)
    fields = _SPECS[name].schema(model=True)["properties"]
    if args.keys() - fields.keys():
        raise ValueError("工具参数包含未声明的字段。")
    return args, fields


def _strings(value: dict, *fields: str) -> bool:
    return all(isinstance(value.get(field), str) and value[field] for field in fields)


def _timestamp(value) -> bool:
    if not isinstance(value, str) or value[10:11] != "T":
        return False
    try:
        return datetime.fromisoformat(value).tzinfo is not None
    except ValueError:
        return False


def _valid_file(item: dict) -> bool:
    if not isinstance(item, dict):
        return False
    old = item.get("previous_filename")
    return (
        _strings(item, "filename", "status")
        and item["status"] in _FILE_STATUSES
        and (
            (isinstance(old, str) and bool(old))
            or (item["status"] != "renamed" and old is None)
        )
    )


def _valid_overview(info: dict, repository: str) -> bool:
    if not isinstance(info, dict):
        return False
    # 来源可以是其他仓库的分支，也可能已删除。目标仓库必须与本次绑定一致。
    if info.get("head_repo") is not None:
        try:
            validate_repository(info["head_repo"])
        except ValueError:
            return False
    return (
        _strings(info, "title", "author", "head_ref", "base_ref", "base_repo")
        and isinstance(info.get("body"), str)
        and _timestamp(info.get("created_at"))
        and _timestamp(info.get("updated_at"))
        and info["base_repo"].lower() == repository.lower()
        and info.get("state") in ("open", "closed", "merged")
        and isinstance(info.get("draft"), bool)
        and {"merged_at", "merged_by", "head_repo"} <= info.keys()
        and (info["merged_by"] is None or _strings(info, "merged_by"))
        and (
            _timestamp(info["merged_at"])
            if info["state"] == "merged"
            else info["merged_at"] is None
        )
        and all(
            type(info.get(key)) is int and 0 <= info[key] < 2**53
            for key in (
                "commits",
                "changed_files",
                "additions",
                "deletions",
                "comments",
            )
        )
    )


def _valid_comment(item: dict, url: str, scope="discussion") -> bool:
    anchors = {
        "discussion": "issuecomment-",
        "inline": "discussion_r",
        "reviews": "pullrequestreview-",
    }
    if (
        not isinstance(scope, str)
        or scope not in anchors
        or not isinstance(item, dict)
        or item.get("scope", "discussion") != scope
    ):
        return False
    if scope == "reviews" and not _strings(item, "state"):
        return False
    if scope == "inline" and (
        not _strings(item, "path")
        or any(
            v is not None and (type(v) is not int or v <= 0)
            for v in (item.get("line"), item.get("original_line"))
        )
    ):
        return False
    # 桌面端用 JavaScript 数字构造评论锚点，超出安全整数范围可能打开错误的评论。
    return (
        type(item.get("body_truncated", False)) is bool
        and _strings(item, "author")
        and isinstance(item.get("body"), str)
        and _timestamp(item.get("created_at"))
        and _timestamp(item.get("updated_at"))
        and type(item.get("id")) is int
        and 0 < item["id"] < 2**53
        and item.get("source_url") == f"{url}#{anchors[scope]}{item['id']}"
    )


def _sha(value):
    return isinstance(value, str) and bool(re.fullmatch("[a-fA-F0-9]{40}", value))


def _work_item(item, base, kind):
    return (
        isinstance(item, dict)
        and type(item.get("number")) is int
        and item["number"] > 0
        and _strings(item, "title")
        and item.get("source_url")
        == f"{base}/{'pull' if kind=='pr' else 'issues'}/{item['number']}"
    )


def _commit(row, base):
    return (
        isinstance(row, dict)
        and _sha(row.get("sha"))
        and _strings(row, "author")
        and isinstance(row.get("message"), str)
        and _timestamp(row.get("date"))
        and (row.get("login") is None or row["login"] == row["author"])
        and row.get("source_url") == f"{base}/commit/{row['sha']}"
    )


def _repository_result(name, args, data):
    required = {
        "get_issue": {"issue_number", "issue"},
        "get_commit": {"commit"},
        "search_work_items": {"filters", "items", "total_count"},
        "list_path_commits": {
            "sample",
            "commits",
            "contributors",
            "reviewer_candidates",
            "reviewer_note",
        },
    }
    if name not in required or data.keys() != required[name] | {
        "repository",
        "meta",
        "incomplete",
        "source_url",
    }:
        return False
    base = f"https://github.com/{args['repository']}"
    source = data.get("source_url")
    if name == "search_work_items":
        items = data.get("items")
        fields = _SPECS[name].schema()["properties"]
        return (
            source == base + "/issues"
            and data.get("filters")
            == {k: args.get(k, v.get("default")) for k, v in fields.items()}
            and type(data.get("total_count")) is int
            and data["total_count"] >= 0
            and isinstance(items, list)
            and len(items) <= 20
            and all(
                isinstance(row, dict)
                and row.get("kind") in ("issue", "pr")
                and args.get("kind", "all") in ("all", row["kind"])
                and row.get("state") in ("open", "closed")
                and (
                    args.get("state", "all") in ("all", row["state"])
                    or (
                        args.get("state") == "merged"
                        and row["kind"] == "pr"
                        and row["state"] == "closed"
                        and _timestamp(row.get("merged_at"))
                    )
                )
                and _work_item(row, base, row["kind"])
                for row in items
            )
        )
    if name == "get_issue":
        issue = data.get("issue")
        return (
            type(data.get("issue_number")) is int
            and data["issue_number"] == args["issue_number"]
            and source == f"{base}/issues/{args['issue_number']}"
            and isinstance(issue, dict)
            and issue.get("state") in ("open", "closed")
            and _strings(issue, "title")
            and isinstance(issue.get("body"), str)
            and _timestamp(issue.get("updated_at"))
            and all(
                isinstance(issue.get(k), list)
                for k in (
                    "comments",
                    "linked_prs",
                    "external_sources",
                    "labels",
                    "assignees",
                )
            )
            and all(isinstance(s, str) for s in issue["labels"] + issue["assignees"])
            and len(issue["comments"]) <= 50
            and all(_valid_comment(row, source) for row in issue["comments"])
            and all(
                _work_item(row, base, "pr")
                and row.get("relation") == "cross-referenced"
                for row in issue["linked_prs"]
            )
            and all(
                isinstance(url, str)
                and re.fullmatch(
                    rf"https://github\.com/{_SLUG}/pull/[1-9][0-9]*", url, re.IGNORECASE
                )
                for url in issue["external_sources"]
            )
        )
    if name == "get_commit":
        row = data.get("commit")
        return (
            _commit(row, base)
            and row["sha"].lower().startswith(args["sha"].lower())
            and source == row["source_url"]
            and isinstance(row.get("parents"), list)
            and all(_sha(p) for p in row["parents"])
            and isinstance(row.get("files"), list)
            and len(row["files"]) <= 100
            and all(_valid_file(f) for f in row["files"])
        )
    if name != "list_path_commits":
        return False
    sample = data.get("sample")
    rows = data.get("commits")
    if (
        not isinstance(sample, dict)
        or not _sha(sample.get("revision_sha"))
        or not isinstance(rows, list)
    ):
        return False
    revision = sample["revision_sha"]
    if re.fullmatch(
        "[a-fA-F0-9]{7,40}", args["revision"]
    ) and not revision.lower().startswith(args["revision"].lower()):
        return False
    if (
        source != f"{base}/commits/{revision}/{quote(args['path'])}"
        or len(rows) > args.get("per_page", 20)
        or sample.get("returned") != len(rows)
        or any(
            sample.get(k) != args.get(k, default)
            for k, default in (
                ("revision", None),
                ("path", None),
                ("since", ""),
                ("until", ""),
                ("per_page", 20),
            )
        )
    ):
        return False
    by_login = {}
    seen = set()
    for row in rows:
        if not _commit(row, base) or row.get("path") != args["path"]:
            return False
        if row["sha"].lower() in seen:
            return False
        seen.add(row["sha"].lower())
        if row.get("login"):
            by_login.setdefault(row["login"], []).append(row["sha"])
    expected = [
        {"login": login, "commits": ids, "commit_count": len(ids), "path": args["path"]}
        for login, ids in sorted(
            by_login.items(), key=lambda pair: (-len(pair[1]), pair[0])
        )
    ]
    candidates = [
        row
        for row in expected
        if not row["login"].endswith("[bot]") and row["login"] != "ghost"
    ][:3]
    return (
        data.get("contributors") == expected
        and data.get("reviewer_candidates") == candidates
    )


def valid_result(name: str, arguments: dict, data: dict) -> bool:
    """根据实际调用重建预期字段和 GitHub 链接，防止混入其他工具或 PR 的结果。"""
    if (
        not isinstance(data, dict)
        or data.get("repository") != arguments["repository"]
        or type(data.get("incomplete")) is not bool
    ):
        return False
    if "meta" in data:
        meta = data["meta"]
        page = arguments.get("page", 1)
        if (
            not isinstance(meta, dict)
            or not _timestamp(meta.get("fetched_at"))
            or not _strings(meta, "version")
            or type(meta.get("page")) is not int
            or meta["page"] != page
            or "next_page" not in meta
            or meta["next_page"] is not None
            and (
                type(meta["next_page"]) is not int
                or meta["next_page"] != page + 1
                or not data["incomplete"]
            )
        ):
            return False
    elif name not in TOOL_RESULTS or "page" in arguments or "scope" in arguments:
        return False
    if name in DOCS_NAMES:
        return knowledge.valid_result(name, arguments, data)
    if name in DEPS_NAMES:
        return deps.valid_result(name, arguments, data)
    if name in RELEASE_NAMES:
        return release.valid_result(name, arguments, data)
    if name in CI_NAMES:
        return ci.valid_result(name, arguments, data)
    if name not in TOOL_RESULTS:
        return _repository_result(name, arguments, data)
    repo, number = arguments["repository"], arguments["pr_number"]
    url = f"https://github.com/{repo}/pull/{number}"
    key = TOOL_RESULTS[name]
    if (
        data.keys() - {"meta"}
        != {"repository", "pr_number", "source_url", "incomplete", key}
        or type(data["pr_number"]) is not int
        or data["pr_number"] != number
        or data["source_url"] != url
    ):
        return False
    result = data[key]
    if key == "overview":
        return _valid_overview(result, repo) and all(
            _sha(result.get(k))
            for k in ("head_sha", "base_sha")
            if "meta" in data or k in result
        )
    if not isinstance(result, list):
        return False
    if key == "files":
        if len(result) > 100 or not all(_valid_file(item) for item in result):
            return False
        if len({file["filename"] for file in result}) != len(result):
            return False
        if "meta" not in data:
            return True
        directories = Counter(
            file["filename"].rpartition("/")[0] or "." for file in result
        )
        return (
            data["meta"].get("directories") == dict(directories)
            and all(
                type(file.get(k)) is int and file[k] >= 0
                for file in result
                for k in ("additions", "deletions")
            )
            and all(
                isinstance(file.get("patch", ""), str)
                and len(file.get("patch", "")) <= 800
                and type(file.get("patch_truncated")) is bool
                for file in result
            )
            and sum(len(file.get("patch", "")) for file in result) <= 12000
        )
    scope = arguments.get("scope", "discussion")
    if "meta" in data and data["meta"].get("scope") != scope:
        return False
    return (
        len(result) <= 50
        and all(_valid_comment(item, url, scope) for item in result)
        and len({item["id"] for item in result}) == len(result)
        and all(len(item["body"]) <= 1500 for item in result)
        and sum(len(item["body"]) for item in result) <= 14000
    )


def target_label(target, repository):
    if not isinstance(target, dict) or target.get("repository") != repository:
        raise ValueError("查询对象与仓库不符。")
    kind, value = target.get("kind"), target.get("value")
    fields = {"repository", "kind", "value"}
    if kind in ("commit", "file", "branch", "tag") or kind == "run" and "sha" in target:
        fields.add("sha")
    if kind == "range":
        fields.update(("base", "baseKind", "valueKind", "base_sha", "sha"))
    if kind == "file":
        fields.update(("base", "baseKind"))
    if target.keys() != fields:
        raise ValueError("查询对象包含未知字段或缺少标识。")
    if isinstance(value, str) and isinstance(kind, str):
        if kind == "repository" and value == "":
            return "仓库"
        if (
            kind == "issue"
            and re.fullmatch("[1-9][0-9]{0,9}", value)
            and int(value) <= MAX_PR_NUMBER
        ):
            return "Issue #" + value
        if (
            kind == "run"
            and re.fullmatch("[1-9][0-9]{0,15}", value)
            and int(value) < 2**53
            and ("sha" not in target or _sha(target["sha"]))
        ):
            return "CI 运行 " + value
        if value and _sha(target.get("sha")):
            if (
                kind == "range"
                and _sha(target["base_sha"])
                and _strings(target, "base")
                and all(
                    target[k] in ("tag", "branch", "commit")
                    for k in ("baseKind", "valueKind")
                )
            ):
                return f"版本区间 {target['base']} → {value}"
            if (
                kind == "commit"
                and re.fullmatch("[a-fA-F0-9]{7,40}", value)
                and target["sha"].lower().startswith(value.lower())
            ):
                return "提交 " + value
            if kind in ("tag", "branch"):
                return ("标签 " if kind == "tag" else "分支 ") + value
            if (
                kind == "file"
                and _strings(target, "base")
                and target.get("baseKind") in ("tag", "branch", "commit")
            ):
                return f"文件 {value} @ {target['base']}"
    raise ValueError("请检查查询对象、编号或版本。")


def repository_call(name, raw, target, prompt, previous):
    """限定为已选对象、问题中明确给出的标识及上一步返回的同仓库对象。"""
    if not isinstance(name, str) or name not in _SPECS:
        raise ValueError("未知仓库工具。")
    args, fields = _arguments(name, raw)
    repo, kind, value = target["repository"], target["kind"], target["value"]
    for key, field in fields.items():
        if key not in args:
            if "default" not in field:
                raise ValueError(f"缺少查询参数 {key}。请补充编号、版本或路径。")
            continue
        v = args[key]
        if field["type"] == "boolean":
            valid = type(v) is bool
        elif field["type"] == "integer":
            valid = type(v) is int and field["minimum"] <= v <= field["maximum"]
        else:
            valid = (
                isinstance(v, str)
                and field.get("minLength", 0) <= len(v) <= field.get("maxLength", 1024)
                and ("enum" not in field or v in field["enum"])
                and ("pattern" not in field or re.fullmatch(field["pattern"], v))
            )
        if not valid:
            raise ValueError(f"查询参数 {key} 无效。")
    mismatch = "工具参数与当前对象或问题不符。请核对编号、版本和路径。"
    if name in DOCS_NAMES:
        return knowledge.bind(name, args, target, prompt, previous)
    if name in NOTIFY_NAMES:
        return notifications.bind(name, args, target, prompt)
    if name in DEPS_NAMES:
        return deps.bind(name, args, target, prompt, previous)
    if name in RELEASE_NAMES:
        return release.bind(name, args, target, prompt, previous)
    if kind == "issue" and not previous and name != "get_issue":
        raise ValueError("请先读取所选 Issue。")
    if kind == "file" and not previous and name != "list_path_commits":
        raise ValueError("请先读取所选文件的提交历史。")
    if name in CI_NAMES:
        return ci.bind(
            name, args, target, prompt, previous, int(value) if kind == "pr" else None
        )
    if name == "search_work_items":
        if kind != "repository":
            raise ValueError("请仅绑定仓库后搜索 Issue 和 PR。")
    elif name == "get_issue" or name in TOOL_RESULTS:
        item = "issue" if name == "get_issue" else "pr"
        number = args[item + "_number"]
        if kind == "range" and name == "list_pr_files":
            allowed = any(
                row["number"] == number and row.get("merged_at")
                for data in previous
                if data.get("base_sha") == target["base_sha"]
                and data.get("target_sha") == target["sha"]
                and "markdown" not in data
                for row in data.get("pulls", [])
            )
        elif kind == item:
            allowed = int(value) == number
        else:
            # 明确的类型不能互换。孤立的 #数字 才允许模型按语义选择。
            references = re.finditer(
                r"(?:(issue|pr|pull request)\s*#?\s*|/(issues|pull)/|#\s*)([1-9][0-9]*)(?!\d)",
                prompt,
                re.IGNORECASE | re.ASCII,
            )
            allowed = kind == "repository" and any(
                m[3] == str(number)
                and (
                    (m[1] or m[2] or item).lower().startswith("issue")
                    == (item == "issue")
                )
                for m in references
            )
            for data in previous:
                allowed |= any(
                    row["number"] == number and row["kind"] == item
                    for row in data.get("items", [])
                )
                if item == "pr":
                    allowed |= any(
                        row["number"] == number
                        for row in data.get("issue", {}).get("linked_prs", [])
                    )
        if not allowed:
            raise ValueError(mismatch)
    elif name == "get_commit":
        sha = args["sha"].lower()
        if kind in ("commit", "branch", "tag", "run") and target.get(
            "sha", ""
        ).lower().startswith(sha):
            args["sha"] = target["sha"]
        elif known := ci.commit_sha(previous, sha):
            args["sha"] = known
        elif not (
            kind == "repository"
            and re.search(rf"(?<![a-f0-9]){sha}(?![a-f0-9])", prompt, re.IGNORECASE)
            or any(
                row["sha"].lower().startswith(sha)
                for data in previous
                for row in data.get("commits", [])
            )
        ):
            raise ValueError(mismatch)
    else:
        path = args["path"]
        if kind == "file":
            if path != value:
                raise ValueError(mismatch)
        elif path not in prompt and not any(
            f["filename"] == path
            for data in previous
            for f in data.get("commit", {}).get("files", [])
        ):
            raise ValueError(mismatch)
        rev = args["revision"]
        if kind == "repository":
            # “查提交 X，再查 main 分支上的文件历史”中的 X 并非路径版本。
            branches = set(
                re.findall(
                    r"(?<![A-Za-z0-9_./-])[\x60“]?([A-Za-z0-9_./-]+)[\x60”]?\s*分支",
                    prompt,
                )
            )
            if len(branches) == 1 and rev not in branches:
                raise ValueError(
                    "模型选取的路径版本与指定分支不符。请重查或添加文件附件。"
                )
            if rev not in prompt:
                raise ValueError(
                    "路径版本与问题不符。请指定分支、标签或提交 SHA，或添加文件附件。"
                )
        elif kind in ("file", "branch", "tag", "commit") and rev in (
            target["sha"],
            target.get("base") if kind == "file" else value,
        ):
            args["revision"] = target["sha"]
        else:
            raise ValueError(mismatch)
    return {"repository": repo, **args}


def check_prompt(target, repository, question):
    prefix = target_label(target, repository) + " · "
    if not question.startswith(prefix) or not question[len(prefix) :].strip():
        raise ValueError("查询对象与问题不符。")
    prompt = question[len(prefix) :]
    _check_repository(prompt, repository)
    return prompt


def _repository_history(repository, question, events, status):
    first = events[0][1]
    if "target" in first:
        target = first["target"]
        prompt = check_prompt(target, repository, question)
    else:
        number = extract_pr(question, repository)
        if first.get("pr_number") != number:
            raise ValueError("PR 编号不符。")
        target = {"kind": "pr", "repository": repository, "value": str(number)}
        prompt = question
    if events[0][1].get("repository") != repository:
        raise ValueError("仓库不符。")
    results = []
    pending = None
    for kind, payload in events[1:]:
        if isinstance(payload, dict) and kind == "tool_request" and pending is None:
            params = payload.get("arguments")
            if not isinstance(params, dict):
                raise ValueError("请求格式损坏。")
            pending = payload.get("name")
            raw = json.dumps({k: v for k, v in params.items() if k != "repository"})
            args = repository_call(pending, raw, target, prompt, results)
            if params != args:
                raise ValueError("请求对象不符。")
        elif kind == "tool_result" and pending and valid_result(pending, args, payload):
            ci.check_chain(target, results, payload)
            deps.check_chain(results, payload)
            results.append(payload)
            pending = None
        else:
            raise ValueError("仓库证据与请求不符。")
    if (pending or not results and not first.get("notify")) and status == "succeeded":
        raise ValueError("查询缺少结果。")
    return results


def history_results(
    repository: str, question: str, events, *, status: str
) -> list[dict]:
    """只接受能与原问题、校验步骤和对应工具请求逐项配对的历史结果。"""
    # 同轮独立 PR 请求可乱序完成。按唯一的结果类型还原请求对，随后仍执行
    # 原有的仓库、编号、参数、来源与结果校验。未决读取不能视为成功。
    verified = []
    parallel = {}
    for kind, payload in events:
        if (
            kind == "tool_request"
            and isinstance(payload, dict)
            and payload.get("parallel") is True
        ):
            name = payload.get("name")
            if (
                not isinstance(name, str)
                or name not in TOOL_RESULTS
                or name in parallel
            ):
                raise ValueError("并行读取声明无效。")
            parallel[name] = payload
        elif kind == "tool_result" and parallel:
            matches = [
                n
                for n in parallel
                if isinstance(payload, dict) and TOOL_RESULTS[n] in payload
            ]
            if len(matches) != 1:
                raise ValueError("并行读取结果无法匹配。")
            verified.append(("tool_request", parallel.pop(matches[0])))
            verified.append((kind, payload))
        elif kind == "read_retry" and parallel:
            if (
                not isinstance(payload, dict)
                or not isinstance(payload.get("name"), str)
                or not parallel.pop(payload["name"], None)
            ):
                raise ValueError("重试缺少对应请求。")
        elif kind == "read_retry" and verified and verified[-1][0] == "tool_request":
            verified.pop()
        elif kind in ("validated", "tool_request", "tool_result"):
            if parallel:
                raise ValueError("上一批读取尚未完成。")
            verified.append((kind, payload))
    if parallel and status in ("paused", "succeeded"):
        raise ValueError("并行读取缺少结果。")
    events = verified
    if (
        events
        and events[0][0] == "validated"
        and isinstance(events[0][1], dict)
        and (
            "target" in events[0][1]
            or events[0][1].get("ci") is True
            or events[0][1].get("deps") is True
        )
    ):
        try:
            return _repository_history(repository, question, events, status)
        except (TypeError, KeyError, AttributeError, OverflowError) as error:
            raise ValueError("仓库历史证据格式损坏。") from error
    if not any(kind == "tool_result" for kind, _ in events):
        return []

    number = extract_pr(question, repository)
    error = "PR 历史证据与原任务不符或格式损坏。"

    # 旧库中可能只有非成功任务的来源链接。允许回看已核对的链接，不作为模型证据。
    if status != "succeeded" and events == [
        (
            "tool_result",
            {"source_url": f"https://github.com/{repository}/pull/{number}"},
        )
    ]:
        return []

    def matches(data):
        # 早期的 validated 事件只记录编号。仓库名的大小写可能与复用的 session 不同。
        return (
            isinstance(data, dict)
            and type(data.get("pr_number")) is int
            and data["pr_number"] == number
            and validate_repository(data.get("repository", repository)).lower()
            == repository.lower()
        )

    if events[0][0] != "validated" or not matches(events[0][1]):
        raise ValueError(error)
    pending = None
    results = []
    for kind, payload in events[1:]:
        if not isinstance(payload, dict) or kind == "validated":
            raise ValueError(error)
        if kind == "tool_request":
            name = payload.get("name")
            if (
                pending is not None
                or not isinstance(name, str)
                or name not in TOOL_RESULTS
                or not matches(payload.get("arguments"))
            ):
                raise ValueError(error)
            params = payload["arguments"]
            try:
                args = validate_call(
                    name,
                    json.dumps({k: v for k, v in params.items() if k != "repository"}),
                    number,
                    repository,
                )
            except ValueError as cause:
                raise ValueError(error) from cause
            pending = name
        else:
            if pending is None or not matches(payload):
                raise ValueError(error)
            args["repository"] = payload.get("repository")
            if not valid_result(pending, args, payload):
                raise ValueError(error)
            results.append(payload)
            pending = None
    # 中断或失败任务的最后一次工具请求可能尚无结果。
    if pending and status == "succeeded":
        raise ValueError(error)
    return results

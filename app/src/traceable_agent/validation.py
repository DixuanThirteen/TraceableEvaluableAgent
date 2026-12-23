"""从问题独立提取 PR 编号，核对模型参数及 MCP 返回的证据来源。"""

import json
import re
from datetime import datetime

MAX_PR_NUMBER = 2_147_483_647
TOOL_RESULTS = {
    "get_pr_overview": "overview",
    "list_pr_files": "files",
    "list_pr_comments": "comments",
}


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
    r"\s*(?:的\s*)?(?:仓库|项目|#\s*\d|pr\b|pr\d|pull request\b)",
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


def valid_call_id(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def validate_call(name: str, arguments: str, pr_number: int, repository: str) -> dict:
    if not isinstance(name, str) or name not in TOOL_RESULTS:
        raise ValueError("模型请求了未注册的工具。")

    # 普通 JSON 解码会覆盖重名键。保留键值对，确保重复的 pr_number 也会被拒绝。
    if not isinstance(arguments, str) or not arguments.strip():
        raise ValueError("工具参数必须是 JSON 字符串。")
    try:
        pairs = json.loads(arguments, object_pairs_hook=tuple)
    except (ValueError, RecursionError):
        raise ValueError("工具参数必须是合法的 JSON 对象。") from None
    if not isinstance(pairs, tuple) or len(pairs) != 1 or pairs[0][0] != "pr_number":
        raise ValueError("工具参数只能包含 pr_number。")
    number = pairs[0][1]
    # Python 的 bool 是 int 的子类，必须严格检查类型，防止 true 被当作编号 1。
    if type(number) is not int or not 1 <= number <= MAX_PR_NUMBER:
        raise ValueError("工具参数 pr_number 必须是有效的正整数。")
    if number != pr_number:
        raise ValueError("模型提取的 PR 编号与问题不符，已阻止调用。")
    return {"repository": validate_repository(repository), "pr_number": number}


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


def _valid_comment(item: dict, url: str) -> bool:
    # 桌面端用 JavaScript 数字构造评论锚点，超出安全整数范围可能打开错误的评论。
    return (
        isinstance(item, dict)
        and _strings(item, "author")
        and isinstance(item.get("body"), str)
        and _timestamp(item.get("created_at"))
        and _timestamp(item.get("updated_at"))
        and type(item.get("id")) is int
        and 0 < item["id"] < 2**53
        and item.get("source_url") == f"{url}#issuecomment-{item['id']}"
    )


def valid_result(name: str, arguments: dict, data: dict) -> bool:
    """根据实际调用重建预期字段和 GitHub 链接，防止混入其他工具或 PR 的结果。"""
    repo, number = arguments["repository"], arguments["pr_number"]
    url = f"https://github.com/{repo}/pull/{number}"
    key = TOOL_RESULTS[name]
    if (
        not isinstance(data, dict)
        or data.keys() != {"repository", "pr_number", "source_url", "incomplete", key}
        or data["repository"] != repo
        or type(data["pr_number"]) is not int
        or data["pr_number"] != number
        or data["source_url"] != url
        or not isinstance(data["incomplete"], bool)
    ):
        return False
    result = data[key]
    if key == "overview":
        return _valid_overview(result, repo)
    if not isinstance(result, list):
        return False
    if key == "files":
        return len(result) <= 100 and all(_valid_file(item) for item in result)
    return (
        len(result) <= 50
        and all(_valid_comment(item, url) for item in result)
        and len({item["id"] for item in result}) == len(result)
    )


def history_results(
    repository: str, question: str, events, *, status: str
) -> list[dict]:
    """只接受能与原问题、校验步骤和对应工具请求逐项配对的历史结果。"""
    events = [
        (kind, payload)
        for kind, payload in events
        if kind in ("validated", "tool_request", "tool_result")
    ]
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
            pending = name
        else:
            if pending is None or not matches(payload):
                raise ValueError(error)
            args = {"repository": payload.get("repository"), "pr_number": number}
            if not valid_result(pending, args, payload):
                raise ValueError(error)
            results.append(payload)
            pending = None
    # 中断或失败任务的最后一次工具请求可能尚无结果。
    if pending and status == "succeeded":
        raise ValueError(error)
    return results

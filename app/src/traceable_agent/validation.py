"""Validate the session binding and independently check the model's tool request."""

import json
import re

MAX_PR_NUMBER = 2_147_483_647
TOOL_NAME = "list_pr_files"

_OWNER = re.compile(r"[a-zA-Z0-9]+(?:-[a-zA-Z0-9]+)*")
_REPO = re.compile(r"[a-zA-Z0-9._-]{1,100}")
_SLUG = r"[a-z0-9-]+/[a-z0-9._-]+"
_REPO_MENTION = re.compile(
    rf"(?<![\w./-])({_SLUG})(?![\w./-])|github\.com/({_SLUG})/",
    re.ASCII | re.IGNORECASE,
)
_PR_REFERENCE = re.compile(
    rf"(?:github\.com/{_SLUG}/pull/|(?<!\w)pr\s*|#\s*)(\d+)(?!\w|\.\d)",
    re.ASCII | re.IGNORECASE,
)
# A list such as "PR 12、13" also refers to more than one PR.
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
    for slug, link in _REPO_MENTION.findall(question):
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


def validate_call(name: str, arguments: str, pr_number: int, repository: str) -> dict:
    if name != TOOL_NAME:
        raise ValueError("模型请求了未注册的工具。")

    # Preserve object pairs to reject duplicate keys, even identical ones.
    if not isinstance(arguments, str) or not arguments.strip():
        raise ValueError("工具参数必须是 JSON 字符串。")
    try:
        pairs = json.loads(arguments, object_pairs_hook=tuple)
    except (ValueError, RecursionError):
        raise ValueError("工具参数必须是合法的 JSON 对象。") from None
    if not isinstance(pairs, tuple) or len(pairs) != 1 or pairs[0][0] != "pr_number":
        raise ValueError("工具参数只能包含 pr_number。")
    number = pairs[0][1]
    if type(number) is not int or not 1 <= number <= MAX_PR_NUMBER:
        raise ValueError("工具参数 pr_number 必须是有效的正整数。")
    if number != pr_number:
        raise ValueError("模型提取的 PR 编号与问题不符，已阻止调用。")
    return {"repository": validate_repository(repository), "pr_number": number}

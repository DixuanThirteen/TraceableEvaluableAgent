"""随 Agent 发布的内置清单。只接受程序定义的服务、参数和能力。"""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path


class QueryError(Exception):
    """可向用户展示并写入执行记录的查询错误。"""


PR_FIELDS = {
    "repository": {"type": "string"},
    "pr_number": {
        "type": "integer",
        "format": "int32",
        "minimum": 1,
        "maximum": 2147483647,
    },
}
PR_EXAMPLE = {"repository": "octocat/Hello-World", "pr_number": 42}


@dataclass(frozen=True)
class Tool:
    name: str
    label: str
    description: str
    example: str
    result: str
    impact: str = ""
    # 返回当前权限版本。缺少权限或无法确认时返回 None。
    permission: Callable[[str], str | None] | None = None

    fields: dict | None = None
    sample: dict | None = None

    @property
    def read_only(self):
        return not self.impact

    def schema(self, *, model=False):
        fields = (self.fields or PR_FIELDS).copy()
        if model:
            del fields["repository"]
        if not self.read_only:
            fields["content"] = {"type": "string", "minLength": 1, "maxLength": 4000}
        return {
            "type": "object",
            "properties": fields,
            "required": [
                name for name, field in fields.items() if "default" not in field
            ],
            "additionalProperties": False,
        }

    def definition(self):
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.schema(model=True),
            },
        }

    def entry(self, version=None):
        params = (self.sample or PR_EXAMPLE).copy()
        if not self.read_only:
            params["content"] = self.example
        entry = {
            "name": self.name,
            "label": self.label,
            "description": self.description,
            "example": self.example,
            "parameters": params,
            "readOnly": self.read_only,
            "inputSchema": self.schema(),
            "result": self.result,
            "version": version,
        }
        if self in REPO_TOOLS:
            entry.update(
                idempotent=True,
                errorCodes=[-32602, 401, 403, 404, 409, 422, 429, "5xx"],
                retry="不自动重试。超时、网络中断或服务端故障可重查，限流时等待额度恢复。",
            )
        return entry


def page(maximum=10000, default=1):
    return {
        "type": "integer",
        "format": "int32",
        "minimum": 1,
        "maximum": maximum,
        "default": default,
    }


def choices(*values):
    return {"type": "string", "enum": list(values), "default": values[0]}


REPOSITORY = {"repository": PR_FIELDS["repository"]}
RANGE = {key: {"type": "string", "default": ""} for key in ("since", "until")}
PATH = {"type": "string", "minLength": 1, "maxLength": 1024}
PR_TOOLS = (
    Tool(
        "get_pr_overview",
        "PR 概况",
        "查询公开 GitHub PR 的标题、描述、作者、草稿与合并状态、分支及 head/base SHA、时间以及提交、改动和评论数量。",
        "来源分支和目标分支分别是什么？已经合并了吗？",
        "overview",
    ),
    Tool(
        "list_pr_files",
        "变更文件",
        "查询 PR 的变更文件、重命名前的路径、增删行数、受限差异和目录统计。每页 100 个文件。",
        "改了哪些文件？有没有重命名？",
        "files",
        fields={**PR_FIELDS, "page": page(30)},
    ),
    Tool(
        "list_pr_comments",
        "PR 讨论与评审",
        "按 scope 查询 PR 主讨论区 discussion（默认）、评审及结论 reviews 或行内讨论 inline。每页 50 条，保留作者、时间和原文链接。",
        "谁参与了讨论？主要意见有哪些？",
        "comments",
        fields={
            **PR_FIELDS,
            "scope": choices("discussion", "reviews", "inline"),
            "page": page(),
        },
    ),
)

REPO_TOOLS = PR_TOOLS + (
    Tool(
        "search_work_items",
        "搜索 Issue 和 PR",
        "按类型、状态、作者、标签、关键词、检索范围和创建时间筛选当前仓库的工作项，每页 20 条。",
        "有哪些尚未关闭且标记为 bug 的 Issue？",
        "items",
        fields={
            **REPOSITORY,
            "kind": choices("all", "issue", "pr"),
            "state": choices("all", "open", "closed", "merged"),
            "scope": choices("all", "title", "body", "comments"),
            **{
                k: {"type": "string", "default": "", "maxLength": n}
                for k, n in (("author", 39), ("label", 50), ("keyword", 120))
            },
            **RANGE,
            "page": page(50),
        },
        sample={
            "repository": PR_EXAMPLE["repository"],
            "kind": "issue",
            "state": "open",
            "label": "bug",
        },
    ),
    Tool(
        "get_issue",
        "Issue 详情",
        "读取正文、标签、经办人、讨论和时间线明确关联的 PR。跨仓库引用只返回出处。",
        "Issue #1 有哪些明确关联的 PR？",
        "issue",
        fields={**REPOSITORY, "issue_number": PR_FIELDS["pr_number"], "page": page()},
        sample={"repository": PR_EXAMPLE["repository"], "issue_number": 1},
    ),
    Tool(
        "get_commit",
        "提交详情",
        "按 7 到 40 位 SHA 查询提交说明、作者、父提交和变更路径。短 SHA 有歧义时需提供完整 SHA。",
        "提交 7fd1a60 改了哪些文件？",
        "commit",
        fields={
            **REPOSITORY,
            "sha": {"type": "string", "pattern": "^[a-fA-F0-9]{7,40}$"},
            "page": page(30),
        },
        sample={"repository": PR_EXAMPLE["repository"], "sha": "7fd1a60"},
    ),
    Tool(
        "list_path_commits",
        "路径提交历史",
        "按指定版本和路径查询历史，可用 ISO 8601 时间限定范围。仅按当前页的提交记录列出贡献者和最多三名评审候选人，实际评审请查 PR。",
        "master 上最近修改 README 的贡献者有哪些？",
        "commits",
        fields={
            **REPOSITORY,
            "path": PATH,
            "revision": PATH,
            **RANGE,
            "page": page(),
            "per_page": page(50, 20),
        },
        sample={
            "repository": PR_EXAMPLE["repository"],
            "revision": "master",
            "path": "README",
        },
    ),
)


@dataclass(frozen=True)
class Service:
    id: str
    module: str
    server: str
    executable: Path
    tools: tuple[Tool, ...]
    args: tuple[str, ...] = ()


def compatible(tool, expected: Tool) -> bool:
    if not tool.annotations or tool.annotations.readOnlyHint is not expected.read_only:
        return False
    if not tool.description or not tool.description.strip():
        return False
    # 除注释和 required 顺序外，约束必须完全一致，避免忽略额外字段或取值范围变化。
    schema = dict(tool.inputSchema)
    schema.pop("$schema", None)
    props = schema.get("properties")
    required = schema.get("required")
    if not isinstance(props, dict) or not isinstance(required, list):
        return False
    if not all(isinstance(k, str) for k in required):
        return False
    if not all(isinstance(field, dict) for field in props.values()):
        return False
    schema["properties"] = {
        k: {key: v for key, v in field.items() if key != "description"}
        for k, field in props.items()
    }
    schema["required"] = sorted(required)
    wanted = expected.schema()
    wanted["required"].sort()
    return (
        schema == wanted
        and schema.get("additionalProperties") is False
        and all(
            type(v) is type(wanted["properties"][k][key])
            for k, field in schema["properties"].items()
            for key, v in field.items()
        )
    )


def reconcile(expected, actual, conflicts):
    counts = Counter(t.name for t in actual)
    by_name = {t.name: t for t in actual}
    valid, issues = {}, []
    if counts.keys() - {t.name for t in expected}:
        issues.append("已排除未知工具")
    for spec in expected:
        if spec.name in conflicts or counts[spec.name] > 1:
            reason = "重名"
        elif spec.name not in by_name:
            reason = "缺失"
        elif not compatible(by_name[spec.name], spec):
            reason = "参数或读写声明不兼容"
        else:
            valid[spec.name] = spec
            continue
        issues.append(f"{spec.label}：{reason}")
    return valid, issues

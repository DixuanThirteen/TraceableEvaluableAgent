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

    @property
    def read_only(self):
        return not self.impact

    def schema(self, *, model=False):
        fields = PR_FIELDS.copy()
        if model:
            del fields["repository"]
        if not self.read_only:
            fields["content"] = {"type": "string", "minLength": 1, "maxLength": 4000}
        return {
            "type": "object",
            "properties": fields,
            "required": list(fields),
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

    def entry(self):
        params = PR_EXAMPLE.copy()
        if not self.read_only:
            params["content"] = self.example
        return {
            "name": self.name,
            "label": self.label,
            "description": self.description,
            "example": self.example,
            "parameters": params,
            "readOnly": self.read_only,
        }


PR_TOOLS = (
    Tool(
        "get_pr_overview",
        "PR 概况",
        "查询公开 GitHub PR 的标题、描述、作者、草稿与合并状态、分支、时间以及提交、改动和评论数量。",
        "来源分支和目标分支分别是什么？已经合并了吗？",
        "overview",
    ),
    Tool(
        "list_pr_files",
        "变更文件",
        "查询 PR 的变更文件、改动类型和重命名前的路径，最多返回前 100 个文件。",
        "改了哪些文件？有没有重命名？",
        "files",
    ),
    Tool(
        "list_pr_comments",
        "主讨论区",
        "查询 PR 主讨论区的评论、作者、时间和原文链接，最多前 50 条。不含代码行评论或评审结论。",
        "谁参与了讨论？主要意见有哪些？",
        "comments",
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
    if not all(isinstance(k, str) for k in required) or sorted(required) != sorted(
        props
    ):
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

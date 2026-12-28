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
        if model and self.name in NOTIFY_NAMES:
            for key in ("source_task", "generation", "evidence", "catchup"):
                fields.pop(key, None)
        if self.name == "create_release" and model:
            del fields["create_tag"]
        if self.name == "rerun_job" and model:
            fields = {"job_id": fields["job_id"]}
        elif not self.read_only and not self.fields:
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
        if not self.read_only and not self.fields:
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
        if self in DEPS_TOOLS:
            entry["permission"] = (
                "公开包名与版本查询 OSV"
                if self.name == "check_vulnerabilities"
                else "公开仓库 Contents 读取"
            )
        if self in RELEASE_TOOLS:
            entry.update(
                idempotent=self.read_only,
                permission=(
                    "公开仓库读取" if self.read_only else "Contents 写入，逐次审批"
                ),
                errorCodes=[-32602, 401, 403, 404, 409, 422, 429, "5xx"],
                retry=(
                    "可手动重查。"
                    if self.read_only
                    else "结果不明须核实发布记录，禁止自动重试。"
                ),
            )
        if self in NOTIFY_TOOLS:
            entry.update(
                idempotent=self.name == "cancel_reminder",
                permission="已登记通知目标，逐次审批",
                errorCodes=[-32602, 403, 409, "unknown"],
                retry="先核对通知中心。结果不明时禁止重发。",
            )
        if self in DOCS_TOOLS:
            entry["permission"] = "公开仓库 Git 树与文件读取"
        if self in REPO_TOOLS + DEPS_TOOLS + DOCS_TOOLS:
            entry.update(
                idempotent=True,
                errorCodes=[-32602, 401, 403, 404, 409, 422, 429, "5xx"],
                retry="不自动重试。超时、网络中断或服务端故障可重查，限流时等待额度恢复。",
            )
        if self in CI_TOOLS:
            entry.update(
                idempotent=self.read_only,
                errorCodes=[-32602, 401, 403, 404, 409, 410, 422, 429, "5xx"],
                permission=(
                    "Actions 读取，检查注释需要 Checks 读取"
                    if self.read_only
                    else "Actions 写入，逐次审批"
                ),
                retry=(
                    "限流或超时后可手动重查。"
                    if self.read_only
                    else "禁止自动重试，请先核对原运行。"
                ),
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


ACTION_ID = {"type": "integer", "format": "int64", "minimum": 1, "maximum": 2**53 - 1}
CI_TOOLS = (
    Tool(
        "list_runs",
        "Actions 运行",
        "按完整 head_sha、branch、workflow（文件名或数字 ID 字符串）、status（如 failure、in_progress、success）筛选，每页 20 条。",
        "列出 main 上失败的工作流。",
        "runs",
        fields={
            **REPOSITORY,
            **{
                k: {"type": "string", "default": "", "maxLength": n}
                for k, n in (
                    ("head_sha", 40),
                    ("branch", 255),
                    ("workflow", 255),
                    ("status", 20),
                )
            },
            "page": page(),
        },
        sample={
            "repository": PR_EXAMPLE["repository"],
            "branch": "main",
            "status": "failure",
        },
    ),
    Tool(
        "list_run_jobs",
        "作业与步骤",
        "按 run_id 列出作业、步骤、耗时和可用检查注释，每页 20 条。attempt 默认为 0（最新尝试），failed_only 限失败和超时。重跑前必须使用最新尝试。",
        "列出这次运行的失败作业和步骤。",
        "jobs",
        fields={
            **REPOSITORY,
            "run_id": ACTION_ID,
            "attempt": {**PR_FIELDS["pr_number"], "minimum": 0, "default": 0},
            "failed_only": {"type": "boolean", "default": False},
            "page": page(),
        },
        sample={"repository": PR_EXAMPLE["repository"], "run_id": 123},
    ),
    Tool(
        "get_job_log_excerpt",
        "作业日志片段",
        "按 job_id 和步骤编号 step 读取脱敏日志，context 为错误前后各取行数，最多 10 行。",
        "失败步骤的日志报了什么错？",
        "log",
        fields={
            **REPOSITORY,
            "job_id": ACTION_ID,
            "step": PR_FIELDS["pr_number"],
            "context": {**page(10, 3), "minimum": 0},
        },
        sample={"repository": PR_EXAMPLE["repository"], "job_id": 456, "step": 2},
    ),
    Tool(
        "rerun_job",
        "重跑失败作业",
        "仅在用户明确要求重跑时，提交已核实的最新失败作业 job_id，等待单独批准。",
        "重跑选中的失败作业。",
        "receipt",
        impact="GitHub 会重跑该作业及依赖它的下游作业，可能消耗 Actions 分钟数或触发部署。依赖关系无法从作业清单完整确定。",
        permission=lambda repo: "actions:write",
        fields={
            **REPOSITORY,
            "run_id": ACTION_ID,
            "job_id": ACTION_ID,
            "head_sha": {"type": "string", "pattern": "^[a-fA-F0-9]{40}$"},
            "attempt": PR_FIELDS["pr_number"],
        },
        sample={
            "repository": PR_EXAMPLE["repository"],
            "run_id": 123,
            "job_id": 456,
            "attempt": 1,
            "head_sha": "a" * 40,
        },
    ),
)
DEPS_SAMPLE = {
    "repository": "DixuanThirteen/TraceableEvaluableAgent",
    "manifest_path": "web/package.json",
}
DEPS_TOOLS = (
    Tool(
        "inspect_dependencies",
        "依赖与引入链",
        "按 sha 和 manifest_path 查直接依赖。指定 package_name 追溯各版本及间接路径，每页 20 条。",
        "谁引入了 vite？",
        "dependencies",
        fields={
            **REPOSITORY,
            "sha": {"type": "string", "minLength": 7, "maxLength": 40},
            "manifest_path": PATH,
            "package_name": {"type": "string", "default": "", "maxLength": 214},
            "page": page(),
        },
        sample={**DEPS_SAMPLE, "sha": "5188d8a", "package_name": "vite"},
    ),
    Tool(
        "diff_lockfile",
        "依赖变化",
        "按 manifest_path 比较 base_sha、head_sha 或单独指定 pr_number，列出依赖变化和影响模块，每页 20 条。",
        "哪些依赖升级或降级了？",
        "changes",
        fields={
            **REPOSITORY,
            "manifest_path": PATH,
            **{
                k: {"type": "string", "default": "", "maxLength": 40}
                for k in ("base_sha", "head_sha")
            },
            "pr_number": {**PR_FIELDS["pr_number"], "default": 0, "minimum": 0},
            "page": page(),
        },
        sample={**DEPS_SAMPLE, "base_sha": "ee6dfa2", "head_sha": "5188d8a"},
    ),
    Tool(
        "check_vulnerabilities",
        "依赖漏洞公告",
        "按 ecosystem（npm、PyPI、crates.io）、package_name 和锁定 version 核对 OSV 公告、范围和修复版本。版本不明留空。",
        "核对指定版本的已知公告。",
        "advisories",
        fields={
            **REPOSITORY,
            "ecosystem": {"type": "string", "minLength": 1, "maxLength": 16},
            "package_name": {"type": "string", "minLength": 1, "maxLength": 214},
            "version": {"type": "string", "maxLength": 128, "default": ""},
        },
        sample={
            "repository": DEPS_SAMPLE["repository"],
            "ecosystem": "npm",
            "package_name": "vite",
            "version": "8.3.6",
        },
    ),
)
RELEASE_SHA = {"type": "string", "pattern": "^[a-f0-9]{40}$"}
RELEASE_RANGE = {
    **REPOSITORY,
    "base_sha": RELEASE_SHA,
    "target_sha": RELEASE_SHA,
    "page": page(),
}
RELEASE_SAMPLE = {
    "repository": DEPS_SAMPLE["repository"],
    "base_sha": "a" * 40,
    "target_sha": "b" * 40,
}
RELEASE_TOOLS = (
    Tool(
        "list_releases",
        "发布版本",
        "按 tag 查询版本或列出发布，核实首次发布与提交。每页 10 个。",
        "v0.2.2 什么时候发布的？",
        "releases",
        fields={
            **REPOSITORY,
            "tag": {"type": "string", "maxLength": 128, "default": ""},
            "page": page(),
        },
        sample={"repository": DEPS_SAMPLE["repository"], "tag": "v0.2.2"},
    ),
    Tool(
        "list_release_changes",
        "发布变更",
        "按完整 base_sha 和 target_sha 汇总提交、合并 PR、明确引用的 Issue 和排除项。每页 20 个提交。",
        "两个版本之间合并了哪些 PR？",
        "commits",
        fields=RELEASE_RANGE,
        sample=RELEASE_SAMPLE,
    ),
    Tool(
        "draft_changelog",
        "发布说明草稿",
        "按完整 base_sha 和 target_sha 核实本页变更并生成分组 Markdown，保留来源。",
        "为所选区间生成发布说明。",
        "markdown",
        fields=RELEASE_RANGE,
        sample=RELEASE_SAMPLE,
    ),
    Tool(
        "create_release",
        "创建发布",
        "按用户指定的标签、目标 SHA、标题、正文及可见性创建 GitHub Release。先按 tag 查询，再单独申请审批。",
        "确认后创建远端草稿。",
        "receipt",
        impact="将写入 GitHub，公开发布可能通知订阅者或触发工作流。",
        permission=lambda repo: "contents:write",
        fields={
            **REPOSITORY,
            "tag": {"type": "string", "minLength": 1, "maxLength": 128},
            "target_sha": RELEASE_SHA,
            "title": {"type": "string", "minLength": 1, "maxLength": 200},
            "body": {"type": "string", "minLength": 1, "maxLength": 32000},
            "visibility": {
                "type": "string",
                "pattern": "^(draft|prerelease|published)$",
            },
            "create_tag": {"type": "boolean"},
        },
        sample={
            "repository": DEPS_SAMPLE["repository"],
            "target_sha": "b" * 40,
            "tag": "v1.0",
            "title": "v1.0",
            "body": "版本说明",
            "visibility": "draft",
            "create_tag": True,
        },
    ),
)


def string_field(limit):
    return {"type": "string", "minLength": 1, "maxLength": limit}


DOC_BASE = {**REPOSITORY, "revision": string_field(40)}
SEARCH_FIELDS = {
    **DOC_BASE,
    "query": string_field(128),
    "prefix": {"type": "string", "maxLength": 512, "default": ""},
    "page": page(),
}
LINE = {"type": "integer", "format": "int32", "minimum": 1, "maximum": 131072}
DOC_SAMPLE = {"repository": "octocat/Hello-World", "revision": "HEAD"}
DOCS_TOOLS = (
    Tool(
        "search_docs",
        "文档检索",
        "按关键词查 README、贡献指南和文档段落。revision 首次用附件 SHA 或 HEAD，此后用已返回的 SHA。prefix 可限定路径前缀，每页 10 个文件。",
        "如何启动？",
        "matches",
        fields=SEARCH_FIELDS,
        sample={**DOC_SAMPLE, "query": "Hello"},
    ),
    Tool(
        "search_code",
        "代码检索",
        "在相同 revision 查询脚本名、符号、路径或关键词，可按 prefix 限定源码或配置。",
        "测试脚本在哪？",
        "matches",
        fields=SEARCH_FIELDS,
        sample={**DOC_SAMPLE, "query": "test"},
    ),
    Tool(
        "read_repo_file",
        "读取文件行段",
        "读取已核实的路径，revision 用同一 SHA。行号从 1 开始，含首尾，最多 100 行，不得超过文件总行数。",
        "读取 README 第 1 行。",
        "lines",
        fields={
            **DOC_BASE,
            "path": string_field(512),
            "start_line": LINE,
            "end_line": LINE,
        },
        sample={**DOC_SAMPLE, "path": "README", "start_line": 1, "end_line": 1},
    ),
)
DOCS_NAMES = {t.name for t in DOCS_TOOLS}
NOTIFY_BASE = {
    **REPOSITORY,
    "target_id": string_field(40),
    "source_task": string_field(32),
    "generation": string_field(32),
}
MESSAGE = {
    **NOTIFY_BASE,
    "content": string_field(3000),
    "evidence": {"type": "string", "maxLength": 4096},
}
DEST = {
    "repository": "demo/project",
    "target_id": "desktop",
    "source_task": "a" * 32,
    "generation": "b" * 32,
}
NOTE = {**DEST, "content": "核对构建", "evidence": ""}


def notification_permission(repo):
    return "notify:write"


NOTIFY_TOOLS = (
    Tool(
        "send_message",
        "发送消息",
        "向用户明确指定的已登记 target_id 发送经审批的正文。证据由应用附加。",
        "发送消息到 desktop",
        "receipt",
        "批准后立即发至指定目标。",
        notification_permission,
        MESSAGE,
        NOTE,
    ),
    Tool(
        "create_reminder",
        "创建提醒",
        "设置到期自动发送的提醒，trigger_at 必须是带偏移量的 ISO 8601 时间，timezone 为 IANA 时区。",
        "提醒 desktop 复查发布",
        "receipt",
        "批准后持久保存，到期将自动发送，无需再次确认。",
        notification_permission,
        {
            **MESSAGE,
            "catchup": {"type": "boolean"},
            "trigger_at": string_field(40),
            "timezone": string_field(64),
        },
        {
            **NOTE,
            "catchup": False,
            "trigger_at": "2030-01-01T09:00:00+08:00",
            "timezone": "Asia/Shanghai",
        },
    ),
    Tool(
        "cancel_reminder",
        "取消提醒",
        "按原目标和完整 reminder_id 取消未发送提醒。",
        "取消 desktop 的指定提醒",
        "receipt",
        "仅取消待发送提醒，已发送的消息无法撤回。",
        notification_permission,
        {**NOTIFY_BASE, "reminder_id": string_field(32)},
        {**DEST, "reminder_id": "c" * 32},
    ),
)
NOTIFY_NAMES = {t.name for t in NOTIFY_TOOLS}

RELEASE_NAMES = {t.name for t in RELEASE_TOOLS}
DEPS_NAMES = {t.name for t in DEPS_TOOLS}
CI_NAMES = {t.name for t in CI_TOOLS}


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

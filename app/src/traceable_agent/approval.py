"""一次性写入授权。审批与业务参数分离，签收只在当前本地 MCP 会话有效。"""

import asyncio
import hashlib
import hmac
import json
from dataclasses import dataclass
from threading import Lock
from time import monotonic, time

from . import notifications, release
from .catalog import NOTIFY_NAMES, QueryError, Tool
from .ci import job_source
from .validation import MAX_PR_NUMBER, validate_repository


def canonical(value):
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


def validate_write(arguments, repository, number):
    if not isinstance(arguments, dict) or set(arguments) != {
        "repository",
        "pr_number",
        "content",
    }:
        raise QueryError("写入参数不符合工具定义。")
    content = arguments["content"]
    if (
        arguments["repository"] != validate_repository(repository)
        or type(arguments["pr_number"]) is not int
        or arguments["pr_number"] != number
        or not 1 <= number <= MAX_PR_NUMBER
    ):
        raise QueryError("写入目标与当前仓库或 PR 不一致。")
    if (
        not isinstance(content, str)
        or not content.strip()
        or len(content) > 4000
        or not all(c.isprintable() or c in "\n\t" for c in content)
    ):
        raise QueryError("请检查写入内容及长度。")


@dataclass(frozen=True)
class Operation:
    task: str
    id: str
    name: str
    arguments: str
    permission: str
    deadline: float

    def proof(self, key):
        # 只经 MCP _meta 发送，不进入模型、进度、历史或业务参数。
        fields = {
            "task": self.task,
            "id": self.id,
            "deadline": self.deadline,
            "permission": self.permission,
        }
        body = canonical([fields, self.name, self.arguments]).encode()
        return {**fields, "signature": hmac.digest(key, body, "sha256").hex()}


class WriteVerifier:
    """写服务在业务处理前核销。会话密钥从本地启动管道取得，重启即失效。"""

    def __init__(self, key: bytes):
        self._key = key
        self._used = set()
        self._lock = Lock()

    def consume(self, name, arguments, meta, permission):
        if not self._key or not permission or not isinstance(meta, dict):
            return False
        try:
            op = Operation(
                meta["task"],
                meta["id"],
                name,
                canonical(arguments),
                permission,
                meta["deadline"],
            )
            if (
                meta.get("permission") != permission
                or type(op.deadline) not in (int, float)
                or not isinstance(op.id, str)
                or not hmac.compare_digest(
                    op.proof(self._key)["signature"], meta["signature"]
                )
            ):
                return False
        except (KeyError, TypeError, ValueError, RecursionError):
            return False
        with self._lock:
            if monotonic() >= op.deadline or op.id in self._used:
                return False
            self._used.add(op.id)
            return True


async def execute_write(
    run, registry, tool: Tool, arguments, number, identifier, dispatch
):
    """逐项预检、确认、复核，再登记发送。任何异常都不会重试写入。"""
    if not run.full or tool.read_only:
        raise QueryError("只读模式禁止写入。")
    repository = run.history.repository_for(run.task_id)
    op_id = hashlib.sha256(canonical([run.task_id, identifier]).encode()).hexdigest()
    if op_id in run.operations:
        raise QueryError("操作 ID 已处理，禁止重复提交。")
    run.operations.add(op_id)

    notifying = tool.name in NOTIFY_NAMES
    ci_write = tool.name == "rerun_job"
    publishing = tool.name == "create_release"
    if ci_write or publishing:
        deadline = int((time() + run.started + run.limit - monotonic()) * 1000)
        job = run.rerun_candidate

    def check():
        if run.remaining < 1:
            raise QueryError("已达到工具执行上限。")
        if not run.full or registry.tools.get(tool.name) is not tool:
            raise QueryError("工具不可用或运行模式已变化。")
        if notifying:
            if arguments["repository"] != run.history.repository_for(run.task_id):
                raise QueryError("通知来源仓库已变更。")
            notifications.preview(run.history.path, tool, arguments)
        elif publishing:
            if (
                arguments.get("repository") != run.history.repository_for(run.task_id)
                or not run.target
                or run.target["repository"] != repository
                or run.target.get("sha", arguments["target_sha"])
                != arguments["target_sha"]
            ):
                raise QueryError("发布仓库与绑定对象不一致。")
        elif ci_write:
            if (
                not job
                or run.target.get("kind") != "run"
                or run.target["value"] != str(arguments.get("run_id"))
                or arguments.get("repository")
                != run.history.repository_for(run.task_id)
                or job["arguments"] != arguments
                or run.rerun_candidate != job
            ):
                raise QueryError("审批目标与已核实的失败作业不一致。")
        else:
            validate_write(arguments, run.history.repository_for(run.task_id), number)
        permission = tool.permission(repository) if tool.permission else None
        if not isinstance(permission, str) or not permission:
            raise QueryError("缺少此操作所需的写入权限。")
        if asyncio.current_task().cancelling():
            raise asyncio.CancelledError
        if monotonic() >= run.started + run.limit:
            raise TimeoutError
        return Operation(
            run.task_id,
            op_id,
            tool.name,
            canonical(arguments),
            permission,
            deadline if ci_write or publishing else run.started + run.limit,
        )

    op = check()
    if not run.approve_write:
        raise QueryError("写入需要交互式审批，未执行。")
    await registry.recheck(tool)
    if check() != op:
        raise QueryError("目标、内容或权限已变化，未申请审批。")
    target = (
        job_source(repository, arguments["run_id"], arguments["job_id"])
        if ci_write
        else (
            f"{repository}@{arguments['tag']}"
            if publishing
            else f"{repository}#{number}"
        )
    )
    if notifying:
        target = arguments["target_id"]
    audit = {
        "id": op.id,
        "name": op.name,
        "target": target,
        "repository": run.history.saved_repository_for(run.task_id),
    }
    preview = {
        "reason": tool.description,
        "target": target,
        "content": job["preview"] if ci_write else arguments.get("content"),
        "impact": tool.impact,
    }
    if notifying:
        preview = notifications.preview(run.history.path, tool, arguments)
        if getattr(run, "retry_notice", False):
            preview["reason"] = (
                "上次投递明确失败。本次只重试通知，发布不会再次执行。\n"
                + preview["reason"]
            )
        audit.update(source_task=arguments["source_task"])
        if tool.name == "send_message":
            audit["message_digest"] = notifications.message_digest(arguments)
        if tool.name == "cancel_reminder":
            audit.update(reminder_id=arguments["reminder_id"])
        elif tool.name == "create_reminder":
            audit.update(digest=notifications.digest(arguments))
    if ci_write:
        audit.update(
            run_id=arguments["run_id"],
            attempt=arguments["attempt"],
            job_id=arguments["job_id"],
            sha=arguments["head_sha"],
        )
    if publishing:
        audit.update(
            tag=arguments["tag"],
            sha=arguments["target_sha"],
            visibility=arguments["visibility"],
            create_tag=arguments["create_tag"],
        )
        preview = release.preview(arguments)
    if getattr(run, "durable", False):
        from .checkpoints import digest

        run.binding = digest([op.name, op.arguments, op.permission])
    while True:
        decision = await run.approve_write(run, audit.copy(), preview)
        if not publishing or not isinstance(decision, dict) or "edit" not in decision:
            break
        if check() != op:
            raise QueryError("发布参数已变化，审批已失效。")
        # 编辑仅生成新预览。新的 ticket 和签名必须绑定最终正文。
        arguments = {**arguments, "body": decision["edit"]}
        preview = release.preview(arguments)
        op = check()
    if decision is not True:
        run.record("declined", audit)
        run.declined = True
        return None
    if getattr(run, "durable", False):
        boundary = run.saved.copy()
        boundary.pop("previous", None)
        boundary.update(
            used=monotonic() - run.started,
            since=time(),
            waited=run.waited,
            recovered=True,
        )
        run.record("confirmed", audit, checkpoint=boundary)
    else:
        run.record("confirmed", audit)
    await registry.recheck(tool)
    if check() != op:
        raise QueryError("目标、内容或权限已变化，本次批准已失效。")
    # 事件写入与运行状态检查共用 SQL。取消、重启及迟到回复都无法再次取得批准。
    run.record("write_dispatched", audit)
    receipt = await dispatch(op)
    if (
        not isinstance(receipt, dict)
        or receipt.get("id") != op.id
        or receipt.get("target") != target
        or receipt.get("name", op.name) != op.name
        or not isinstance(receipt.get("repository", repository), str)
        or receipt.get("repository", repository).lower() != repository.lower()
        or receipt.get("status")
        not in (("accepted", "failed") if ci_write else ("succeeded", "failed"))
        or notifying
        and not notifications.valid_receipt(receipt, audit)
        or publishing
        and not release.valid_receipt(receipt, audit)
        or ci_write
        and any(
            receipt.get(k) != audit[k]
            for k in ("run_id", "job_id", "attempt", "sha", "name", "repository")
        )
    ):
        raise QueryError("外部操作结果不明，请先核对回执。")
    result = dict(type="receipt", **audit, status=receipt["status"])
    if publishing and receipt["status"] == "succeeded":
        result.update(
            release_id=receipt["release_id"],
            url=receipt["url"],
            tag_created=receipt["tag_created"],
        )
    if notifying:
        result.update(
            {k: receipt[k] for k in ("message_id", "delivery", "service_receipt")}
        )
    run.record("evidence", result)
    if receipt["status"] == "failed":
        if notifying:
            raise notifications.DeliveryFailed(result)
        if publishing:
            raise QueryError(
                receipt.get("reason") or "创建发布失败，请检查标签和写入权限。"
            )
        if ci_write:
            raise QueryError(
                receipt.get("reason") or "重跑未成功，请检查 Actions 权限。"
            )
        raise QueryError("写入未成功，请查看任务回执。")
    return result

"""一次性写入授权。审批与业务参数分离，签收只在当前本地 MCP 会话有效。"""

import asyncio
import hashlib
import hmac
import json
from dataclasses import dataclass
from threading import Lock
from time import monotonic

from .catalog import QueryError, Tool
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

    def check():
        if run.remaining < 1:
            raise QueryError("已达到工具执行上限。")
        if not run.full or registry.tools.get(tool.name) is not tool:
            raise QueryError("工具不可用或运行模式已变化。")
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
            run.started + run.limit,
        )

    op = check()
    if not run.approve_write:
        raise QueryError("写入需要交互式审批，未执行。")
    await registry.recheck(tool)
    if check() != op:
        raise QueryError("目标、内容或权限已变化，未申请审批。")
    target = f"{repository}#{number}"
    audit = {
        "id": op.id,
        "name": op.name,
        "target": target,
        "repository": run.history.saved_repository_for(run.task_id),
    }
    preview = {
        "reason": tool.description,
        "target": target,
        "content": arguments["content"],
        "impact": tool.impact,
    }
    if await run.approve_write(run, audit.copy(), preview) is not True:
        run.record("declined", audit)
        run.declined = True
        return None
    run.record("confirmed", audit)
    await registry.recheck(tool)
    if check() != op:
        raise QueryError("目标、内容或权限已变化，本次批准已失效。")
    # 事件写入与运行状态检查共用 SQL。取消、重启及迟到回复都无法再次取得批准。
    run.remaining -= 1
    run.record("write_dispatched", audit)
    receipt = await dispatch(op)
    if (
        not isinstance(receipt, dict)
        or receipt.get("id") != op.id
        or receipt.get("target") != target
        or receipt.get("name", op.name) != op.name
        or not isinstance(receipt.get("repository", repository), str)
        or receipt.get("repository", repository).lower() != repository.lower()
        or receipt.get("status") not in ("succeeded", "failed")
    ):
        raise QueryError("外部操作结果不明，请先核对回执。")
    result = dict(type="receipt", **audit, status=receipt["status"])
    run.record("evidence", result)
    if receipt["status"] == "failed":
        raise QueryError("写入未成功，请查看任务回执。")
    return result

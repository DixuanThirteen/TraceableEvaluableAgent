"""仅在测试中注册。标准 stdio MCP 模拟写入，只在内存中计数。"""

import json
import sys
from pathlib import Path

from traceable_agent.approval import WriteVerifier
from traceable_agent.catalog import Service, Tool

WRITE = Tool(
    "simulate_note",
    "模拟备注",
    "为所选 PR 添加模拟备注。",
    "检查通过",
    "receipt",
    "只在本次测试进程内计数，不会发送到 GitHub。",
    lambda repo: "revision-1",
)


def fixture_service(fault="ok"):
    return Service(
        "fixture",
        "测试模块",
        "test-service",
        Path(sys.executable),
        (WRITE,),
        ("-I", "-X", "utf8", str(Path(__file__).resolve()), fault),
    )


def listing(fault):
    spec = {
        "name": WRITE.name,
        "description": WRITE.description,
        "inputSchema": WRITE.schema(),
        "annotations": {"readOnlyHint": False},
    }
    if fault == "missing":
        return []
    if fault == "duplicate":
        return [spec, spec]
    if fault == "unknown":
        return [spec, {**spec, "name": "other_tool"}]
    if fault == "schema":
        spec["inputSchema"]["properties"]["content"]["type"] = "integer"
    if fault == "scope":
        spec["inputSchema"]["additionalProperties"] = True
    if fault == "annotation":
        spec["annotations"]["readOnlyHint"] = True
    return [spec]


def main(fault):
    verifier = WriteVerifier(b"")
    count = 0
    lists = 0
    for line in sys.stdin:
        request = json.loads(line)
        method = request["method"]
        params = request.get("params", {})
        if method == "local/approval" and "--approval-stdin" in sys.argv and not lists:
            verifier = WriteVerifier(bytes.fromhex(params["key"]))
            continue
        if "id" not in request:
            continue
        if method == "initialize":
            result = {
                "protocolVersion": params["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "test-service", "version": "1"},
            }
        elif method == "tools/list":
            if fault == "disconnect":
                return
            lists += 1
            result = {
                "tools": listing(
                    "schema" if fault == "changed" and lists > 2 else fault
                )
            }
        elif method == "tools/call":
            args = params["arguments"]
            meta = params.get("_meta")
            if params["name"] != WRITE.name or not verifier.consume(
                WRITE.name, args, meta, "revision-1"
            ):
                result = {"content": [], "isError": True}
            else:
                count += 1
                if fault == "lost":
                    return
                result = {
                    "content": [],
                    "structuredContent": {
                        "id": meta["id"],
                        "target": f"{args['repository']}#{args['pr_number']}",
                        "status": "failed" if fault == "failed" else "succeeded",
                        **({"name": "other_tool"} if fault == "wrong-name" else {}),
                        **(
                            {"repository": "other/repo"}
                            if fault == "wrong-repo"
                            else {}
                        ),
                        "count": count,
                        "untrusted": "do-not-store-this",
                    },
                }
        else:
            raise AssertionError(method)
        print(
            json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}),
            flush=True,
        )


if __name__ == "__main__":
    main(sys.argv[1])

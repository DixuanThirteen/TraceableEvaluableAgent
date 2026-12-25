"""R01–R07 公开样例复验。只读 cli/cli，不调用模型，不加载凭据或本地历史。"""

import argparse
import asyncio
import json
from datetime import datetime

from traceable_agent.catalog import REPO_TOOLS, QueryError
from traceable_agent.services import call_tool, tool_session

REPO = "cli/cli"
PATH = "pkg/cmd/auth/shared/gitcredentials/helper_config.go"


async def verify():
    for full in (True, False):
        async with tool_session(full=full) as (session, tools):
            assert len(tools) == 7 and not session.modules[0]["issues"]
            assert set(session.tools) == {tool.name for tool in REPO_TOOLS}
            assert all(t.read_only for t in session.tools.values())
            print(
                "full" if full else "readonly",
                session.modules[0]["tools"][0]["version"],
                list(session.tools),
            )

    async with tool_session() as (session, _):

        async def read(code, name, **args):
            result = await call_tool(session, name, dict(repository=REPO, **args))
            meta = result["meta"]
            print(
                code,
                name,
                json.dumps(args),
                result["source_url"],
                meta["fetched_at"],
                "partial",
                result["incomplete"],
                "next",
                meta["next_page"],
            )
            return result

        start, end = "2026-11-01T00:00:00Z", "2026-12-01T00:00:00Z"
        search = await read(
            "R04",
            "search_work_items",
            kind="issue",
            state="closed",
            label="bug",
            since=start,
            until=end,
        )
        print(
            "created",
            [(item["number"], item["created_at"]) for item in search["items"]],
        )
        assert search["items"] and all(
            datetime.fromisoformat(start)
            <= datetime.fromisoformat(item["created_at"])
            <= datetime.fromisoformat(end)
            for item in search["items"]
        )
        merged = await read(
            "R04", "search_work_items", kind="pr", state="merged", page=2
        )
        assert merged["items"] and all(row["merged_at"] for row in merged["items"])
        print("merged page 2", len(merged["items"]), merged["items"][0]["source_url"])

        issue = (await read("R05", "get_issue", issue_number=15390))["issue"]
        print("issue", issue["labels"], len(issue["assignees"]), len(issue["comments"]))
        number = next(
            pr["number"] for pr in issue["linked_prs"] if pr["number"] == 15407
        )
        overview = (await read("R01", "get_pr_overview", pr_number=number))["overview"]
        print(
            "pr",
            overview["state"],
            overview["head_ref"],
            overview["head_sha"],
            overview["base_ref"],
            overview["base_sha"],
        )
        files = await read("R02", "list_pr_files", pr_number=number)
        print(
            "paths",
            files["meta"]["directories"],
            [
                (f["filename"], f["additions"], f["deletions"], len(f.get("patch", "")))
                for f in files["files"]
            ],
        )
        assert PATH in [f["filename"] for f in files["files"]]
        for scope in ("discussion", "reviews", "inline"):
            comments = (
                await read(
                    "R03",
                    "list_pr_comments",
                    pr_number=number if scope != "inline" else 15428,
                    scope=scope,
                )
            )["comments"]
            print(
                scope,
                len(comments),
                [
                    (
                        c["author"],
                        c.get("state"),
                        c.get("path"),
                        c.get("line"),
                        c["source_url"],
                    )
                    for c in comments[:3]
                ],
            )
            if scope in ("reviews", "inline"):
                assert comments

        history = await read(
            "R07",
            "list_path_commits",
            revision=overview["base_sha"],
            path=PATH,
            per_page=5,
        )
        assert history["sample"]["revision_sha"] == overview["base_sha"]
        print("candidates", history["reviewer_candidates"])
        assert history["reviewer_candidates"]
        for candidate in history["reviewer_candidates"]:
            sha = candidate["commits"][0]
            detail = (await read("R06", "get_commit", sha=sha))["commit"]
            print("commit", detail["author"], detail["date"], detail["parents"])
            assert detail["sha"] == sha and detail["login"] == candidate["login"]
            assert any(f["filename"] == PATH for f in detail["files"])
        try:
            await read("R01", "get_pr_overview", pr_number=15390)
        except QueryError as error:
            assert "404" in str(error)
            print("R01 Issue rejected", error)
        else:
            raise AssertionError("Issue 被接受为 PR")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live", action="store_true", required=True, help="向 GitHub 发送匿名只读请求"
    )
    parser.parse_args()
    asyncio.run(verify())

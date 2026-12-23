"""核对聊天记录按会话隔离，普通追问只带入可展示的回复和成功查询的证据。"""

from traceable_agent.history import History
from traceable_agent.llm_chat import chat_messages


def test_chat_reopen_order_isolation_and_redaction(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "secret-value")
    path = tmp_path / "chat.db"
    with History(path) as history:
        history.append_turn("a", "first secret-value", "answer secret-value")
        history.append_turn("b", "unrelated", "another thread")
        history.append_turn("a", "next", "reply")
    with History(path) as history:
        first, second = history.threads()
        assert first["title"] == "first [REDACTED]"
        assert first["turns"] == 2
        assert second["id"] == "b"
        assert history.conversation("missing") == []
        assert history.conversation("a", 1)[0]["prompt"] == "next"
        messages = chat_messages(history.conversation("a"), "follow up")
        assert [m["content"] for m in messages] == [
            "first [REDACTED]",
            "answer [REDACTED]",
            "next",
            "reply",
            "follow up",
        ]


def test_pr_chat_restores_task_without_replaying_private_events(tmp_path):
    with History(tmp_path / "chat.db") as history:
        task = history.start("demo/project", "PR #7 · 文件？")
        history.event(task, "model_request", {"content": "internal"}, 1)
        args = {"repository": "demo/project", "pr_number": 7}
        history.event(task, "validated", {"pr_number": 7}, 1)
        history.event(
            task, "tool_request", {"name": "list_pr_files", "arguments": args}, 1
        )
        history.event(
            task,
            "tool_result",
            {
                **args,
                "source_url": "https://github.com/demo/project/pull/7",
                "incomplete": False,
                "files": [{"filename": "a.py", "status": "added"}],
            },
            2,
        )
        history.finish(task, "succeeded", "新增文件", 3)
        history.append_turn("thread", "文件？", "新增文件", task)
        turns = history.conversation("thread")
        assert turns[0]["task"] == history.get(task)
        messages = chat_messages(turns, "文件名？")
        assert messages[0]["content"] == "demo/project PR #7 · 文件？"
        assert "a.py" in messages[1]["content"]
        assert "internal" not in str(messages)
        assert messages[-1] == {"role": "user", "content": "文件名？"}


def test_failed_tasks_are_not_replayed_to_model():
    failed = {"task": {"status": "cancelled"}, "prompt": "old", "answer": "x"}
    assert chat_messages([failed], "new") == [{"role": "user", "content": "new"}]


def test_follow_up_keeps_both_kinds_of_evidence_with_a_bounded_context():
    # 把超长正文放在合并信息之前，防止简单地从末尾截断而丢失分支和第二份证据。
    args = {"repository": "demo/project", "pr_number": 7}
    source = {
        **args,
        "source_url": "https://github.com/demo/project/pull/7",
        "incomplete": False,
    }
    stamp = "2026-01-01T00:00:00Z"
    task = {
        "status": "succeeded",
        "repository": "demo/project",
        "question": "PR #7 概况和评论",
        "events": [
            {"kind": "validated", "payload": args},
            {
                "kind": "tool_request",
                "payload": {"name": "get_pr_overview", "arguments": args},
            },
            {
                "kind": "tool_result",
                "payload": {
                    **source,
                    "overview": {
                        "body": "a" * 7000,
                        "base_ref": "main",
                        "state": "merged",
                        "base_repo": "demo/project",
                        "head_repo": None,
                        "head_ref": "feature",
                        "title": "PR",
                        "author": "demo",
                        "draft": False,
                        "merged_by": "demo",
                        "created_at": stamp,
                        "updated_at": stamp,
                        "merged_at": stamp,
                        "commits": 1,
                        "changed_files": 1,
                        "additions": 1,
                        "deletions": 0,
                        "comments": 1,
                    },
                },
            },
            {
                "kind": "tool_request",
                "payload": {"name": "list_pr_comments", "arguments": args},
            },
            {
                "kind": "tool_result",
                "payload": {
                    **source,
                    "comments": [
                        {
                            "body": "请补测试",
                            "author": "demo",
                            "id": 1,
                            "created_at": stamp,
                            "updated_at": stamp,
                            "source_url": source["source_url"] + "#issuecomment-1",
                        }
                    ],
                },
            },
        ],
    }
    turn = {"prompt": "概况和评论", "answer": "已获取", "task": task}
    reply = chat_messages([turn], "有哪些建议？")[1]["content"]
    assert "main" in reply and "请补测试" in reply and "已截断" in reply
    assert "merged" in reply and "https://github.com/demo/project/pull/7" in reply
    assert len(task["events"][2]["payload"]["overview"]["body"]) == 7000
    assert len(reply) < 6100

"""A5 只使用临时库和合成对话。"""

import sqlite3

import pytest

from traceable_agent.history import History
from traceable_agent.llm_chat import chat_messages
from traceable_agent.threads import ThreadError


def query(
    history, thread="one", repo="demo/code", parent=None, question="PR #4 · 改动？"
):
    task = history.start(
        repo, question, thread_id=thread, parent_id=parent, execution={"calls": []}
    )
    history.event(task, "validated", {"repository": repo, "pr_number": 4}, 0)
    history.finish(task, "succeeded", "新结论" if parent else "原结论", 1)
    history.append_turn(thread, "改动？", history.get(task)["detail"], task)
    return task


def test_thread_summary_filters_and_metadata(tmp_path):
    db = tmp_path / "history.db"
    with History(db) as history:
        history.append_turn("one", "first", "100%_OK")
        query(history)
        history.append_turn("two", "last", "other")
        history.change_thread("one", "rename", "自定义标题")
        history.change_thread("one", "pinned", True)
        history.change_thread("one", "archived", True)
    with History(db) as history:
        row, other = history.threads("%_ok")
        assert row["title"] == "自定义标题" and row["archived"] and row["pinned"]
        assert row["repositories"] == ["demo/code"] and row["turns"] == 2
        assert set(row["facets"]) == {"repo:succeeded", "chat:succeeded"}
        assert row["hit"] and not other["hit"]
        assert history.threads("#4")[0]["hit"]
        history.change_thread("one", "archived", False)
        assert not history.threads()[0]["archived"]
        for op, value in [
            ("rename", "  "),
            ("rename", "x" * 81),
            ("pinned", 1),
            ("delete", False),
        ]:
            with pytest.raises(ThreadError):
                history.change_thread("one", op, value)
        assert len(history.conversation("one")) == 2


def test_two_windows_cannot_mix_or_revive_threads(tmp_path):
    db = tmp_path / "history.db"
    with History(db) as a, History(db) as b:
        a.change_thread("one", "bind", "Demo/Code")
        assert b.threads()[0]["repositories"] == ["Demo/Code"]
        with pytest.raises(ThreadError):
            b.change_thread("one", "bind", "other/repo")
        with pytest.raises(ThreadError):
            query(b, repo="other/repo")
        with pytest.raises(ThreadError):
            b.chat_context("one", {"repository": "other/repo"})
        assert b.recent() == []
        task = query(b)
        a.append_turn("one", "ok", "answer", execution={"calls": []})
        a.change_thread("one", "delete", True)
        assert not b.threads() and b.conversation("one") == []
        assert b.get(task)["detail"] == "原结论"
        assert b.get(task)["execution"] == {"calls": []}
        with pytest.raises(ThreadError):
            b.append_turn("one", "late", "late")
        with pytest.raises(ThreadError):
            b.chat_context("one", None)


def test_requery_keeps_original_and_checks_parent(tmp_path):
    with History(tmp_path / "chat.db") as history:
        old = query(history)
        original = history.get(old)
        new = query(history, parent=old)
        assert old != new and history.get(old) == original
        assert history.get(new)["parent_id"] == history.recent()[0]["parent_id"] == old
        assert history.conversation("one")[1]["task"]["parent_id"] == old
        for kwargs in (
            {"thread": "two"},
            {"question": "PR #5 · 改动？"},
            {"repo": "elsewhere/code"},
        ):
            with pytest.raises(ThreadError):
                query(history, parent=old, **kwargs)
        assert len(history.recent()) == 2 and len(history.threads()) == 1


def test_legacy_mixed_repository_thread_stays_readable_but_is_never_sent(tmp_path):
    db = tmp_path / "chat.db"
    with History(db) as history:
        query(history)
        query(history, "two", "other/project")
    # 构造旧版未限制跨仓库的会话，不使用用户历史。
    with sqlite3.connect(db) as conn:
        conn.execute("DELETE FROM chat_threads")
        conn.execute("UPDATE chat_turns SET thread_id='legacy'")
    with History(db) as history:
        assert len(history.conversation("legacy")) == 2
        assert len(history.threads()[0]["repositories"]) == 2
        with pytest.raises(ThreadError):
            history.chat_context("legacy", None)
        with pytest.raises(ThreadError):
            history.change_thread("legacy", "bind", "demo/code")
        assert history.chat_context("fresh", None) == []


def test_same_name_file_and_range_versions_round_trip(tmp_path):
    path = tmp_path / "typed.db"
    base = {"repository": "demo/code", "base": "release", "baseKind": "tag"}
    file = {**base, "kind": "file", "value": "a.py", "sha": "a" * 40}
    pair = {
        **base,
        "kind": "range",
        "value": "release",
        "valueKind": "branch",
        "base_sha": "a" * 40,
        "sha": "b" * 40,
    }
    with History(path) as history:
        for target in [file, pair]:
            history.append_turn("one", "test", "ok", target=target)
    with History(path) as history:
        turns = history.chat_context("one", None)
        assert [row["target"] for row in turns] == [file, pair]
        prompt = chat_messages(turns, "continue")[2]["content"]
        assert "branch" in prompt and "tag" in prompt
        assert pair["sha"] in prompt and pair["base_sha"] in prompt


def test_version_snapshot_in_chat_and_history(tmp_path):
    db = tmp_path / "chat.db"
    snapshot = {
        "repository": "demo/code",
        "kind": "branch",
        "value": "feature/a",
        "sha": "a" * 40,
    }
    with History(db) as history:
        history.append_turn("one", "first", "answer", target=snapshot)
        snapshot["sha"] = "b" * 40
        history.append_turn("one", "second", "answer", target=snapshot)
        history.append_turn(
            "ci", "run", "answer", target={**snapshot, "kind": "run", "value": "42"}
        )
    with History(db) as history:
        assert history.threads()[0]["facets"] == ["ci:succeeded"]
        turns = history.chat_context("one", None)
        assert [t["target"]["sha"] for t in turns] == ["a" * 40, "b" * 40]
        prompt = chat_messages(turns, "more")[0]["content"]
        assert "feature/a" in prompt and "a" * 40 in prompt and "b" * 40 not in prompt

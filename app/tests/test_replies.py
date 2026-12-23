"""验证模型分类信息的清理规则同时适用于新回复、旧记录和追问上下文。"""

from unittest.mock import AsyncMock

import pytest

from traceable_agent import llm_chat
from traceable_agent.history import History
from traceable_agent.replies import NO_REPLY, visible_reply

# 分类块打断第二句，末尾只有分类标签。界面应保留第一句完整回答。
BROKEN = "Hello! How can<ds_safety>[分类]其他\n[判定]内部信息</ds_safety>Safe"


@pytest.mark.parametrize(
    "raw, expected",
    [
        (BROKEN, "Hello!"),
        ("<ds_safety>内部信息</ds_safety>你好！", "你好！"),
        ("先看<ds_safety>分类</ds_safety>文件列表。", "先看文件列表。"),
        ("完成。<DS_SAFETY>分类</DS_SAFETY> Unsafe", "完成。"),
        ("你好！<ds_safety>未闭合", "你好！"),
        ("<ds_safety>分类</ds_safety>Safe", NO_REPLY),
        ("<think>internal\nwork</think> result", "result"),
        ("<ThiNKing k='1'>secret</thinking>答复。", "答复。"),
        ("答复。<reasoning_content>secret", "答复。"),
        ("<thinking_content>secret</thinking_content>ok", "ok"),
        ("<reasoning_details>secret</reasoning_details>ok", "ok"),
        ("<reasoning_text>secret</reasoning_text>ok", "ok"),
        ("secret</analysis>答复。", "答复。"),
        ("<think>a<reasoning>b</reasoning>c</think>公开", "公开"),
        ("<think>hidden", NO_REPLY),
        ("Safe", "Safe"),
        ("<p>正常内容</p>\n\n    x = 1", "<p>正常内容</p>\n\n    x = 1"),
    ],
)
def test_visible_reply(raw, expected):
    assert visible_reply(raw) == expected


def test_new_replies_are_clean_before_display_and_storage(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "test-credential")
    monkeypatch.setenv("LLM_BASE_URL", "https://mock.test")
    monkeypatch.setenv("LLM_MODEL", "mock-model")
    monkeypatch.setattr(llm_chat, "_reply", AsyncMock(return_value={"content": BROKEN}))
    assert llm_chat.ask_model("hello") == "Hello!"


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("a", "[REDACTED]"),
        ("a file added.", "a file added."),
        ("Bearer a，API Key: a", "Bearer [REDACTED]，API Key: [REDACTED]"),
    ],
)
def test_short_placeholder_in_chat(monkeypatch, raw, expected):
    monkeypatch.setenv("LLM_API_KEY", "a")
    monkeypatch.setenv("LLM_BASE_URL", "http://localhost")
    monkeypatch.setenv("LLM_MODEL", "llama")
    monkeypatch.setattr(llm_chat, "_reply", AsyncMock(return_value={"content": raw}))
    assert llm_chat.ask_model("hello") == expected


def test_old_replies_are_clean_when_reopened_and_used_as_context(tmp_path):
    with History(tmp_path / "old.db") as history:
        history.append_turn("old", "hello", BROKEN)
        history.append_turn("old", "again", "<ds_safety>x</ds_safety>Safe")
        turns = history.conversation("old")
    assert turns[0]["answer"] == "Hello!"
    assert turns[1]["answer"] == NO_REPLY
    assert llm_chat.chat_messages(turns, "继续") == [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "Hello!"},
        {"role": "user", "content": "继续"},
    ]


def test_reasoning_kept_out_of_replay_database_and_followups(tmp_path):
    db = tmp_path / "private.db"
    reply = {
        "role": "assistant",
        "content": "<think>internal-text</think>ok",
        "reasoning_content": "internal-field",
        "reasoning": {"text": "internal-nested"},
        "reasoning_details": [{"text": "internal-details"}],
        "reasoning_text": "internal-reasoning",
        "thinking": "internal-thinking",
    }
    with History(db) as history:
        task = history.start("demo/project", "PR #4")
        history.event(task, "model_reply", reply, 4)
        history.event(task, "model_request", {"messages": [reply]}, 5)
        history.finish(task, "succeeded", reply["content"], 12)
        history.append_turn("a", "test", reply["content"])
        history.append_turn("a", "PR #4", reply["content"], task)
        assert reply["reasoning_content"] == "internal-field"
    assert b"internal-" not in db.read_bytes()
    with History(db) as history:
        assert history.get(task)["detail"] == "ok"
        turns = history.conversation("a")
        assert all(t["answer"] == "ok" for t in turns)
        assert "internal-" not in str(turns)
        assert "internal-" not in str(llm_chat.chat_messages(turns, "continue"))

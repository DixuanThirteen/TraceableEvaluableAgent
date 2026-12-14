"""验证模型分类信息的清理规则同时适用于新回复、旧记录和追问上下文。"""

from types import SimpleNamespace
from unittest.mock import MagicMock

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
        ("Safe", "Safe"),
        ("<p>正常内容</p>\n\n    x = 1", "<p>正常内容</p>\n\n    x = 1"),
    ],
)
def test_visible_reply(raw, expected):
    assert visible_reply(raw) == expected


def test_new_replies_are_clean_before_display_and_storage(monkeypatch):
    client = MagicMock()
    client.chat.completions.create.return_value.choices = [
        SimpleNamespace(message=SimpleNamespace(content=BROKEN))
    ]
    monkeypatch.setattr(llm_chat, "model_config", lambda: ("key", "url", "model"))
    monkeypatch.setattr(llm_chat, "OpenAI", MagicMock(return_value=client))
    client.__enter__.return_value = client
    assert llm_chat.ask_model("hello") == "Hello!"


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

"""通用工作台整体验收。导入和本地追问必须核对同一组证据。"""

import json

import pytest

from traceable_agent.history import History
from traceable_agent.llm_chat import chat_messages
from traceable_agent.storage import StorageError
from traceable_agent.threads import ThreadError

REPO = "demo/project"
ARGS = {"repository": REPO, "pr_number": 22}
SOURCE = f"https://github.com/{REPO}/pull/22"


def import_from(h, path, policy="abort"):
    return h.manage_data({"operation": "import", "source": str(path), "policy": policy})


def save_query(
    h,
    thread,
    *,
    result=None,
    name="list_pr_files",
    arguments=ARGS,
    validated=ARGS,
    question="PR #22",
):
    task = h.start(REPO, question, thread_id=thread, prompt="files", secret="")
    if validated is not None:
        h.event(task, "validated", validated, 1)
    if name:
        h.event(task, "tool_request", {"name": name, "arguments": arguments}, 2)
    payload = {**ARGS, "source_url": SOURCE, "incomplete": False}
    payload.update(
        result
        if result is not None
        else {"files": [{"filename": "mark.py", "status": "added"}]}
    )
    h.event(task, "tool_result", payload, 3)
    h.finish(task, "succeeded", "result", 4)
    return task


@pytest.mark.parametrize(
    "changes",
    [
        {
            "result": {
                "files": [],
                "repository": "elsewhere/repo",
                "source_url": "https://github.com/elsewhere/repo/pull/22",
            }
        },
        {"result": {"files": [], "pr_number": 77, "source_url": SOURCE[:-2] + "77"}},
        {"result": {"files": [], "source_url": SOURCE + "/files"}},
        {"validated": {"repository": "elsewhere/repo", "pr_number": 22}},
        {"validated": {"pr_number": 77}},
        {"validated": None},
        {"question": "PR #77"},
        {"arguments": {"repository": "elsewhere/repo", "pr_number": 22}},
        {"arguments": {"pr_number": 77}},
        {"name": None},
        {"name": "get_pr_overview"},
        {"name": "get_pr_overview", "result": {"overview": None}},
        {"name": "get_pr_overview", "result": {"overview": {"title": "no base repo"}}},
        {"name": "list_pr_comments", "result": {"comments": [None]}},
        {"result": {"files": [{"filename": "x", "status": "renamed"}]}},
        {"result": {"files": [], "comments": []}},
    ],
)
def test_invalid_evidence_is_readable_but_never_sent_or_imported(tmp_path, changes):
    source = tmp_path / "source.sqlite3"
    with History(source) as h:
        save_query(h, "good")
        task = save_query(h, "broken", **changes)
    with History(source) as h:
        assert h.conversation("broken")[0]["task"]["id"] == task
        refs = []
        with pytest.raises(ThreadError, match="本次未发送"):
            chat_messages(h.chat_context("broken", None), "continue", evidence=refs)
        assert not refs
    with History(tmp_path / "dest.sqlite3") as dest:
        dest.append_turn("existing", "p", "a", secret="")
        with pytest.raises(StorageError, match="PR 证据"):
            import_from(dest, source, "skip")
        assert dest.recent() == []
        assert [row["id"] for row in dest.threads()] == ["existing"]


def test_legacy_validated_number_and_repository_casing_remain_usable(tmp_path):
    source = tmp_path / "source.sqlite3"
    with History(source) as h:
        old = h.start("Demo/Project", "PR #1", secret="")
        h.finish(old, "failed", "old", 1)
        task = save_query(
            h, "t", validated={"pr_number": 22}, arguments={"pr_number": 22}
        )
    with History(tmp_path / "dest.sqlite3") as dest:
        assert import_from(dest, source)["tasks"] == 2
        refs = []
        sent = chat_messages(dest.chat_context("t", None), "continue", evidence=refs)
        assert "mark.py" in sent[1]["content"]
        assert [key for _, key in refs] == [task]


def test_partial_task_keeps_verified_evidence_after_second_tool_failure(tmp_path):
    source = tmp_path / "source.sqlite3"
    with History(source) as h:
        task = h.start(REPO, "PR #22", thread_id="t", prompt="p", secret="")
        h.event(task, "validated", ARGS, 0)
        h.event(task, "tool_request", {"name": "list_pr_files", "arguments": ARGS}, 1)
        h.event(
            task,
            "tool_result",
            {**ARGS, "source_url": SOURCE, "incomplete": False, "files": []},
            2,
        )
        h.event(
            task, "tool_request", {"name": "list_pr_comments", "arguments": ARGS}, 3
        )
        h.finish(task, "failed", "error", 4)
    with History(tmp_path / "dest.sqlite3") as dest:
        assert import_from(dest, source)["tasks"] == 1
        assert dest.get(task)["events"][2]["payload"]["source_url"] == SOURCE
        assert chat_messages(dest.chat_context("t", None), "new") == [
            {"role": "user", "content": "new"}
        ]


@pytest.mark.parametrize("invalid_repo", ["elsewhere/repo", None, 123])
def test_inconsistent_snapshot_stays_read_only_even_outside_context(
    tmp_path, invalid_repo
):
    source = tmp_path / "source.sqlite3"
    snapshot = {"repository": REPO, "kind": "branch", "sha": "a" * 40, "value": "main"}
    with History(source) as h:
        h.append_turn("t", "p", "a", target=snapshot, secret="")
        for _ in range(13):
            h.append_turn("t", "p", "a", secret="")
        with h._db:
            h._db.execute(
                "UPDATE turn_objects SET snapshot=?",
                (json.dumps({**snapshot, "repository": invalid_repo}),),
            )
        assert len(h.conversation("t")) == 14
        with pytest.raises(ThreadError, match="仅可回看"):
            h.chat_context("t", None)
        with pytest.raises(ThreadError):
            h.change_thread("t", "bind", REPO)
        with pytest.raises(ThreadError):
            save_query(h, "t")
    with History(tmp_path / "dest.sqlite3") as dest:
        with pytest.raises(StorageError, match="对象快照"):
            import_from(dest, source)
        assert not dest.threads()


def test_repeated_transfer_preserves_valid_snapshot_and_requery(tmp_path):
    target = {
        "repository": "Demo/Project",
        "kind": "branch",
        "value": "same",
        "sha": "f" * 40,
    }
    with History(tmp_path / "origin.sqlite3") as src:
        src.append_turn("t", "first", "answer", secret="", target=target)
        parent = save_query(src, "t")
        path = src.manage_data({"operation": "export"})["path"]
    for index in range(2):
        with History(tmp_path / f"dest-{index}.sqlite3") as h:
            import_from(h, path)
            if not index:
                child = h.start(
                    REPO,
                    "PR #22",
                    thread_id="t",
                    prompt="files",
                    parent_id=parent,
                    secret="",
                )
                h.finish(child, "cancelled", "stop", 2)
            rows = h.chat_context("t", None)
            assert rows[0]["target"] == target
            assert rows[2]["task"]["parent_id"] == parent
            refs = []
            chat_messages(rows, "continue", evidence=refs)
            assert [key for _, key in refs] == [parent]
            path = h.manage_data({"operation": "export"})["path"]

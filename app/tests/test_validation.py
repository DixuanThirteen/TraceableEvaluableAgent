"""分别验证用户输入、模型工具参数和 GitHub 返回证据，覆盖仓库与编号不一致的情况。"""

import pytest

from traceable_agent.validation import (
    TOOL_RESULTS,
    extract_pr,
    valid_result,
    validate_call,
    validate_repository,
)

REPO = "octo-cat/hello.world"


@pytest.mark.parametrize(
    "slug", [REPO, "a/.github", "A1/b_C-3", "a" * 39 + "/" + "r" * 100]
)
def test_repository(slug):
    assert validate_repository(slug) == slug


@pytest.mark.parametrize(
    "slug",
    [
        "",
        "a",
        "/r",
        "a/",
        "a/.",
        "a/..",
        "a/../r",
        "-a/r",
        "a-/r",
        "a--b/r",
        "a" * 40 + "/r",
        "a/" + "r" * 101,
        "a/r%2Fescape",
        "a/r?q",
        "a/r#42",
        "a/r\n",
        "https://github.com/a/r",
    ],
)
def test_reject_bad_repository(slug):
    with pytest.raises(ValueError, match="owner/repo"):
        validate_repository(slug)


@pytest.mark.parametrize(
    "question",
    [
        "PR #42 改了哪些文件？",
        "请查pr42的改动",
        "PR 42",
        "#42",
        "显示 #42 的前 5 个文件",
        "PR #42 · src/main.rs 改了吗？",
        "PR #42 · 是从 feature/search 合并到 main 的吗？",
        "2026 年的 PR #42（#42）",
        f"{REPO.upper()}#42",
        f"https://github.com/{REPO}/pull/42/files",
    ],
)
def test_single_pr(question):
    assert extract_pr(question, REPO) == 42


def test_largest_supported_pr():
    assert extract_pr("PR 2147483647", REPO) == 2147483647


@pytest.mark.parametrize(
    "question",
    [
        None,
        "PR 改了哪 3 个文件？",
        "PR #1 和 PR #2",
        "#1、#2",
        "PR 1, 2",
        "PR 1、1、2",
        "PR #0",
        "PR #-1",
        "PR 1.5",
        "PR #2147483648",
        "#" + "1" * 5000,
        "other/repo#42",
        "查一下 other/repo 的 PR #42",
        "PR #42 · 查询仓库 other/repo",
        "PR #42 · 查询 other/repo 仓库",
        "PR #42 · 查询 https://github.com/other/repo",
        "https://github.com/other/repo/pull/42",
    ],
)
def test_reject_ambiguous_or_invalid_question(question):
    with pytest.raises(ValueError):
        extract_pr(question, REPO)


@pytest.mark.parametrize("tool", TOOL_RESULTS)
def test_inject_only_bound_repository(tool):
    assert validate_call(tool, '{"pr_number":42}', 42, REPO) == {
        "repository": REPO,
        "pr_number": 42,
    }


def test_reject_unregistered_tool():
    with pytest.raises(ValueError, match="未注册"):
        validate_call("create_pr", '{"pr_number":42}', 42, REPO)


@pytest.mark.parametrize(
    "arguments",
    [
        "invalid",
        None,
        b'{"pr_number":1}',
        "null",
        "[]",
        "{}",
        '{"pr_number":2}',
        '{"pr_number":true}',
        '{"pr_number":1.0}',
        '{"pr_number":"1"}',
        '{"pr_number":2,"pr_number":1}',
        '{"pr_number":1,"repository":"other/repo"}',
    ],
)
@pytest.mark.parametrize("tool", TOOL_RESULTS)
def test_reject_bad_arguments(arguments, tool):
    with pytest.raises(ValueError):
        validate_call(tool, arguments, 1, REPO)


# 从同一份合法证据逐项替换字段，使每个反例只改变待验证的条件。
ARGS = {"repository": REPO, "pr_number": 1}
URL = f"https://github.com/{REPO}/pull/1"
SOURCE = {**ARGS, "source_url": URL, "incomplete": False}
COMMENT = {
    "author": "alice",
    "body": "ok",
    "created_at": "2026-12-10T01:00:00Z",
    "updated_at": "2026-12-10T01:00:00Z",
    "id": 123,
    "source_url": URL + "#issuecomment-123",
}


@pytest.mark.parametrize(
    "change",
    [
        {"repository": "other/repo"},
        {"pr_number": True},
        {"pr_number": 2},
        {"source_url": "https://example.org"},
        {"incomplete": 1},
        {"overview": {}},
        {"files": [None]},
        {"files": [{"filename": "", "status": "modified"}]},
        {"files": [{"filename": "a", "status": "invalid"}]},
        {"files": [{"filename": "a", "status": "renamed"}]},
        {"files": [{"filename": "a", "status": "added"}] * 101},
    ],
)
def test_reject_mismatched_or_malformed_evidence(change):
    data = {**SOURCE, "files": [], **change}
    assert not valid_result("list_pr_files", ARGS, data)


def test_comment_source_is_bound_to_the_same_pr_and_comment():
    data = {**SOURCE, "comments": [COMMENT]}
    assert valid_result("list_pr_comments", ARGS, data)
    assert not valid_result("get_pr_overview", ARGS, data)
    assert not valid_result("list_pr_files", ARGS, data)
    assert not valid_result(
        "list_pr_comments", ARGS, {**SOURCE, "comments": [COMMENT, COMMENT]}
    )
    for change in [
        {"id": True},
        {"id": 124},
        {"body": None},
        {"source_url": URL},
        {"updated_at": "invalid"},
        {"author": ""},
    ]:
        data["comments"] = [{**COMMENT, **change}]
        assert not valid_result("list_pr_comments", ARGS, data)

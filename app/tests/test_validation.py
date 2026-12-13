import pytest

from traceable_agent.validation import extract_pr, validate_call, validate_repository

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
        "https://github.com/other/repo/pull/42",
    ],
)
def test_reject_ambiguous_or_invalid_question(question):
    with pytest.raises(ValueError):
        extract_pr(question, REPO)


def test_inject_only_bound_repository():
    assert validate_call("list_pr_files", '{"pr_number":42}', 42, REPO) == {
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
def test_reject_bad_arguments(arguments):
    with pytest.raises(ValueError):
        validate_call("list_pr_files", arguments, 1, REPO)

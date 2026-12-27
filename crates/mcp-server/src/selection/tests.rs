use super::*;
use crate::tests::mock_sequence;

#[tokio::test]
async fn pages_picker_metadata_without_issue_bodies_or_pull_requests() {
    let git = mock_sequence(vec![(
        "/repos/demo/app/issues?state=all&per_page=30&page=2",
        200,
        true,
        json!([
            {"number":1,"pull_request":{}},{"number":2,"title":"title","body":"ignored"}
        ]),
    )]);
    let result = git.selection_options(choose("issue", ""), 2).await.unwrap();
    assert_eq!(
        result,
        json!({"items":[{"value":"2","label":"title","directory":false}],"more":true})
    );
    let git = public(vec![
        (
            "/repos/Demo/App/git/ref/heads/feat/x",
            json!({"ref":"refs/heads/feat/x","object":{"type":"commit","sha":ID}}),
        ),
        (
            "/repos/Demo/App/contents/src?ref=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            json!([
                {"type":"dir","path":"src/tests"},{"type":"file","path":"src/a"}
            ]),
        ),
    ]);
    let mut file = choose("file", "src");
    file.base = Some("feat/x".into());
    file.base_kind = Some(Revision::Branch);
    let items = git.selection_options(file, 1).await.unwrap();
    assert_eq!(items["items"][0]["directory"], true);
    assert_eq!(items["items"][1]["value"], "src/a");
}

const ID: &str = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
const OTHER: &str = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";

fn choose(kind: &str, value: &str) -> Selection {
    Selection {
        repository: "demo/app".into(),
        kind: kind.into(),
        value: value.into(),
        base: None,
        base_kind: None,
        value_kind: None,
    }
}

fn public(mut replies: Vec<(&'static str, Value)>) -> GitHub {
    replies.insert(
        0,
        (
            "/repos/demo/app",
            json!({"full_name":"Demo/App","visibility":"public","private":false}),
        ),
    );
    mock_sequence(
        replies
            .into_iter()
            .map(|(path, obj)| (path, 200, false, obj))
            .collect(),
    )
}

#[tokio::test]
async fn resolves_branch_and_peels_annotated_tag() {
    let git = public(vec![(
        "/repos/Demo/App/git/ref/heads/feat/x",
        json!({"ref":"refs/heads/feat/x","object":{"type":"commit","sha":ID}}),
    )]);
    let snapshot = git
        .resolve_selection(choose("branch", "feat/x"))
        .await
        .unwrap();
    assert_eq!(
        snapshot,
        json!({"repository":"Demo/App","kind":"branch","value":"feat/x","sha":ID})
    );
    let git = public(vec![
        (
            "/repos/Demo/App/git/ref/tags/v1",
            json!({"ref":"refs/tags/v1","object":{"type":"tag","sha":ID}}),
        ),
        (
            "/repos/Demo/App/git/tags/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            json!({"sha":ID,"object":{"type":"commit","sha":OTHER}}),
        ),
    ]);
    assert_eq!(
        git.resolve_selection(choose("tag", "v1")).await.unwrap()["sha"],
        OTHER
    );
}

#[tokio::test]
async fn pins_both_ends_and_file_revision() {
    let git = public(vec![
        (
            "/repos/Demo/App/git/ref/heads/main",
            json!({"ref":"refs/heads/main","object":{"type":"commit","sha":ID}}),
        ),
        (
            "/repos/Demo/App/git/ref/tags/v2",
            json!({"ref":"refs/tags/v2","object":{"type":"commit","sha":OTHER}}),
        ),
    ]);
    let mut choice = choose("range", "v2");
    choice.base = Some("main".into());
    choice.base_kind = Some(Revision::Branch);
    choice.value_kind = Some(Revision::Tag);
    let range = git.query_selection(choice, "Demo/App").await.unwrap();
    assert_eq!(range["base_sha"], ID);
    assert_eq!(range["sha"], OTHER);
    let git = public(vec![
        ("/repos/Demo/App/commits/aaaaaaa", json!({"sha":ID})),
        (
            "/repos/Demo/App/contents/src/a%20%23%3F.ts?ref=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            json!({"path":"src/a #?.ts","type":"file","content":"discard"}),
        ),
    ]);
    let mut file = choose("file", "src/a #?.ts");
    file.base = Some("aaaaaaa".into());
    file.base_kind = Some(Revision::Commit);
    let selection = git.resolve_selection(file).await.unwrap();
    assert_eq!(selection["sha"], ID);
    assert!(selection.get("content").is_none());
}

#[tokio::test]
async fn same_name_versions_keep_both_namespaces_in_browser_file_and_range() {
    let branch = (
        "/repos/Demo/App/git/ref/heads/release",
        json!({"ref":"refs/heads/release","object":{"type":"commit","sha":ID}}),
    );
    let tag = (
        "/repos/Demo/App/git/ref/tags/release",
        json!({"ref":"refs/tags/release","object":{"type":"commit","sha":OTHER}}),
    );
    for (kind, reference, expected, dir, file) in [
        (
            "branch",
            branch.clone(),
            ID,
            "/repos/Demo/App/contents?ref=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "/repos/Demo/App/contents/app.txt?ref=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        ),
        (
            "tag",
            tag.clone(),
            OTHER,
            "/repos/Demo/App/contents?ref=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
            "/repos/Demo/App/contents/app.txt?ref=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
        ),
    ] {
        let selected = |name: &str| {
            serde_json::from_value(json!({"repository":"demo/app","kind":"file","base":"release","baseKind":kind,"value":name})).unwrap()
        };
        let body = json!({"type":"file","path":"app.txt"});
        let listing = public(vec![reference.clone(), (dir, json!([body]))])
            .selection_options(selected(""), 1)
            .await
            .unwrap();
        assert_eq!(listing["items"][0]["value"], "app.txt");
        let snapshot = public(vec![reference, (file, body)])
            .resolve_selection(selected("app.txt"))
            .await
            .unwrap();
        assert_eq!(snapshot["baseKind"], kind);
        assert_eq!(snapshot["sha"], expected);
    }
    for (a, b, first, last, start, end) in [
        ("branch", "tag", branch.clone(), tag.clone(), ID, OTHER),
        ("tag", "branch", tag, branch, OTHER, ID),
    ] {
        let pair=serde_json::from_value(json!({"repository":"demo/app","kind":"range","base":"release","value":"release","baseKind":a,"valueKind":b})).unwrap();
        let result = public(vec![first, last])
            .resolve_selection(pair)
            .await
            .unwrap();
        assert_eq!(result["base_sha"], start);
        assert_eq!(result["sha"], end);
        assert_eq!(result["baseKind"], a);
        assert_eq!(result["valueKind"], b);
    }
}

#[tokio::test]
async fn missing_version_type_does_not_guess_between_tag_and_branch() {
    let mut selection = choose("file", "a.txt");
    selection.base = Some("release".into());
    let error = public(vec![])
        .resolve_selection(selection)
        .await
        .unwrap_err();
    assert!(error.contains("类型"));
}

#[tokio::test]
async fn only_accepts_public_matching_identifiers() {
    for meta in [
        json!({"full_name":"demo/app","visibility":"private","private":true}),
        json!({"full_name":"other/app","visibility":"public","private":false}),
    ] {
        let git = mock_sequence(vec![("/repos/demo/app", 200, false, meta)]);
        assert!(
            git.resolve_selection(choose("repository", ""))
                .await
                .is_err()
        );
    }
    let git = public(vec![(
        "/repos/Demo/App/issues/9",
        json!({"number":9,"pull_request":{}}),
    )]);
    assert!(git.resolve_selection(choose("issue", "9")).await.is_err());
    let git = public(vec![(
        "/repos/Demo/App/commits/aaaaaaa",
        json!({"sha":OTHER}),
    )]);
    assert!(
        git.resolve_selection(choose("commit", "aaaaaaa"))
            .await
            .is_err()
    );
    for (kind, value, path, body) in [
        (
            "run",
            "9",
            "/repos/Demo/App/actions/runs/9",
            json!({"id":9,"head_sha":ID}),
        ),
        ("pr", "9", "/repos/Demo/App/pulls/9", json!({"number":9})),
        (
            "issue",
            "9",
            "/repos/Demo/App/issues/9",
            json!({"number":9}),
        ),
        (
            "commit",
            "aaaaaaa",
            "/repos/Demo/App/commits/aaaaaaa",
            json!({"sha":ID}),
        ),
    ] {
        let result = public(vec![(path, body)])
            .resolve_selection(choose(kind, value))
            .await
            .unwrap();
        assert_eq!(result["value"], value);
    }
}

#[test]
fn rejects_unsafe_paths_and_bad_ids() {
    for value in ["", "../x", "a/./b", "a//b", "/root", "file\n"] {
        assert!(path(value).is_err());
    }
    assert_eq!(path("%2e%2e/?x").unwrap(), "%252e%252e/%3Fx");
    assert!(number("-1").is_err());
    assert!(number("0").is_err());
    assert!(sha(&json!("short")).is_err());
}

#[tokio::test]
async fn query_does_not_prefetch_an_issue_or_search_before_approval() {
    let git = mock_sequence(vec![]);
    for (kind, value) in [("repository", ""), ("issue", "12038")] {
        assert_eq!(
            git.query_selection(choose(kind, value), "Demo/App")
                .await
                .unwrap(),
            json!({"kind":kind,"value":value,"repository":"Demo/App"})
        );
    }
    for (kind, value) in [
        ("run", "3"),
        ("repository", "x"),
        ("issue", "2147483648"),
        ("issue", "01"),
    ] {
        assert!(
            git.query_selection(choose(kind, value), "Demo/App")
                .await
                .is_err()
        );
    }
    assert!(
        git.query_selection(choose("issue", "2"), "other/repo")
            .await
            .is_err()
    );
}

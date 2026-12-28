use super::*;
use hmac::{Hmac, Mac};
use sha2::Sha256;
use std::{
    io::{BufRead, BufReader, Read, Write},
    net::TcpListener,
};

fn request(mode: &str) -> CreateQuery {
    CreateQuery {
        body: "最终正文\n## 修复".into(),
        title: "测试".into(),
        target_sha: "a".repeat(40),
        repository: "org/test".into(),
        visibility: mode.into(),
        create_tag: true,
        tag: "v1".into(),
    }
}

fn proof(q: &CreateQuery, ttl: i64) -> Value {
    let mut fields = json!({"deadline":jiff::Timestamp::now().as_millisecond()+ttl,"id":"b".repeat(64),"permission":"contents:write","task":"task"});
    let mut mac = Hmac::<Sha256>::new_from_slice(&[2; 32]).unwrap();
    let data = serde_json::to_vec(&(&fields, "create_release", serde_json::to_string(q).unwrap()))
        .unwrap();
    mac.update(&data);
    fields["signature"] = json!(format!("{:x}", mac.finalize().into_bytes()));
    fields
}

#[test]
fn proof_binds_all_release_fields() {
    let q = request("draft");
    let signed = proof(&q, 30000);
    let approval = Approval::new(&"02".repeat(32)).unwrap();
    for field in [
        "body",
        "tag",
        "target_sha",
        "title",
        "visibility",
        "repository",
        "create_tag",
    ] {
        let mut other = serde_json::to_value(&q).unwrap();
        other[field] = if field == "create_tag" {
            json!(false)
        } else {
            json!("changed")
        };
        let other: CreateQuery = serde_json::from_value(other).unwrap();
        assert!(
            approval
                .consume("create_release", "contents:write", &other, &signed)
                .is_none()
        );
    }
    assert!(
        approval
            .consume("create_release", "contents:write", &q, &proof(&q, -1))
            .is_none()
    );
    assert!(
        approval
            .consume("create_release", "contents:write", &q, &signed)
            .is_some()
    );
    assert!(
        approval
            .consume("create_release", "contents:write", &q, &signed)
            .is_none()
    );
}

#[tokio::test]
async fn create_once_and_verify_remote_or_hold() {
    for case in [
        "draft",
        "prerelease",
        "published",
        "cancel",
        "conflict",
        "drift",
        "denied",
        "unknown",
        "mismatch",
        "wrong_url",
        "wrong_visibility",
        "wrong_creation",
        "wrong_tag_sha",
    ] {
        let mode = match case {
            "draft" | "prerelease" => case,
            _ => "published",
        };
        let mut q = request(mode);
        if case == "drift" {
            q.create_tag = false;
        }
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let github = GitHub::build(
            format!("http://{}", listener.local_addr().unwrap()),
            Some("mock"),
        )
        .unwrap();
        let sha = q.target_sha.clone();
        let handle = std::thread::spawn(move || {
            let draft = mode == "draft";
            let pre = mode == "prerelease";
            let mut release = json!({"id":4,"name":"测试","body":"最终正文\r\n## 修复","tag_name":"v1","target_commitish":sha,"draft":draft,"prerelease":pre,
                "published_at":(!draft).then_some("2026-01-01T00:00:00Z"),"html_url":"https://github.com/org/test/releases/tag/v1"});
            if case == "wrong_url" {
                release["html_url"] = json!("https://github.com/org/test/releases/tag/other");
            }
            let mut replies = vec![
                (
                    "GET /repos/org/test".to_string(),
                    200,
                    json!({"visibility":"public","private":false}),
                ),
                (
                    "GET /repos/org/test/releases?per_page=100&page=1".to_string(),
                    200,
                    if case == "conflict" {
                        json!([release])
                    } else {
                        json!([])
                    },
                ),
            ];
            let tag_path = "GET /repos/org/test/git/ref/tags/v1".to_string();
            if case != "conflict" {
                replies.push((
                    format!("GET /repos/org/test/commits/{sha}"),
                    200,
                    json!({"sha":sha}),
                ));
                replies.push(if case=="drift"{(tag_path.clone(),200,json!({"ref":"refs/tags/v1","object":{"type":"commit","sha":"b".repeat(40)}}))}else{(tag_path.clone(),404,json!({}))});
            }
            if !matches!(case, "cancel" | "drift" | "conflict") {
                let code = match case {
                    "denied" => 403,
                    "unknown" => 502,
                    _ => 201,
                };
                replies.push((
                    "POST /repos/org/test/releases".into(),
                    code,
                    if case == "wrong_creation" {
                        let mut wrong = release.clone();
                        wrong["tag_name"] = json!("other");
                        wrong
                    } else {
                        release.clone()
                    },
                ));
                if code == 201 {
                    let mut verified = release;
                    if case == "mismatch" {
                        verified["body"] = json!("不同");
                    }
                    if case == "wrong_visibility" {
                        verified["prerelease"] = json!(true);
                    }
                    replies.push(("GET /repos/org/test/releases/4".into(), 200, verified));
                    if !matches!(
                        case,
                        "mismatch" | "wrong_visibility" | "wrong_url" | "wrong_creation"
                    ) {
                        replies.push(if draft {
                            (tag_path, 404, json!({}))
                        } else {
                            (
                                tag_path,
                                200,
                                json!({"ref":"refs/tags/v1","object":{"type":"commit","sha":if case=="wrong_tag_sha"{"b".repeat(40)}else{sha.clone()}}}),
                            )
                        });
                    }
                }
            }
            for (path, status, data) in replies {
                let (mut stream, _) = listener.accept().unwrap();
                let mut reader = BufReader::new(&stream);
                let mut lines = reader.by_ref().lines().map(Result::unwrap);
                assert_eq!(lines.next().unwrap(), format!("{path} HTTP/1.1"));
                let headers = lines.take_while(|s| !s.is_empty()).collect::<Vec<_>>();
                if path.starts_with("POST") {
                    let len = headers
                        .iter()
                        .find_map(|s| {
                            s.to_lowercase()
                                .strip_prefix("content-length: ")?
                                .parse()
                                .ok()
                        })
                        .unwrap();
                    let mut bytes = vec![0; len];
                    reader.read_exact(&mut bytes).unwrap();
                    let posted: Value = serde_json::from_slice(&bytes).unwrap();
                    assert_eq!(
                        posted,
                        json!({"tag_name":"v1","name":"测试","body":"最终正文\n## 修复","draft":draft,"prerelease":pre,"target_commitish":sha})
                    );
                }
                // 对于 403/404 等无需读取正文的分支，客户端收到状态就可能关闭连接。
                let body = data.to_string();
                let response = format!(
                    "HTTP/1.1 {status} test\r\nConnection: close\r\nContent-Length: {}\r\n\r\n{body}",
                    body.len()
                );
                stream.write_all(response.as_bytes()).unwrap();
            }
        });
        let approval = Approval::new(&"02".repeat(32)).unwrap();
        let signed = proof(&q, 30000);
        let result = github
            .create_release(q, &approval, signed, || case == "cancel")
            .await;
        match case {
            "mismatch" | "unknown" | "wrong_creation" | "wrong_visibility" | "wrong_url"
            | "wrong_tag_sha" => assert!(result.unwrap_err().contains("不明")),
            "draft" | "published" | "prerelease" => {
                let result = result.unwrap();
                assert_eq!(result["status"], "succeeded");
                assert_eq!(result["release_id"], 4);
                assert_eq!(result["visibility"], mode);
            }
            _ => assert_eq!(result.unwrap()["status"], "failed"),
        }
        handle.join().unwrap();
    }
}

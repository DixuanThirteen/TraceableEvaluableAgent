mod generation;
#[cfg(not(feature = "custom-protocol"))]
mod requests;

use super::*;
use std::sync::Arc;
use tokio::{
    io::{AsyncBufReadExt, AsyncWriteExt, BufReader},
    net::TcpListener,
};

const KEY_A: &str = "test-only-model-alpha";
const KEY_B: &str = "test-only-model-bravo";
const A: &str = "https://a.example/v1";
const B: &str = "https://b.example/v2";

#[derive(Clone, Default)]
struct MemoryVault(Arc<Mutex<HashMap<String, String>>>);

impl Vault for MemoryVault {
    fn get(&self, target: &str) -> Result<Option<String>, String> {
        Ok(self.0.lock().unwrap().get(target).cloned())
    }
    fn put(&self, target: &str, key: &str) -> Result<(), String> {
        self.0
            .lock()
            .unwrap()
            .insert(target.to_owned(), key.to_owned());
        Ok(())
    }
    fn remove(&self, target: &str) -> Result<(), String> {
        self.0.lock().unwrap().remove(target);
        Ok(())
    }
}

struct Fixture {
    dir: PathBuf,
    vault: MemoryVault,
}

impl Fixture {
    fn new() -> Self {
        Self {
            dir: std::env::temp_dir().join(format!("traceable-models-{}", Uuid::new_v4())),
            vault: MemoryVault::default(),
        }
    }
    fn open(&self, env: Option<Snapshot>) -> Models {
        let models = Models::new(
            &self.dir,
            env.map(|config| Environment {
                config,
                origin: "process",
            }),
        );
        models.0.lock().unwrap().vault = Box::new(self.vault.clone());
        models
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.dir);
    }
}

fn draft(id: Option<Uuid>, base: &str, key: Option<&str>, model: &str, storage: &str) -> Draft {
    serde_json::from_value(json!({
        "id":id,"name":"  日常  ","apiType":"chat_completions",
        "model":model,"baseUrl":base,"apiKey":key,"thinking":"medium","storage":storage
    }))
    .unwrap()
}

fn save(models: &Models, draft: Draft) -> Result<Settings, String> {
    models.access(|store, c| store.save(c, draft))
}

#[test]
fn model_ids_must_be_printable_before_saving_or_probing() {
    let fixture = Fixture::new();
    let models = fixture.open(None);
    for model in [
        "abc\u{200b}",
        "abc\u{feff}",
        "a\u{a0}b",
        "a\u{e000}",
        &"x".repeat(257),
    ] {
        let form = || draft(None, A, Some(KEY_A), model, "session");
        assert!(save(&models, form()).is_err());
        assert!(models.for_check(Some(form())).is_err());
    }
    assert!(
        save(
            &models,
            draft(None, A, Some(KEY_A), "厂商/模型 A", "session")
        )
        .is_ok()
    );
}

#[test]
fn submissions_require_the_displayed_selection_and_revision() {
    let fixture = Fixture::new();
    let first = fixture.open(Some(Snapshot::from_parts(A, "env", KEY_A).unwrap()));
    let other = fixture.open(None);
    let env = settings(&first)["revision"].as_str().unwrap().to_owned();
    assert_eq!(first.snapshot_for(&env).unwrap().model, "env");
    let a = save(&first, draft(None, A, Some(KEY_A), "one", "local")).unwrap();
    let running = first.snapshot_for(&a.revision).unwrap();
    assert_eq!(
        first.snapshot_for(&env).err().as_deref(),
        Some("MODEL_CHANGED")
    );
    let b = save(&other, draft(None, B, Some(KEY_B), "two", "local")).unwrap();
    assert_eq!(
        first.snapshot_for(&a.revision).err().as_deref(),
        Some("MODEL_CHANGED")
    );
    assert_eq!(first.snapshot_for(&b.revision).unwrap().base_url, B);
    let edited = save(&other, draft(b.selected_id, A, Some(KEY_A), "two", "local")).unwrap();
    assert_eq!(
        first.snapshot_for(&b.revision).err().as_deref(),
        Some("MODEL_CHANGED")
    );
    assert_eq!(first.snapshot_for(&edited.revision).unwrap().base_url, A);
    let replaced = save(&other, draft(b.selected_id, A, Some(KEY_B), "two", "local")).unwrap();
    assert_ne!(edited.revision, replaced.revision);
    assert_eq!(running.model, "one");
    assert!(running.api_key == KEY_A);
}

#[test]
fn probe_resolves_environment_and_draft_without_changing_selection() {
    let fixture = Fixture::new();
    let models = fixture.open(Some(Snapshot::from_parts(B, "env", KEY_B).unwrap()));
    let id = save(&models, draft(None, A, Some(KEY_A), "model-a", "local"))
        .unwrap()
        .selected_id;
    let check = |url, key| models.for_check(Some(draft(id, url, key, "edited", "session")));
    assert!(check(B, None).is_err());
    assert!(check(A, None).unwrap().api_key == KEY_A);
    assert!(check(B, Some(KEY_B)).unwrap().api_key == KEY_B);
    assert!(models.for_check(None).unwrap().api_key == KEY_B);
    assert_eq!(models.snapshot().unwrap().model, "model-a");
}

fn settings(models: &Models) -> Value {
    models
        .access(|store, catalog| Ok(json!(store.view(catalog))))
        .unwrap()
}

#[test]
fn thinking_overrides_apply_to_one_snapshot_without_writing_to_settings() {
    let fixture = Fixture::new();
    let models = fixture.open(Some(Snapshot::from_parts(A, "env", KEY_A).unwrap()));
    let request = |choice| {
        let thinking: Option<Thinking> = serde_json::from_value(choice).unwrap();
        models
            .snapshot()
            .unwrap()
            .with_thinking(thinking)
            .unwrap()
            .into_agent_request()
    };
    assert_eq!(request(json!("low"))["thinking"], "low");
    assert_eq!(request(Value::Null)["thinking"], "default");
    save(&models, draft(None, B, Some(KEY_B), "model-b", "session")).unwrap();
    let original = settings(&models);
    for choice in ["default", "off", "low", "medium", "high", "xhigh", "ultra"] {
        let snapshot = request(json!(choice));
        assert_eq!(snapshot["thinking"], choice);
        assert!(snapshot["api_key"] == KEY_B && snapshot["base_url"] == B);
        assert_eq!(request(Value::Null)["thinking"], "medium");
    }
    assert!(serde_json::from_value::<Thinking>(json!("invalid")).is_err());
    assert_eq!(settings(&models), original);
}

#[test]
fn profile_and_override_accept_only_the_models_own_levels() {
    for (model, levels) in [
        (
            "vendor/DeepSeek-v4",
            &["default", "off", "low", "high", "max"][..],
        ),
        (
            "other",
            &["default", "off", "low", "medium", "high", "xhigh", "ultra"][..],
        ),
    ] {
        let fixture = Fixture::new();
        let models = fixture.open(Some(Snapshot::from_parts(A, model, KEY_A).unwrap()));
        for level in [
            "default", "off", "low", "medium", "high", "max", "xhigh", "ultra",
        ] {
            let mut profile = draft(None, B, Some(KEY_B), model, "local");
            let thinking = serde_json::from_value(json!(level)).unwrap();
            profile.fields.thinking = thinking;
            let request = models.snapshot().unwrap().with_thinking(Some(thinking));
            let saved = save(&models, profile);
            if levels.contains(&level) {
                saved.unwrap();
                assert_eq!(request.unwrap().into_agent_request()["thinking"], level);
                assert_eq!(
                    models.snapshot().unwrap().into_agent_request()["thinking"],
                    level
                );
            } else {
                assert!(request.is_err() && saved.is_err(), "{model} / {level}");
            }
        }
        assert_eq!(fixture.vault.0.lock().unwrap().len(), levels.len());
    }
}

#[test]
fn legacy_deepseek_medium_reads_as_high_without_rewriting_settings() {
    let fixture = Fixture::new();
    let models = fixture.open(None);
    save(&models, draft(None, A, Some(KEY_A), "other", "local")).unwrap();
    save(&models, draft(None, B, Some(KEY_B), "old-model", "local")).unwrap();
    let path = fixture.dir.join("model-profiles.json");
    let mut data: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    for profile in data["profiles"].as_array_mut().unwrap() {
        let fields = profile.as_object_mut().unwrap();
        fields.remove("capabilities");
        fields.remove("generation");
    }
    data["profiles"][1]["model"] = json!("deepseek-flash");
    let legacy = data.to_string();
    fs::write(&path, &legacy).unwrap();
    let view = settings(&models);
    assert_eq!(view["profiles"][0]["thinking"], "medium");
    assert_eq!(view["profiles"][1]["thinking"], "high");
    assert_eq!(
        view["profiles"][1]["capabilities"]["levels"],
        json!(["low", "high", "max"])
    );
    assert_eq!(view["profiles"][1]["generation"], json!({}));
    assert_eq!(
        models.snapshot().unwrap().into_agent_request()["thinking"],
        "high"
    );
    assert_eq!(fs::read_to_string(path).unwrap(), legacy);
}

#[test]
fn round_trip_switch_clear_and_delete_preserve_task_snapshots() {
    let fixture = Fixture::new();
    let env = || Some(Snapshot::from_parts("https://env.example", "env", "test-only-env").unwrap());
    let models = fixture.open(env());
    assert_eq!(settings(&models)["source"], "environment");
    assert_eq!(settings(&models)["environment"]["origin"], "process");
    let id = save(&models, draft(None, A, Some(KEY_A), "model-a", "local"))
        .unwrap()
        .selected_id
        .unwrap();
    let first = models.snapshot().unwrap();
    let id2 = save(&models, draft(None, B, Some(KEY_B), "model-b", "session"))
        .unwrap()
        .selected_id
        .unwrap();
    let second = models.snapshot().unwrap();
    let view = settings(&models);
    assert_eq!(view["profiles"][0]["name"], "日常");
    assert_eq!(view["profiles"][1]["hasKey"], true);
    assert_eq!(view["selectedId"], json!(id2));
    assert_eq!(view["source"], "profile");
    assert!(!view.to_string().contains("credential"));
    for text in [
        view.to_string(),
        fs::read_to_string(fixture.dir.join("model-profiles.json")).unwrap(),
    ] {
        assert!(!text.contains("test-only-") && !text.contains("apiKey"));
    }
    models.access(|s, c| s.select(c, Some(id))).unwrap();
    assert_eq!(models.snapshot().unwrap().model, "model-a");
    drop(models);
    let reopened = fixture.open(env());
    let view = settings(&reopened);
    assert_eq!(view["profiles"][1]["hasKey"], false);
    assert_eq!(view["profiles"][0]["hasKey"], true);
    assert!(reopened.access(|s, c| s.select(c, Some(id2))).is_err());
    reopened.access(|s, c| s.remove(c, id, false)).unwrap();
    assert!(reopened.snapshot().is_err());
    assert_eq!(settings(&reopened)["source"], "missing");
    assert!(fixture.vault.0.lock().unwrap().is_empty());
    reopened.access(|s, c| s.remove(c, id, true)).unwrap();
    assert_eq!(reopened.snapshot().unwrap().model, "env");
    // 两个已提交任务的快照在切换、清除、删除后仍保持独立。
    assert!(first.api_key == KEY_A && first.base_url == A && first.model == "model-a");
    assert!(second.api_key == KEY_B && second.base_url == B && second.model == "model-b");
    assert_eq!(first.into_agent_request()["thinking"], "medium");
}

#[test]
fn edits_and_model_discovery_require_rebinding_the_whole_destination() {
    let fixture = Fixture::new();
    let models = fixture.open(None);
    assert_eq!(settings(&models)["source"], "missing");
    assert!(models.snapshot().is_err());
    let id = save(&models, draft(None, A, Some(KEY_A), "a", "local"))
        .unwrap()
        .selected_id;
    for base in [B, "https://a.example/v2", "https://a.example:8443/v1"] {
        let edit = draft(id, base, None, "test", "local");
        assert!(models.access(|s, c| s.bind(&c, &edit)).is_err());
        assert!(save(&models, edit).is_err());
    }
    save(
        &models,
        draft(id, "https://A.example:443/v1/", None, "new", "local"),
    )
    .unwrap();
    assert!(models.snapshot().unwrap().api_key == KEY_A);
    assert_eq!(models.snapshot().unwrap().model, "new");
    save(&models, draft(id, B, Some(KEY_B), "b", "local")).unwrap();
    assert!(models.snapshot().unwrap().api_key == KEY_B);
    let keys = fixture.vault.0.lock().unwrap();
    assert_eq!(keys.len(), 1);
    assert!(keys.values().all(|key| key == KEY_B));
    drop(keys);
    save(&models, draft(id, B, None, "b", "session")).unwrap();
    assert!(fixture.vault.0.lock().unwrap().is_empty());
    assert!(models.snapshot().unwrap().api_key == KEY_B);
    assert!(fixture.open(None).snapshot().is_err());
    models
        .access(|s, c| s.remove(c, id.unwrap(), false))
        .unwrap();
    assert!(models.snapshot().is_err());
}

#[test]
fn tampering_with_the_file_cannot_redirect_a_saved_key() {
    let fixture = Fixture::new();
    let models = fixture.open(None);
    save(&models, draft(None, A, Some(KEY_A), "a", "local")).unwrap();
    let path = fixture.dir.join("model-profiles.json");
    let original = fs::read_to_string(&path).unwrap();
    fs::write(&path, original.replace(A, B)).unwrap();
    assert!(models.snapshot().is_err());
    assert_eq!(settings(&models)["source"], "missing");
    fs::write(&path, b"{").unwrap();
    assert!(models.snapshot().is_err());
    assert!(save(&models, draft(None, B, Some(KEY_B), "b", "local")).is_err());
    assert!(fs::read_to_string(&path).unwrap() == "{");
}

#[test]
fn rejects_invalid_input_and_rolls_back_new_credentials_on_write_failure() {
    let fixture = Fixture::new();
    let models = fixture.open(None);
    for url in [
        "",
        "http://example.org",
        "ftp://example.org",
        "https:///bad",
        "https://a:0",
        "https://bad@host",
        "https://@host",
        "https://a?key=123",
        "https://x/#secret",
        "https://a\\b",
        "https://a b",
        "http://localhost.evil.com",
    ] {
        assert!(normalize(url).is_err(), "{url}");
    }
    for url in [
        "http://127.0.0.1:8080/v1",
        "http://[::1]:8000",
        "http://localhost",
    ] {
        assert_eq!(normalize(url).unwrap(), url);
    }
    let mut empty_name = draft(None, A, Some(KEY_A), "abc", "local");
    empty_name.fields.name.clear();
    for bad in [
        empty_name,
        draft(None, A, None, "a", "local"),
        draft(None, A, Some(KEY_A), " ", "local"),
        draft(None, A, Some("bad key"), "a", "local"),
        draft(None, A, Some(KEY_A), KEY_A, "local"),
    ] {
        assert!(save(&models, bad).is_err());
    }
    let id = save(&models, draft(None, A, Some(KEY_A), "a", "local"))
        .unwrap()
        .selected_id;
    fs::create_dir(fixture.dir.join("model-profiles.tmp")).unwrap();
    assert!(save(&models, draft(id, B, Some(KEY_B), "b", "local")).is_err());
    for delete in [false, true] {
        assert!(
            models
                .access(|s, c| s.remove(c, id.unwrap(), delete))
                .is_err()
        );
    }
    assert!(models.snapshot().unwrap().api_key == KEY_A);
    assert_eq!(fixture.vault.0.lock().unwrap().len(), 1);
}

#[test]
fn vault_failure_restores_the_previous_selection_and_reports_inaccessible_keys() {
    struct LockedVault;
    impl Vault for LockedVault {
        fn get(&self, _: &str) -> Result<Option<String>, String> {
            Err("无法读取本机密钥".into())
        }
        fn put(&self, _: &str, _: &str) -> Result<(), String> {
            Err("无法写入本机密钥".into())
        }
        fn remove(&self, _: &str) -> Result<(), String> {
            Err("无法删除本机密钥".into())
        }
    }
    let fixture = Fixture::new();
    let models = fixture.open(None);
    let id = save(&models, draft(None, A, Some(KEY_A), "a", "local"))
        .unwrap()
        .selected_id
        .unwrap();
    let previous = settings(&models);
    models.0.lock().unwrap().vault = Box::new(LockedVault);
    assert_eq!(
        settings(&models)["profiles"][0]["keyError"],
        "无法读取本机密钥"
    );
    assert!(save(&models, draft(Some(id), B, Some(KEY_B), "b", "local")).is_err());
    assert!(save(&models, draft(Some(id), B, Some(KEY_B), "b", "session")).is_err());
    assert!(models.0.lock().unwrap().session.is_empty());
    for delete in [true, false] {
        assert!(models.access(|s, c| s.remove(c, id, delete)).is_err());
    }
    let restored = fixture.open(None);
    assert_eq!(settings(&restored), previous);
    assert!(restored.snapshot().unwrap().api_key == KEY_A);
}

#[tokio::test]
async fn discovery_only_returns_ids_and_rejects_redirects_and_private_errors() {
    for status in [200, 307, 401] {
        let local = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let base_url = format!("http://{}/v1", local.local_addr().unwrap());
        let server = async {
            let (socket, _) = local.accept().await.unwrap();
            let mut reader = BufReader::new(socket);
            let mut line = String::new();
            reader.read_line(&mut line).await.unwrap();
            assert!(line.starts_with("GET /v1/models "));
            let mut authorized = false;
            loop {
                line.clear();
                assert!(reader.read_line(&mut line).await.unwrap() > 0);
                if line == "\r\n" {
                    break;
                }
                if line.to_lowercase().starts_with("authorization:") {
                    authorized = line.trim_end().ends_with(&format!("Bearer {KEY_A}"));
                }
            }
            assert!(authorized);
            let body =
                json!({"data":[{"id":"b"},{"id":"a"},{"id":"b"},{"id":KEY_A}],"secret":KEY_A});
            let reply = format!(
                "HTTP/1.1 {status} Test\r\nLocation: {base_url}/different\r\nConnection: close\r\n\r\n{body}"
            );
            reader.get_mut().write_all(reply.as_bytes()).await.unwrap();
        };
        let (result, ()) = tokio::join!(endpoint::list_ids(&base_url, KEY_A), server);
        if status == 200 {
            assert_eq!(result.unwrap(), ["a", "b"]);
        } else {
            let error = result.unwrap_err();
            assert!(error.contains(&status.to_string()) && !error.contains(KEY_A));
        }
    }
}

use super::*;

fn profile(model: &str, thinking: Thinking, generation: Value) -> Draft {
    let mut draft = draft(None, A, Some(KEY_A), model, "local");
    draft.fields.thinking = thinking;
    draft.fields.generation = serde_json::from_value(generation).unwrap();
    draft
}

#[test]
fn saved_limits_apply_to_overrides_and_tools_after_restart() {
    let fixture = Fixture::new();
    let capabilities = json!({
        "levels":["low", "high"], "canDisable":false,
        "tools":"defaultOnly", "sampling":false
    });
    let mut draft = profile(
        "other",
        Thinking::High,
        json!({"timeoutSeconds":300,"topP":null}),
    );
    draft.fields.capabilities = serde_json::from_value(capabilities.clone()).unwrap();
    save(&fixture.open(None), draft).unwrap();
    let reopened = fixture.open(None);
    let view = settings(&reopened);
    assert_eq!(view["profiles"][0]["capabilities"], capabilities);
    assert_eq!(
        view["profiles"][0]["generation"],
        json!({"timeoutSeconds":300})
    );
    let config = reopened.snapshot().unwrap();
    assert_eq!(config.timeout_seconds(), 300);
    assert!(config.check_tools().unwrap_err().contains("默认"));
    assert!(config.clone().with_thinking(Some(Thinking::Off)).is_err());
    assert!(
        config
            .clone()
            .with_thinking(Some(Thinking::Medium))
            .is_err()
    );
    let default = config.with_thinking(Some(Thinking::Default)).unwrap();
    default.check_tools().unwrap();
    assert_eq!(default.into_agent_request()["capabilities"], capabilities);

    let mut limited = profile("chat", Thinking::Default, json!({}));
    limited.fields.capabilities = serde_json::from_value(json!({
        "levels":[], "canDisable":false, "tools":"unsupported", "sampling":false,
    }))
    .unwrap();
    save(&reopened, limited).unwrap();
    let config = reopened.snapshot().unwrap();
    assert!(config.check_tools().unwrap_err().contains("不支持工具"));
    assert!(config.with_thinking(Some(Thinking::Low)).is_err());
}

#[test]
fn invalid_capabilities_and_parameters_are_rejected_before_persisting_credentials() {
    let fixture = Fixture::new();
    let models = fixture.open(None);
    for levels in [
        json!(["medium", "medium"]),
        json!(["default"]),
        json!(["off"]),
        json!(["max"]),
        json!([]),
    ] {
        let mut draft = profile("model", Thinking::Medium, json!({}));
        draft.fields.capabilities = serde_json::from_value(json!({
            "levels":levels,"canDisable":true,"tools":"supported","sampling":true
        }))
        .unwrap();
        assert!(save(&models, draft).is_err());
    }
    for generation in [
        json!({"timeoutSeconds":0}),
        json!({"timeoutSeconds":301}),
        json!({"maxTokens":0}),
        json!({"maxTokens":131073}),
        json!({"topP":1.1}),
        json!({"topP":-0.5}),
        json!({"temperature":-0.1}),
        json!({"temperature":2.1}),
        json!({"contextLength":1023}),
        json!({"contextLength":2000001}),
        json!({"maxTokens":1024,"contextLength":1024}),
    ] {
        assert!(save(&models, profile("other", Thinking::Default, generation)).is_err());
    }
    for malformed in [
        json!({"maxTokens":2.5}),
        json!({"temperature":true}),
        json!({"unexpected":1}),
    ] {
        assert!(serde_json::from_value::<Generation>(malformed).is_err());
    }
    let mut unsupported = profile("other", Thinking::Default, json!({"topP":0}));
    unsupported.fields.capabilities = serde_json::from_value(json!({
        "levels":[], "canDisable":false, "tools":"supported", "sampling":false
    }))
    .unwrap();
    assert!(save(&models, unsupported).is_err());
    assert!(fixture.vault.0.lock().unwrap().is_empty());
    assert!(settings(&models)["profiles"].as_array().unwrap().is_empty());
}

#[test]
fn deepseek_sampling_depends_on_variant_and_the_current_thinking_mode() {
    let fixture = Fixture::new();
    let models = fixture.open(None);
    let flash = "vendor/DeepSeek-FLASH";
    let pro = "deepseek-v4-pro";
    for (model, mode, params) in [
        (flash, Thinking::High, json!({"topP":0.94})),
        (flash, Thinking::Default, json!({"temperature":0.1})),
        (flash, Thinking::Off, json!({"topP":1})),
        (pro, Thinking::Low, json!({"temperature":0})),
        (pro, Thinking::High, json!({"topP":0.99})),
    ] {
        assert!(save(&models, profile(model, mode, params)).is_err());
    }
    save(&models, profile(flash, Thinking::Max, json!({"topP":0.95}))).unwrap();
    assert!(
        models
            .snapshot()
            .unwrap()
            .with_thinking(Some(Thinking::Off))
            .is_err()
    );
    save(
        &models,
        profile(pro, Thinking::Off, json!({"temperature":0,"topP":0.5})),
    )
    .unwrap();
    assert!(
        models
            .snapshot()
            .unwrap()
            .with_thinking(Some(Thinking::High))
            .is_err()
    );
}

#[test]
fn frozen_experiment_keeps_all_settings_during_parallel_chat_and_profile_edits() {
    let fixture = Fixture::new();
    let models = fixture.open(None);
    let generation = json!({
        "timeoutSeconds":1,"temperature":2.0,"topP":0.0,"maxTokens":131072,"contextLength":2000000
    });
    let id = save(
        &models,
        profile("fixed", Thinking::Medium, generation.clone()),
    )
    .unwrap()
    .selected_id;
    let frozen = models.snapshot().unwrap();
    std::thread::scope(|scope| {
        let chat = scope.spawn(|| {
            let snapshot = models
                .snapshot()
                .unwrap()
                .with_thinking(Some(Thinking::Ultra))
                .unwrap();
            assert_eq!(snapshot.into_agent_request()["thinking"], "ultra");
            save(&models, draft(id, B, Some(KEY_B), "changed", "local")).unwrap();
        });
        let request = frozen.clone().into_agent_request();
        chat.join().unwrap();
        assert!(request == frozen.into_agent_request());
        assert!(request["model"] == "fixed" && request["api_key"] == KEY_A);
        assert_eq!(request["generation"], generation);
        assert_eq!(request["thinking"], "medium");
        assert_eq!(models.snapshot().unwrap().model, "changed");
    });
}

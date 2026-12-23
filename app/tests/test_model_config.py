"""验证显式配置和开发环境是两个独立来源，任务一经提交就不再跟随配置变化。"""

from dataclasses import FrozenInstanceError

import pytest

from traceable_agent.experiment import Experiment
from traceable_agent.history import History
from traceable_agent.model_config import ModelConfigError, resolve_model_config

PROFILE = {
    "api_type": "chat_completions",
    "api_key": "session-test-credential",
    "base_url": "https://service.example/v1",
    "model": "test-model",
    "thinking": "low",
}


@pytest.fixture
def environment(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "development-test-credential")
    monkeypatch.setenv("LLM_BASE_URL", "https://other.example/v2")
    monkeypatch.setenv("LLM_MODEL", "dev-model")


def test_model_id_printability_matches_desktop():
    for model in ["abc\u200b", "abc\ufeff", "a\u00a0b", "a\ue000", "x" * 257]:
        with pytest.raises(ModelConfigError):
            resolve_model_config({"model_config": {**PROFILE, "model": model}})
    valid = {**PROFILE, "model": "厂商/模型 A"}
    assert resolve_model_config({"model_config": valid}).model == valid["model"]


@pytest.mark.parametrize("field", list(PROFILE))
def test_partial_explicit_config_never_uses_environment(environment, field):
    values = PROFILE.copy()
    values.pop(field)
    for invalid in (None, values, {**values, field: "  "}):
        with pytest.raises(ModelConfigError) as error:
            resolve_model_config({"model_config": invalid})
        assert PROFILE["api_key"] not in str(error.value)


def test_immutable_snapshot_without_plaintext_in_repr_or_request(
    environment, monkeypatch
):
    values = PROFILE.copy()
    config = resolve_model_config({"model_config": values})
    fallback = resolve_model_config({})
    values.update(api_key="new", model="new")
    monkeypatch.delenv("LLM_API_KEY")
    with pytest.raises(ModelConfigError):
        resolve_model_config({})
    assert fallback.api_key == "development-test-credential"
    assert fallback.parameters() == {"model": "dev-model"}
    assert config.parameters() == {"model": "test-model", "reasoning_effort": "low"}
    assert config.api_key == PROFILE["api_key"]
    assert config.api_key not in repr(config)
    with pytest.raises(FrozenInstanceError):
        config.model = "other"


@pytest.mark.parametrize(
    "model,levels",
    [
        ("provider/DeepSeek-Flash", ("low", "high", "max")),
        ("other-model", ("low", "medium", "high", "xhigh", "ultra")),
    ],
)
def test_thinking_levels_follow_model_id(model, levels):
    def resolve(level):
        return resolve_model_config(
            {"model_config": {**PROFILE, "model": model, "thinking": level}}
        )

    assert resolve("default").parameters() == {"model": model}
    for level in levels:
        assert resolve(level).parameters() == {
            "model": model,
            "reasoning_effort": level,
        }
    for level in {"low", "medium", "high", "max", "xhigh", "ultra"} - set(levels):
        with pytest.raises(ModelConfigError):
            resolve(level)


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "file:///bad",
        "http://example.com",
        "http://localhost.evil",
        "http://127.0.0.1:0",
        "https://[::",
        "https://u:p@example.com",
        "https://@x",
        "https://bad|host",
        "https://x#fragment",
        "https://x?",
        "https://x?token=secret",
        "https://x\\path",
        "https://x/path with spaces",
        "https://x/\tpath",
        "https://x:65536",
        "https://x/" + PROFILE["api_key"],
    ],
)
def test_rejects_unsafe_service_addresses(value):
    with pytest.raises(ModelConfigError):
        resolve_model_config({"model_config": {**PROFILE, "base_url": value}})


@pytest.mark.parametrize(
    "address",
    ["http://localhost:8000", "http://127.0.0.2", "http://[::1]", "https://x/v1"],
)
def test_accepts_https_and_local_http(address):
    config = resolve_model_config(
        {"model_config": {**PROFILE, "base_url": address + "/"}}
    )
    assert config.base_url == address


@pytest.mark.parametrize(
    "changes",
    [
        {"api_key": "fake key"},
        {"api_key": "test\nsecret"},
        {"api_key": "密钥"},
        {"api_key": "a" * 2561},
        {"api_type": "other"},
        {"thinking": "unknown"},
        {"thinking": ["high"]},
        {"model": PROFILE["api_key"]},
        {"model": "m" * 257},
    ],
)
def test_rejects_invalid_profile_fields(changes):
    with pytest.raises(ModelConfigError):
        resolve_model_config({"model_config": {**PROFILE, **changes}})


def test_concurrent_tasks_use_their_own_redaction_key(
    tmp_path, environment, monkeypatch
):
    path = tmp_path / "history.db"
    with History(path) as history:
        first = history.start("owner/repo", "PR #1", secret=PROFILE["api_key"])
        second = history.start("owner/repo", "PR #2")
        monkeypatch.delenv("LLM_API_KEY")
        for task_id, key in [
            (second, "development-test-credential"),
            (first, PROFILE["api_key"]),
        ]:
            history.event(task_id, "model_reply", {"content": key}, 1)
            history.finish(task_id, "succeeded", key, 2)
            task = history.get(task_id)
            assert task["events"][0]["payload"]["content"] == "[REDACTED]"
            assert task["detail"] == "[REDACTED]"
    assert b"test-credential" not in path.read_bytes()


def configured(**overrides):
    return resolve_model_config({"model_config": {**PROFILE, **overrides}})


def test_generation_options_and_adapter_off_mapping():
    options = {
        "maxTokens": 100,
        "temperature": 0,
        "topP": 0.8,
        "timeoutSeconds": 120,
        "contextLength": 2048,
    }
    config = configured(thinking="off", generation=options)
    assert config.parameters() == {
        "model": PROFILE["model"],
        "reasoning_effort": "none",
        "max_tokens": 100,
        "temperature": 0,
        "top_p": 0.8,
    }
    assert config.metadata() == {
        "model": PROFILE["model"],
        "thinking": "off",
        **options,
    }
    assert configured(model="DeepSeek-Flash", thinking="off").parameters() == {
        "model": "DeepSeek-Flash",
        "extra_body": {"thinking": {"type": "disabled"}},
    }
    assert configured(
        thinking="default", generation={"maxTokens": None}
    ).parameters() == {"model": PROFILE["model"]}
    assert (
        configured(model="DeepSeek-Flash", generation={"topP": 0.95}).parameters()[
            "top_p"
        ]
        == 0.95
    )
    assert (
        configured(
            model="DeepSeek-V4-Pro", thinking="off", generation={"topP": 0.4}
        ).parameters()["top_p"]
        == 0.4
    )


@pytest.mark.parametrize(
    "generation",
    [
        [],
        {"timeoutSeconds": True},
        {"timeoutSeconds": 0},
        {"timeoutSeconds": 301},
        {"maxTokens": -1},
        {"maxTokens": 131073},
        {"contextLength": 1023},
        {"contextLength": 2000001},
        {"contextLength": 1024, "maxTokens": 1024},
        {"maxTokens": 0.2},
        {"temperature": -0.1},
        {"temperature": 2.1},
        {"topP": False},
        {"topP": 1.01},
        {"temperature": float("nan")},
        {"topP": float("inf")},
    ],
)
def test_invalid_generation_values_fail_closed(generation):
    with pytest.raises(ModelConfigError):
        configured(generation=generation)


@pytest.mark.parametrize(
    "overrides",
    [
        {"capabilities": {"levels": ["high"]}},
        {"capabilities": {"levels": ["low", "low"]}},
        {"capabilities": {"levels": ["max"]}},
        {"capabilities": {"levels": ["off"]}},
        {"capabilities": {"levels": [[]]}},
        {"capabilities": {"tools": "sometimes"}},
        {"thinking": "off", "capabilities": {"canDisable": False}},
        {"capabilities": {"sampling": False}, "generation": {"temperature": 0}},
        {"model": "deepseek-flash", "generation": {"temperature": 1}},
        {"model": "deepseek-flash", "generation": {"topP": 0.94}},
        {"model": "deepseek-flash", "thinking": "off", "generation": {"topP": 1}},
        {"model": "DeepSeek-V4-Pro", "generation": {"topP": 1}},
    ],
)
def test_profile_cannot_bypass_model_capabilities(overrides):
    with pytest.raises(ModelConfigError):
        configured(**overrides)


def test_default_only_profiles_and_tool_preflight():
    caps = {"levels": [], "canDisable": False, "tools": "defaultOnly"}
    configured(thinking="default", capabilities=caps).validate_tools()
    for tools in ("unsupported", "defaultOnly"):
        config = configured(capabilities={"tools": tools})
        with pytest.raises(ModelConfigError, match="工具"):
            config.validate_tools()


def test_context_budget_prunes_only_whole_turns_and_reserves_output():
    config = configured(generation={"contextLength": 1024, "maxTokens": 250})
    messages = [
        {"role": "system", "content": "规则"},
        {"role": "user", "content": "早期问题"},
        {"role": "assistant", "content": "旧" * 350},
        {"role": "user", "content": "上一轮"},
        {"role": "assistant", "content": "上一轮答案"},
        {"role": "user", "content": "当前问题"},
    ]
    assert config.fit_messages(messages) == messages[:1] + messages[-3:]
    assert len(messages) == 6
    assert configured().fit_messages(messages) == messages
    for payload, tools in [
        (messages, [{"type": "function", "description": "x" * 900}]),
        (
            messages
            + [
                {"role": "assistant", "tool_calls": [{"id": "a"}]},
                {"role": "tool", "content": "x" * 900},
            ],
            [],
        ),
        ([{"role": "user", "content": "x" * 800}], None),
    ]:
        with pytest.raises(ModelConfigError, match="上下文"):
            config.fit_messages(payload, tools)


def test_frozen_experiment_ignores_edits_and_chat_overrides(
    tmp_path, monkeypatch, environment
):
    import asyncio

    source = {
        "model_config": {
            **PROFILE,
            "capabilities": {"levels": ["low", "high"]},
            "generation": {"temperature": 0.2, "maxTokens": 250},
        }
    }
    batch = Experiment.freeze(source)
    snapshots = []
    results = []

    async def query(history, repo, question, *, config, experiment):
        assert experiment is True
        snapshots.append(config)
        source["model_config"]["thinking"] = "high"
        source["model_config"]["generation"]["temperature"] = 1
        if len(snapshots) == 1:
            source["model_config"]["capabilities"]["levels"].remove("low")
        monkeypatch.setenv("LLM_MODEL", "other")
        assert resolve_model_config(source).thinking == "high"
        return {"status": "succeeded", "question": question}

    monkeypatch.setattr("traceable_agent.experiment.run_query", query)
    with History(tmp_path / "test.sqlite3") as history:
        assert asyncio.run(
            batch.run(
                history,
                "owner/repo",
                ["PR #1 改动", "PR #2 改动"],
                on_result=results.append,
            )
        )
    assert len(results) == len(snapshots) == 2
    assert snapshots[0] is snapshots[1] is batch.config
    assert snapshots[1].thinking == "low" and snapshots[1].temperature == 0.2
    assert snapshots[1].capabilities.levels == ("low", "high")
    assert PROFILE["api_key"] not in repr(batch)

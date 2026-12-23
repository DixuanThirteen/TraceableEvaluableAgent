"""只使用合成凭据与本地 HTTP 服务。"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from traceable_agent import probe
from traceable_agent.model_config import resolve_model_config


@pytest.mark.parametrize(
    "status,code,tools,expected",
    [
        (401, "", False, "auth"),
        (403, "", False, "auth"),
        (429, "", False, "rate"),
        (408, "", False, "timeout"),
        (504, "", True, "timeout"),
        (404, "", False, "address"),
        (307, "", False, "address"),
        (404, "model_not_found", False, "model"),
        (400, "invalid_model", False, "model"),
        (422, "", False, "parameters"),
        (400, "", True, "unsupported"),
        (500, "", True, "service"),
        (402, "", True, "balance"),
    ],
)
def test_probe_error_codes(status, code, tools, expected):
    assert probe._http_error(status, code, tools) == expected


def test_model_error_without_vendor_code_is_distinct_from_missing_route():
    text = "The model 'abc' does not exist or you do not have access to it."
    assert probe._http_error(404, None, False, text) == "model"
    assert probe._http_error(404, None, False, "Unknown model: abc") == "model"
    assert probe._http_error(404, None, False, "Route does not exist") == "address"
    assert probe._http_error(404, None, False, "Model Not Exist: secret") == "model"
    assert probe._http_error(404, None, False, "unknown route") == "address"


def config():
    return resolve_model_config(
        {
            "model_config": {
                "base_url": "http://127.0.0.1:1/v1",
                "api_type": "chat_completions",
                "model": "deepseek-flash",
                "api_key": "secret-test",
                "thinking": "off",
                "generation": {"maxTokens": 200},
            }
        }
    )


@pytest.mark.parametrize(
    "name,args,expected",
    [
        ("connection_ping", '{"number":7}', "ok"),
        ("connection_ping", '{"number":0}', "unsupported"),
        ("connection_ping", "{}", "unsupported"),
        ("connection_ping", "broken", "unsupported"),
        ("get_pr_overview", '{"number":7}', "unsupported"),
    ],
)
def test_checks_only_the_ephemeral_function(monkeypatch, name, args, expected):
    def reply(**values):
        return SimpleNamespace(
            choices=[
                SimpleNamespace(finish_reason="stop", message=SimpleNamespace(**values))
            ]
        )

    call = SimpleNamespace(
        id="c", type="function", function=SimpleNamespace(name=name, arguments=args)
    )
    create = AsyncMock(side_effect=[reply(content="OK"), reply(tool_calls=[call])])
    client = AsyncMock()
    client.__aenter__.return_value.chat.completions.create = create
    monkeypatch.setattr(probe, "model_client", lambda cfg: client)
    result = asyncio.run(probe.check_model(config()))
    assert result == {"service": "ok", "reply": "ok", "tools": expected}
    first, second = [call.kwargs for call in create.await_args_list]
    assert "tools" not in first
    assert first["extra_body"] == {"thinking": {"type": "disabled"}}
    assert first["max_tokens"] == 200
    assert [t["function"]["name"] for t in second["tools"]] == ["connection_ping"]
    assert "secret-test" not in json.dumps([result, first, second])


def test_unreachable_service_skips_second_call(monkeypatch):
    client = AsyncMock()
    create = AsyncMock(side_effect=TimeoutError("secret-test"))
    client.__aenter__.return_value.chat.completions.create = create
    monkeypatch.setattr(probe, "model_client", lambda cfg: client)
    assert asyncio.run(probe.check_model(config())) == {
        "service": "timeout",
        "reply": "pending",
        "tools": "pending",
    }
    create.assert_awaited_once()

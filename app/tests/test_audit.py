"""v0.3.2 只读复算。预期来自计数端和独立费率表。"""

import json
from copy import deepcopy
from decimal import Decimal
from pathlib import Path

import pytest
from test_graph import END, JOB, OTHER, OVERVIEW, SECOND, events, first, model, proposal
from test_local_data import manage
from test_resume import choose, resume, start
from test_resume import github as github  # noqa: PLC0414
from test_resume import history as history  # noqa: PLC0414

from traceable_agent import agent, audit, evidence, observation
from traceable_agent.catalog import QueryError
from traceable_agent.history import History

R1, R2, R3 = "get_pr_overview", "list_pr_files", "list_pr_comments"
NAMES = [R1, R2, R3]


def test_s2_replay(history, github, monkeypatch, tmp_path):
    monkeypatch.setattr(evidence, "THRESHOLD", 64)
    t, mock = choose(history, github, monkeypatch)
    github[0](OTHER)
    github[0]({"jobs": [dict(JOB, run_id=SECOND)]})
    r = resume(history, t, number=SECOND)
    result = audit.report(r)
    assert result["dispatches"] == result["attempts"] == 3
    assert result["remaining"] == 5
    assert result["usage"]["requests"] == mock.await_count == 4
    assert result["http"] == len(github[1]) == 4
    assert result["http_coverage"] == [3, 3]
    assert result["connections"] == 2 and result["wait_ms"] >= 0
    assert result["ranking_status"] == "missing"
    assert result == audit.report(audit.read(history.path, r["id"]))
    packet = audit.package(r)
    raw = packet["record"]
    assert "messages" not in str(packet) and "synthetic-secret" not in str(packet)
    rows = raw["trace"]["events"]
    rows.reverse()
    rows.append(rows[1])
    assert audit.report(raw) == result
    packet["sha256"] = audit.digest(raw)
    path = tmp_path / "packet.json"
    path.write_text(json.dumps(packet))
    assert audit.replay(path) == result
    for change in (
        {"task_id": "other"},
        {"parent": "missing"},
        {"parent": rows[0]["id"]},
        {"prev": None},
        {"seq": 2},
    ):
        broken = deepcopy(raw)
        broken["trace"]["events"][0].update(change)
        with pytest.raises(ValueError):
            audit.report(broken)
    rows.pop()
    rows.pop(2)
    with pytest.raises(ValueError):
        audit.report(raw)
    path.write_text(json.dumps(packet))
    with pytest.raises(ValueError):
        audit.replay(path)
    moved = Path(manage(history, "export")["path"]).replace(tmp_path / "moved.sqlite")
    with History(tmp_path / "destination.sqlite") as dest:
        assert manage(dest, "import", source=str(moved), policy="skip")["tasks"] == 1
        assert audit.report(dest.get(r["id"])) == result


@pytest.mark.parametrize(
    ("ranking", "status"),
    [
        ([R1], "reported"),
        ([R1, R2], "reported"),
        ([R1, R1], "duplicate"),
        ([R2, R1], "mismatch"),
        ([R1, "bad"], "invalid"),
        ([*NAMES, R1], "invalid"),
        ([], "invalid"),
    ],
)
def test_no_rank_inference(ranking, status):
    pair = (
        proposal(R1, pr_number=77, tool_ranking=ranking)["tool_calls"]
        + proposal(R2, pr_number=42)["tool_calls"]
    )
    data = observation.decisions(pair, NAMES)
    assert data["ranking_status"] == status
    assert data["proposed_parameters"] == [{"pr_number": 77}, {"pr_number": 42}]
    assert observation.decisions(pair, NAMES)["ranking"] is None
    assert observation.decisions([], NAMES)["ranking_status"] == "not_selected"


def test_first_choice(history, github, monkeypatch):
    github[0]([])
    github[0](OVERVIEW)
    model(
        monkeypatch, proposal(R2, pr_number=42, tool_ranking=[R2, R1, R3]), first(), END
    )
    r = start(history, "PR #42 · 列出文件和概况")
    assert r["status"] == "succeeded", r["detail"]
    raw = events(r, "model_request")[0]
    assert raw["candidates"] == NAMES
    rank = r["audit"]["ranking"]
    assert rank[0] != R1 and R1 in rank
    assert [e["tool"] for e in events(r, "tool_request")] == [R2, R1]
    model(monkeypatch, proposal(R1, pr_number=77, tool_ranking=[R1]))
    wrong = start(history)
    assert wrong["audit"]["dispatches"] == 0
    assert wrong["audit"]["ranking"] == [R1]
    assert events(wrong, "proposal")[0]["proposed_parameters"] == [{"pr_number": 77}]


@pytest.mark.parametrize("failure", [503, 400])
def test_request_retry(history, github, monkeypatch, failure):
    pair = first()
    pair["tool_calls"] += proposal(R2, pr_number=42)["tool_calls"]
    received = []

    async def answer(client, request, call):
        received.append(deepcopy(request))
        if len(received) == 1:
            call.update(http_status=failure, unsupported_ranking=failure == 400)
            raise QueryError("fixture")
        return pair if len(received) == 2 else END

    # 队列夹具按到达顺序出队。显式同步 HTTP 请求，结果乱序另测。
    import asyncio

    ready = asyncio.Event()
    original = agent.call_tool

    async def ordered(session, name, *args, **kwargs):
        if name == R2:
            await asyncio.wait_for(ready.wait(), 5)
        result = await original(session, name, *args, **kwargs)
        ready.set()
        return result

    monkeypatch.setattr(agent, "call_tool", ordered)
    monkeypatch.setattr(agent, "complete", answer)
    github[0](OVERVIEW)
    github[0]([])
    r = start(history, "PR #42 · 概况和文件")
    assert r["status"] == "succeeded", r["detail"]
    assert len(received) == 3
    calls = r["execution"]["calls"]
    assert calls[1]["retry_of"] == calls[0]["request_id"]
    assert calls[0]["status"] == "failed"
    assert {e["request_id"] for e in events(r, "validation")} == {
        calls[1]["request_id"]
    }
    assert len({e["parent"] for e in events(r, "validation")}) == 1
    calls.append(calls[1])
    data = audit.report(r)
    assert data["usage"]["requests"] == 3 and data["dispatches"] == 2
    assert data["ranking_status"] == ("unsupported" if failure == 400 else "missing")


def test_prices():
    a = {
        "model": "test",
        "request_id": "a",
        "purpose": "ranking",
        "promptTokens": 100,
        "completionTokens": 20,
        "cachedTokens": 0,
    }
    b = {
        **a,
        "request_id": "b",
        "purpose": "decision",
        "promptTokens": 1200,
        "completionTokens": 200,
        "totalTokens": 1400,
        "cachedTokens": 400,
        "reasoningTokens": 50,
    }
    c = {"model": "test", "request_id": "c", "status": "timeout"}
    rates = {
        "test": {
            "input": 2,
            "cached": 1,
            "output": 8,
            "currency": "TST",
            "effective_ms": 0,
            "source": "fixture",
            "version": "1",
        }
    }
    data = audit.usage([a, b, b], rates)
    assert data["known"] == {
        "input": 1300,
        "output": 220,
        "total": 1520,
        "ranking": 120,
    }
    assert data["coverage"]["total"] == data["coverage"]["cost"] == [2, 2]
    assert [Decimal(x["estimate"]) for x in data["details"]] == [
        Decimal("0.00036"),
        Decimal("0.00360"),
    ]
    data = audit.usage([a, b, c], rates)
    assert data["coverage"]["total"] == data["coverage"]["cost"] == [2, 3]
    assert data["complete_tokens"] is None
    assert data["money"]["estimate"] == {"TST": "0.00396"}
    assert audit.usage([{**c, "totalTokens": 20}])["known"] == {"total": 20}
    assert audit.usage([a])["coverage"]["cost"] == [0, 1]
    assert audit.usage([])["coverage"]["total"] is None
    for bad in (
        {"promptTokens": -1},
        {"totalTokens": 2},
        {"cachedTokens": 101},
        {"reasoningTokens": 21},
    ):
        assert audit.usage([{**a, **bad}], rates)["details"][0]["source"] == "conflict"
    rates["second"] = {**rates["test"], "currency": "ABC"}
    mixed = audit.usage(
        [
            {**a, "bill": {"currency": "TST", "amount": "1.20"}},
            {**b, "model": "second"},
        ],
        rates,
    )
    assert mixed["money"] == {
        "billed": {"TST": "1.20"},
        "estimate": {"TST": "0.00036", "ABC": "0.0036"},
    }


def test_threshold(tmp_path, monkeypatch):
    db = tmp_path / "history.db"
    made = []
    for offset in (-1, 0, 1):
        row = {"data": "字"}
        row["data"] += "a" * (
            evidence.THRESHOLD + offset - len(evidence.encode(row).encode())
        )
        encoded = evidence.encode(row)
        ref = json.loads(evidence.save(db, encoded, made))
        assert (evidence.KEY in ref) == (offset > 0)
        assert evidence.resolve(db, ref) == row
    assert len(made) == 1
    path = evidence.location(db, made[0])
    for change in ({"path": "../x"}, {"format": 4}, {"bytes": 5}):
        with pytest.raises(evidence.EvidenceError):
            evidence.resolve(db, {evidence.KEY: {**ref[evidence.KEY], **change}})
    path.write_bytes(b"x" * len(encoded.encode()))
    with pytest.raises(evidence.EvidenceError):
        evidence.resolve(db, ref)
    path.unlink()
    with pytest.raises(evidence.EvidenceError):
        evidence.resolve(db, ref)

    def full(*args, **kw):
        raise OSError("disk full")

    monkeypatch.setattr(Path, "replace", full)
    with pytest.raises(OSError):
        evidence.save(db, encoded, [])
    assert not list(path.parent.iterdir())


def test_missing_evidence(history, github, monkeypatch):
    monkeypatch.setattr(evidence, "THRESHOLD", 64)
    t, _ = choose(history, github, monkeypatch)
    next(evidence.root(history.path).glob("*.json")).unlink()
    row = history.get(t["id"])
    assert (
        row["invalidEvidence"]
        and "resume" not in row
        and row["evidenceErrors"][0]["event"] > 0
    )
    with pytest.raises(QueryError):
        resume(history, t, number=SECOND)


def test_intervals_and_secrets():
    assert audit.union_ms([(100, 600), (300, 900)]) == 800
    assert 5000 - audit.union_ms([(1000, 4000)]) == 2000
    raw = {
        "authorization": "sensitive",
        "ticket": "sensitive",
        "reasoning_content": "sensitive",
        "log": "API_KEY=sensitive Bearer sensitive https://open.feishu.cn/open-apis/bot/v2/hook/sensitive",
        "pr_number": 42,
    }
    assert "sensitive" not in str(observation.clean(raw))
    assert observation.clean(raw)["pr_number"] == 42


def test_shared_evidence_and_rollback(history, monkeypatch):
    from test_local_data import clear

    monkeypatch.setattr(evidence, "THRESHOLD", 64)
    value = {"text": "a" * 256}
    for experiment in [True, False]:
        task = history.start("owner/repo", "fixture", experiment=experiment)
        assert history.event(task, "tool_result", value, 1)
        history.finish(task, "failed", "fixture", 2)
    (file,) = evidence.root(history.path).glob("*.json")
    clear(history, "experiment")
    assert file.is_file()
    assert history.get(task)["events"][0]["payload"] == value
    clear(history, "audit")
    assert not file.exists()
    task = history.start("owner/repo", "rollback")

    def fail(*args):
        raise OSError("disk full")

    monkeypatch.setattr(evidence, "index", fail)
    with pytest.raises(OSError):
        history.event(task, "tool_result", value, 1)
    assert not file.exists() and not history.get(task)["events"]


def test_timing_example():
    from traceable_agent.orchestration import event

    trace = {
        "format": 2,
        "task_id": "fixture",
        "events": [],
        "limit": 8,
        "wall_ms": 5000,
    }
    task = {
        "trace": trace,
        "events": [],
        "execution": {"calls": []},
        "status": "succeeded",
        "id": "fixture",
    }
    for kind, tool, ms in [
        ("validated", None, 0),
        ("tool_request", R1, 100),
        ("tool_request", R2, 300),
        ("tool_result", R1, 600),
        ("tool_result", R2, 900),
        ("needs_run", None, 1000),
        ("resumed", None, 1000),
        ("terminal", None, 2000),
    ]:
        event(
            trace,
            kind,
            ms,
            tool=tool,
            attempt=1,
            remaining=6,
            status="succeeded",
            interval_ms=3000 if kind == "resumed" else 0,
        )
    measures = audit.report(task)
    assert [
        measures[field] for field in ("wall_ms", "active_ms", "wait_ms", "tool_ms")
    ] == [5000, 2000, 3000, 800]
    assert [e["duration_ms"] for e in events(task, "tool_result")] == [500, 600]


def test_separate_ranking_retry():
    calls = []
    for i in range(2):
        c = {"model": "fixture"}
        start_time = observation.begin(c, "ranking")
        if i:
            c.update(retry_of=calls[0]["request_id"], totalTokens=12)
        observation.end(c, start_time, "succeeded" if i else "failed")
        calls.append(c)
    report = audit.usage(calls)
    assert report["requests"] == 2 and report["known"]["ranking"] == 12
    assert report["coverage"]["total"] == [1, 2]

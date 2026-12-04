"""Agent Passports for gateway requests, through the whole application."""

import asyncio
import hashlib
import json
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx
import pytest

from mocked_gateway import QUESTION, error_of, events_of, json_answer, sse_answer
from passports import SCHEMA, Recording, completion, route
from sanvaya.audit import AuditChain
from sanvaya.config import ConfigError, load_config
from sanvaya.config.observability import PassportContent
from sanvaya.passport import content, problems
from sanvaya.passport.content import MAX_CONTENT_BYTES, canonical
from sanvaya.passport.schema import SCHEMA_PATH, render_schema
from sanvaya.redaction import Scrubber
from sanvaya.store import SqliteStore, StoreError
from support import CLIENT_KEY, PROVIDER_KEY, WriteConfig, base_config

ROOT = Path(__file__).parents[2]
PRICES = [
    {"provider": "up", "model": model, "input_usd_per_million": 1, "output_usd_per_million": 1}
    for model in ("m-upstream", "m2-upstream", "backup")
]


@pytest.fixture
def recording(write_config: WriteConfig, tmp_path: Path) -> Recording:
    return Recording(write_config, tmp_path, prices=PRICES)


def answered(recording: Recording, *answers: Any) -> Recording:
    recording.gateway.answers.extend(answers)
    return recording


def chunks(*, done: bool = True) -> httpx.Response:
    base = {"id": "c", "object": "chat.completion.chunk"}
    events = [
        {**base, "choices": [{"index": 0, "delta": {"content": "Hi"}, "finish_reason": None}]},
        {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        {**base, "choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 2}},
    ]
    response = sse_answer(events)
    if not done:
        return response
    return httpx.Response(
        200,
        content=response.content + b"data: [DONE]\n\n",
        headers={"content-type": "text/event-stream"},
    )


def test_committed_schema_matches_the_models() -> None:
    committed = (ROOT / SCHEMA_PATH).read_text(encoding="utf-8")
    assert committed == render_schema(), "run: uv run python -m sanvaya.passport.schema"


def test_every_field_is_required_by_the_schema() -> None:
    for name, definition in [("Passport", SCHEMA), *SCHEMA["$defs"].items()]:
        assert set(definition["required"]) == set(definition["properties"]), name
        assert definition["additionalProperties"] is False, name


def test_a_completed_request(recording: Recording) -> None:
    response = answered(recording, json_answer(completion())).gateway.chat()
    passport = recording.passport(response)

    header = passport["header"]
    assert header["kind"] == "request"
    assert (header["team"], header["key_name"]) == ("platform", "app")
    assert (header["status"], header["revision"]) == ("completed", 1)
    assert header["agent"] == header["parent_run_id"] == "not applicable"
    assert header["audit"]["tenant"] == "platform"

    allowed = passport["allowed"]
    assert allowed["route"] == "m"
    assert allowed["targets"] == [
        {"provider": "up", "provider_type": "openai", "model": "m-upstream"}
    ]
    assert allowed["exposure"] == allowed["grant"] == "not applicable"
    assert allowed["tools"] == allowed["guardrails"] == []

    request = {"model": "m", "messages": [QUESTION]}
    sent = passport["knew"]["model_calls"]
    assert [(c["attempt"], c["provider"], c["model"]) for c in sent] == [(1, "up", "m-upstream")]
    assert sent[0]["messages_sha256"] == sha256([QUESTION])

    stopped = passport["stopped"]
    assert (stopped["reason"], stopped["finish_reasons"]) == ("completed", ["stop"])
    assert stopped["tokens"] == {"input": 7, "cached_input": 0, "output": 3}
    assert (stopped["cost_microusd"], stopped["usage_source"]) == (10, "provider")

    replay = passport["replay"]
    assert replay["replayable"] is False
    assert "cannot be replayed" in replay["reason"]
    assert replay["trace_id"] == "not applicable"  # no collector is configured
    (kept,) = replay["inputs"]
    assert (kept["recording"], kept["content"]) == ("redacted", request)
    assert kept["sha256"] == sha256(request)
    (answer,) = replay["outputs"]
    assert (answer["sha256"], answer["recording"]) == (sha256(completion()), "hash_only")
    assert "Hello" not in json.dumps(passport)  # an answer is never copied
    assert [a["outcome"] for a in replay["attempts"]] == ["ok"]
    assert recording.problems() == []


def sha256(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def test_budgets_that_apply_and_a_model_without_a_price(
    write_config: WriteConfig, tmp_path: Path
) -> None:
    budgets = [
        {"name": "team-day", "team": "platform", "period": "day", "limit_usd": 5},
        {"name": "other-route", "route": "m2", "period": "day", "limit_usd": 5},
    ]
    priced = Recording(write_config, tmp_path, prices=PRICES, budgets=budgets)
    answered(priced, json_answer(completion())).gateway.chat()
    assert [b["name"] for b in priced.passport()["allowed"]["budgets"]] == ["team-day"]


def test_without_prices_the_cost_is_not_invented(write_config: WriteConfig, tmp_path: Path) -> None:
    unpriced = Recording(write_config, tmp_path)
    answered(unpriced, json_answer(completion())).gateway.chat()
    assert unpriced.passport()["stopped"]["cost_microusd"] == "not priced"


def test_a_stream(recording: Recording) -> None:
    response = answered(recording, chunks()).gateway.chat(stream=True)
    assert events_of(response)[-1] == "[DONE]"
    passport = recording.passport(response)
    stopped = passport["stopped"]
    assert (stopped["reason"], stopped["finish_reasons"]) == ("completed", ["stop"])
    assert stopped["tokens"] == {"input": 5, "cached_input": 0, "output": 2}
    assert [o["recording"] for o in passport["replay"]["outputs"]] == ["hash_only"]
    assert recording.problems() == []


def test_a_stream_that_breaks_has_no_answer_hash(recording: Recording) -> None:
    response = answered(recording, chunks(done=False)).gateway.chat(stream=True)
    passport = recording.passport(response)
    assert passport["header"]["status"] == "failed"
    assert passport["stopped"]["reason"] == "stream_broken"
    assert passport["stopped"]["detail"] == "upstream_stream_error"
    assert passport["replay"]["outputs"] == []


def test_a_provider_error(recording: Recording) -> None:
    failing = httpx.Response(500, json={"error": {"message": "boom"}})
    response = answered(recording, failing).gateway.chat()
    assert error_of(response) == (502, "upstream_error")
    passport = recording.passport(response)  # the run id is on errors too
    assert passport["header"]["status"] == "failed"
    stopped = passport["stopped"]
    assert (stopped["reason"], stopped["detail"]) == ("provider_error", "upstream_error")
    assert (stopped["cost_microusd"], stopped["usage_source"]) == (0, "not applicable")
    assert "boom" not in json.dumps(passport)


def test_a_fallback_records_every_attempt_and_what_each_cost(
    write_config: WriteConfig, tmp_path: Path
) -> None:
    recording = Recording(
        write_config, tmp_path, prices=PRICES, routes=[route("m", "m-upstream", "backup")]
    )

    def respond(request: httpx.Request) -> httpx.Response:
        if len(recording.gateway.requests) == 1:
            raise httpx.ReadError("lost", request=request)  # may have been billed
        return json_answer(completion())

    recording.gateway.respond = respond
    response = recording.gateway.chat(max_tokens=100)
    assert response.status_code == 200
    passport = recording.passport(response)
    assert [(a["model"], a["outcome"]) for a in passport["replay"]["attempts"]] == [
        ("m-upstream", "upstream_connection_error"),
        ("backup", "ok"),
    ]
    assert [c["model"] for c in passport["knew"]["model_calls"]] == ["m-upstream", "backup"]
    assert passport["stopped"]["attempts_made"] == 2
    # The lost call is charged its estimate, and the answer its reported use.
    assert passport["stopped"]["usage_source"] == "estimated"
    assert passport["stopped"]["cost_microusd"] > 100 + 10


def test_a_budget_refusal(write_config: WriteConfig, tmp_path: Path) -> None:
    budgets = [{"name": "cap", "team": "platform", "period": "day", "limit_usd": "0.000001"}]
    recording = Recording(write_config, tmp_path, prices=PRICES, budgets=budgets)
    response = recording.gateway.chat()
    assert error_of(response) == (429, "budget_exceeded")
    assert response.headers["x-should-retry"] == "false"
    passport = recording.passport(response)
    assert passport["stopped"]["reason"] == "budget_exceeded"
    assert passport["knew"]["model_calls"] == []  # nothing was sent to a model
    assert [a["called"] for a in passport["replay"]["attempts"]] == [False]


def test_a_request_the_adapter_cannot_translate(write_config: WriteConfig, tmp_path: Path) -> None:
    recording = Recording(write_config, tmp_path, kind="anthropic")
    response = recording.gateway.chat(temperature=0.5)
    assert response.status_code == 400
    passport = recording.passport(response)
    assert passport["stopped"]["reason"] == "refused"
    assert passport["knew"]["model_calls"] == []
    assert recording.gateway.requests == []


def test_an_unexpected_fault_keeps_only_its_kind(recording: Recording) -> None:
    def respond(_: httpx.Request) -> httpx.Response:
        raise ZeroDivisionError("a-private-detail")

    recording.gateway.respond = respond
    with pytest.raises(ZeroDivisionError):
        recording.gateway.chat()
    passport = recording.passport()
    stopped = passport["stopped"]
    assert (stopped["reason"], stopped["detail"]) == ("internal_error", "ZeroDivisionError")
    assert "a-private-detail" not in json.dumps(passport)


def test_a_cancelled_request(recording: Recording) -> None:
    async def run() -> None:
        reached = asyncio.Event()

        async def never(_: httpx.Request) -> httpx.Response:
            reached.set()
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

        recording.gateway.respond = never
        transport = httpx.ASGITransport(app=recording.gateway.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://gateway") as client:
            body = {"model": "m", "messages": [QUESTION]}
            headers = {"Authorization": f"Bearer {CLIENT_KEY}"}
            request = asyncio.create_task(
                client.post("/v1/chat/completions", json=body, headers=headers)
            )
            await reached.wait()
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request
            others = asyncio.all_tasks() - {asyncio.current_task()}
            if others:
                await asyncio.wait(others, timeout=10)

    asyncio.run(run())
    passport = recording.passport()
    assert passport["stopped"]["reason"] == "cancelled"
    assert [a["outcome"] for a in passport["replay"]["attempts"]] == ["cancelled"]
    assert passport["replay"]["attempts"][0]["status"] == "not applicable"
    assert passport["stopped"]["usage_source"] == "estimated"


def test_a_request_cancelled_while_its_record_is_started(
    recording: Recording, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The write still finishes. The record stays incomplete: nothing was sent."""
    start = SqliteStore.passport_start
    reached, proceed = threading.Event(), threading.Event()
    fail = False

    def slow(store: SqliteStore, row: Any) -> None:
        reached.set()
        assert proceed.wait(10)
        if fail:
            raise StoreError("the database failed")
        start(store, row)

    monkeypatch.setattr(SqliteStore, "passport_start", slow)

    async def run() -> None:
        transport = httpx.ASGITransport(app=recording.gateway.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://gateway") as client:
            headers = {"Authorization": f"Bearer {CLIENT_KEY}"}
            body = {"model": "m", "messages": [QUESTION]}
            request = asyncio.create_task(
                client.post("/v1/chat/completions", json=body, headers=headers)
            )
            assert await asyncio.to_thread(reached.wait, 10)
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request
            proceed.set()
            others = asyncio.all_tasks() - {asyncio.current_task()}
            if others:
                await asyncio.wait(others, timeout=10)

    asyncio.run(run())
    assert recording.passport()["header"]["status"] == "incomplete"
    assert recording.gateway.requests == []

    fail = True
    reached.clear()
    proceed.clear()
    asyncio.run(run())
    assert "could not be started for a request that was cancelled" in caplog.text
    assert len(recording.rows()) == 1


def test_a_fault_in_the_middle_of_a_stream(
    recording: Recording, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fault(*_: Any) -> bool:
        raise ZeroDivisionError("a-private-detail")

    monkeypatch.setattr("sanvaya.gateway.relay.StreamCharge.observe", fault)
    recording.gateway.answers.append(chunks())
    with pytest.raises(Exception):  # noqa: B017 - however the server framework wraps it
        recording.gateway.chat(stream=True)
    stopped = recording.passport()["stopped"]
    assert (stopped["reason"], stopped["detail"]) == ("internal_error", "ZeroDivisionError")


def test_an_unreadable_stream_event_does_not_stop_the_record(recording: Recording) -> None:
    content = b'data: not json, but it says "finish_reason"\n\ndata: [DONE]\n\n'
    recording.gateway.answers.append(
        httpx.Response(200, content=content, headers={"content-type": "text/event-stream"})
    )
    assert recording.gateway.chat(stream=True).status_code == 200
    assert recording.passport()["stopped"]["finish_reasons"] == []


def test_what_cannot_be_hashed_is_said_to_be_so() -> None:
    deep: Any = "x"
    for _ in range(100_000):
        deep = [deep]
    kept = content.record("request", deep, PassportContent.REDACTED, Scrubber())
    assert (kept.sha256, kept.recording) == ("not applicable", "not_kept")
    assert content.digest(deep) == "not applicable"


def test_embeddings_and_a_cache_hit(write_config: WriteConfig, tmp_path: Path) -> None:
    recording = Recording(write_config, tmp_path, routes=[route("m", cache={"ttl_seconds": 60})])
    vectors = {
        "object": "list",
        "data": [{"object": "embedding", "index": 0, "embedding": [0.5]}],
        "usage": {"prompt_tokens": 4, "total_tokens": 4},
    }
    answered(recording, json_answer(vectors))
    body = {"model": "m", "input": "text to embed"}
    first = recording.gateway.post(body, path="/v1/embeddings")
    second = recording.gateway.post(body, path="/v1/embeddings")
    assert second.headers["x-sanvaya-cache"] == "hit"
    assert first.headers["x-sanvaya-run-id"] != second.headers["x-sanvaya-run-id"]

    called, cached = recording.passport(first), recording.passport(second)
    assert called["allowed"]["operation"] == "embeddings"
    assert called["knew"]["model_calls"][0]["messages_sha256"] == sha256("text to embed")
    assert (cached["header"]["status"], cached["stopped"]["reason"]) == ("completed", "cache_hit")
    assert cached["allowed"]["limits"]["cache_ttl_seconds"] == 60
    assert cached["knew"]["model_calls"] == cached["replay"]["attempts"] == []
    assert cached["stopped"]["cost_microusd"] == 0
    assert cached["replay"]["outputs"] == called["replay"]["outputs"]


def test_requests_that_are_never_accepted_leave_no_record(recording: Recording) -> None:
    gateway = recording.gateway
    assert gateway.post({"model": "m", "messages": [QUESTION]}, key="wrong").status_code == 401
    assert gateway.post({"model": "nothing", "messages": [QUESTION]}).status_code == 404
    assert gateway.post({"model": "m"}).status_code == 400
    assert recording.rows() == []


def test_the_record_exists_before_the_provider_is_called(recording: Recording) -> None:
    seen: list[str] = []

    def respond(_: httpx.Request) -> httpx.Response:
        passport = recording.passport()
        seen.append(passport["header"]["status"])
        assert passport["stopped"]["reason"] == "unfinished"
        assert passport["header"]["ended_at"] == "not applicable"
        return json_answer(completion())

    recording.gateway.respond = respond
    recording.gateway.chat()
    assert seen == ["incomplete"]


def failing(*_: Any, **__: Any) -> None:
    raise StoreError("the database failed")


def test_without_a_starting_record_the_request_is_refused(
    recording: Recording, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(SqliteStore, "passport_start", failing)
    response = recording.gateway.chat()
    assert error_of(response) == (503, "store_unavailable")
    assert "x-sanvaya-run-id" not in response.headers
    assert recording.gateway.requests == []


def test_if_the_end_cannot_be_saved_the_record_stays_incomplete(
    recording: Recording, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(SqliteStore, "passport_finish", failing)
    response = answered(recording, json_answer(completion())).gateway.chat()
    assert response.status_code == 200  # the provider answered, so the client gets it
    assert recording.passport(response)["header"]["status"] == "incomplete"
    assert "was left incomplete" in caplog.text
    assert "never sealed" in recording.problems()[0]


def test_if_the_chain_fails_the_record_says_it_is_not_sealed(
    recording: Recording, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(AuditChain, "append", failing)
    response = answered(recording, json_answer(completion())).gateway.chat()
    passport = recording.passport(response)
    assert passport["header"]["status"] == "completed"
    assert passport["header"]["audit"] == "not applicable"
    assert "not added to the audit chain" in caplog.text
    assert recording.problems() == ["the record is not in the audit chain"]


def change(path: Path, statement: str, *values: Any) -> None:
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(statement, values)


def test_a_finished_record_is_never_replaced(recording: Recording) -> None:
    answered(recording, json_answer(completion())).gateway.chat()
    (row,) = recording.rows()
    with pytest.raises(StoreError, match="no unfinished Passport"):
        SqliteStore(recording.path).passport_finish(row)


@pytest.mark.parametrize(
    ("old", "new", "found"),
    [
        ('"reason":"completed"', '"reason":"cache_hit"', "changed after it was sealed"),
        ('"cost_microusd":10', '"cost_microusd":1', "changed after it was sealed"),
        ('"passport_version":"0"', '"passport_version":"9"', "not a valid version 0"),
        ('"status":"completed"', '"status":"failed"', "disagree"),
    ],
)
def test_an_edited_record_is_found_out(
    recording: Recording, old: str, new: str, found: str
) -> None:
    answered(recording, json_answer(completion())).gateway.chat()
    (row,) = recording.rows()
    assert old in row.body
    change(recording.path, "UPDATE passports SET body = ?", row.body.replace(old, new))
    assert any(found in problem for problem in recording.problems())


def test_an_edited_audit_chain_is_found_out(recording: Recording) -> None:
    answered(recording, json_answer(completion()), json_answer(completion()))
    recording.gateway.chat()
    recording.gateway.chat()
    audit = recording.chain.path
    # The log refuses edits through SQL, so an attacker would have to remove its guard.
    change(audit, "DROP TRIGGER audit_records_no_update")
    change(audit, "UPDATE audit_records SET actor = 'someone else' WHERE seq = 1")
    newest = recording.rows()[0]
    assert any("audit chain is broken" in p for p in problems(newest, recording.chain))


def test_a_record_whose_chain_entry_is_gone(recording: Recording, tmp_path: Path) -> None:
    answered(recording, json_answer(completion())).gateway.chat()
    (row,) = recording.rows()
    assert problems(row, AuditChain(tmp_path / "another")) == [
        "the audit chain has no matching entry"
    ]


@pytest.mark.parametrize("mode", ["redacted", "hash_only"])
def test_what_is_kept_of_a_request(write_config: WriteConfig, tmp_path: Path, mode: str) -> None:
    recording = Recording(write_config, tmp_path, passports={"content": mode})
    message = {"role": "user", "content": f"write to someone@example.com using {PROVIDER_KEY}"}
    answered(recording, json_answer(completion())).gateway.chat(message)
    (kept,) = recording.passport()["replay"]["inputs"]
    assert kept["recording"] == mode
    assert kept["sha256"] == sha256({"model": "m", "messages": [message]})
    if mode == "hash_only":
        assert kept["content"] == "not recorded"
    else:
        assert kept["content"]["messages"][0]["content"] == "write to [REDACTED] using [REDACTED]"


@pytest.mark.parametrize(
    "extra",
    [
        {"user": "x" * MAX_CONTENT_BYTES},
        {"metadata": json.loads("[" * 100 + "]" * 100)},
    ],
)
def test_a_request_too_large_or_deep_to_copy_is_only_hashed(
    recording: Recording, extra: dict[str, Any]
) -> None:
    response = answered(recording, json_answer(completion())).gateway.chat(**extra)
    assert response.status_code == 200
    (kept,) = recording.passport()["replay"]["inputs"]
    assert (kept["recording"], kept["content"]) == ("not_kept", "not recorded")
    assert kept["sha256"] == sha256({"model": "m", "messages": [QUESTION], **extra})


@pytest.mark.parametrize("path", ["/v1/chat/completions", "/v1/embeddings"])
def test_text_that_cannot_be_sent_as_utf8_is_refused(recording: Recording, path: str) -> None:
    async def send(text: str) -> httpx.Response:
        transport = httpx.ASGITransport(app=recording.gateway.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://gateway") as client:
            body = f'{{"model":"m","messages":[{{"role":"user","content":"{text}"}}],"input":"x"}}'
            headers = {"Authorization": f"Bearer {CLIENT_KEY}", "Content-Type": "application/json"}
            return await client.post(path, content=body.encode(), headers=headers)

    # Half of a surrogate pair, as an escape. A whole pair is an ordinary character.
    assert error_of(asyncio.run(send(r"broken \ud800 text"))) == (400, "invalid_json")
    assert recording.rows() == []
    recording.gateway.answers.append(json_answer(completion()))
    assert asyncio.run(send(r"fine \ud83d\ude00 text")).status_code == 200


def test_an_answer_that_cannot_be_sent_is_not_recorded_as_completed(
    recording: Recording,
) -> None:
    broken = json.dumps(completion("\ud800")).encode()  # an escaped lone surrogate
    recording.gateway.answers.append(
        httpx.Response(200, content=broken, headers={"content-type": "application/json"})
    )
    with pytest.raises(UnicodeEncodeError):
        recording.gateway.chat()
    passport = recording.passport()
    assert passport["stopped"]["reason"] == "internal_error"
    assert passport["stopped"]["usage_source"] == "provider"  # it was still charged


def test_finish_reasons_from_a_provider_are_limited_and_redacted(recording: Recording) -> None:
    answer = completion()
    answer["choices"] = [
        {"index": i, "message": {"role": "assistant", "content": "x"}, "finish_reason": reason}
        for i, reason in enumerate([CLIENT_KEY, "y" * 500] + ["stop"] * 40)
    ]
    answered(recording, json_answer(answer)).gateway.chat()
    reasons = recording.passport()["stopped"]["finish_reasons"]
    assert len(reasons) == 16
    assert reasons[:2] == ["[REDACTED]", "y" * 64]


def test_an_answer_that_holds_a_key_is_not_cached(
    write_config: WriteConfig, tmp_path: Path
) -> None:
    # A client key, which the provider does not hold: it is passed on, but never cached.
    recording = Recording(write_config, tmp_path, routes=[route("m", cache={"ttl_seconds": 60})])
    echoed = json_answer(completion(f"your key is {CLIENT_KEY}"))
    answered(recording, echoed, json_answer(completion()))
    first, second = recording.gateway.chat(), recording.gateway.chat()
    assert CLIENT_KEY in first.text  # the client gets what the provider sent
    assert second.headers["x-sanvaya-cache"] == "miss"
    assert CLIENT_KEY.encode() not in b"".join(
        file.read_bytes() for file in tmp_path.glob("gateway.db*")
    )


def test_an_answer_that_holds_the_provider_key_is_dropped_and_not_cached(
    write_config: WriteConfig, tmp_path: Path
) -> None:
    recording = Recording(write_config, tmp_path, routes=[route("m", cache={"ttl_seconds": 60})])
    echoed = json_answer(completion(f"your key is {PROVIDER_KEY}"))
    answered(recording, echoed, json_answer(completion()))
    first, second = recording.gateway.chat(), recording.gateway.chat()
    assert first.status_code == 502
    assert "upstream_leaked_key" in first.text and PROVIDER_KEY not in first.text
    assert second.status_code == 200
    assert PROVIDER_KEY.encode() not in b"".join(
        file.read_bytes() for file in tmp_path.glob("gateway.db*")
    )


def test_passport_settings_need_a_store(write_config: WriteConfig) -> None:
    path = write_config(base_config(), passports={"content": "hash_only"})
    with pytest.raises(ConfigError) as caught:
        load_config(path)
    assert "need 'store'" in "\n".join(caught.value.problems)

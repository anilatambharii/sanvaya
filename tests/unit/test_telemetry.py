"""Traces: what they hold, where they go and how they are configured."""

import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from keelgate.telemetry import activate, active
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, StatusCode
from pydantic import SecretStr

from mocked_gateway import OTHER_CLIENT_KEY, json_answer
from passports import Recording, completion, route
from sanvaya.cli import main
from sanvaya.config import ConfigError, load_config, load_settings
from sanvaya.gateway import create_app
from sanvaya.redaction import Scrubber
from sanvaya.telemetry import HttpSpanExporter, Tracing
from support import CLIENT_KEY, ENV, PROVIDER_KEY, Certificates, WriteConfig, base_config

COLLECTOR = "https://collector.example/v1/traces"
TOKEN = "collector-token-dddddddddddddddddddddddddddd"  # pragma: allowlist secret


@pytest.fixture(autouse=True)
def reset_keelgate() -> Iterator[None]:
    yield
    activate(None)


@pytest.fixture
def spans() -> InMemorySpanExporter:
    return InMemorySpanExporter()


def traced(
    write_config: WriteConfig,
    tmp_path: Path,
    spans: InMemorySpanExporter,
    monkeypatch: pytest.MonkeyPatch,
    **config: Any,
) -> Recording:
    """A gateway whose spans are collected as they end."""

    def with_exporter(settings: Any, **kwargs: Any) -> Any:
        return create_app(settings, span_exporter=spans, **kwargs)

    monkeypatch.setattr("mocked_gateway.create_app", with_exporter)
    return Recording(write_config, tmp_path, **config)


def finished(spans: InMemorySpanExporter) -> list[ReadableSpan]:
    return list(spans.get_finished_spans())


def attributes(span: ReadableSpan) -> dict[str, Any]:
    return dict(span.attributes or {})


def test_one_trace_with_a_span_for_each_attempt(
    write_config: WriteConfig,
    tmp_path: Path,
    spans: InMemorySpanExporter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recording = traced(
        write_config,
        tmp_path,
        spans,
        monkeypatch,
        routes=[route("m", "m-upstream", "backup")],
    )
    recording.gateway.answers.extend([httpx.Response(500), json_answer(completion())])
    response = recording.gateway.chat()

    first, second, root = finished(spans)
    assert root.name == "chat m"
    assert root.kind is SpanKind.SERVER
    assert root.parent is None
    run_id = response.headers["x-sanvaya-run-id"]
    assert attributes(root) == {
        "sanvaya.run_id": run_id,
        "sanvaya.team": "platform",
        "sanvaya.key_name": "app",
        "sanvaya.operation": "chat",
        "sanvaya.route": "m",
        "sanvaya.stop_reason": "completed",
        # The failed attempt was answered with an error status, so it cost nothing.
        "gen_ai.usage.input_tokens": 7,
        "gen_ai.usage.output_tokens": 3,
        "sanvaya.usage_estimated": False,
    }
    for attempt in (first, second):
        assert attempt.kind is SpanKind.CLIENT
        assert attempt.parent is not None
        assert root.context is not None
        assert attempt.parent.span_id == root.context.span_id
        assert attempt.start_time is not None
        assert attempt.end_time is not None
        assert attempt.start_time <= attempt.end_time
    assert first.name == "chat m-upstream"
    assert first.status.status_code is StatusCode.ERROR
    assert attributes(first)["error.type"] == "upstream_error"
    assert attributes(second) == {
        "gen_ai.operation.name": "chat",
        "gen_ai.provider.name": "openai",
        "gen_ai.request.model": "backup",
        "sanvaya.provider": "up",
        "sanvaya.attempt": 2,
        "sanvaya.called": True,
        "sanvaya.outcome": "ok",
    }
    assert root.context is not None
    passport = recording.passport(response)
    assert passport["replay"]["trace_id"] == f"{root.context.trace_id:032x}"
    resource = dict(root.resource.attributes)
    assert (resource["service.name"], resource["service.version"]) == ("sanvaya", "0.1.0.dev0")


def test_a_failed_request_marks_the_trace(
    write_config: WriteConfig,
    tmp_path: Path,
    spans: InMemorySpanExporter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recording = traced(write_config, tmp_path, spans, monkeypatch)
    recording.gateway.answers.append(httpx.Response(500))
    recording.gateway.chat()
    root = finished(spans)[-1]
    assert root.status.status_code is StatusCode.ERROR
    assert attributes(root)["error.type"] == "provider_error"
    assert attributes(root)["sanvaya.stop_detail"] == "upstream_error"


def test_spans_carry_no_prompt_answer_or_key(
    write_config: WriteConfig,
    tmp_path: Path,
    spans: InMemorySpanExporter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Keelgate would capture content if this were left to the environment.
    monkeypatch.setenv("OTEL_GENAI_CAPTURE_MESSAGE_CONTENT", "true")
    recording = traced(write_config, tmp_path, spans, monkeypatch)
    echo = completion(f"a-private-answer {PROVIDER_KEY}")
    echo["model"] = PROVIDER_KEY
    refusal = httpx.Response(400, json={"error": {"message": PROVIDER_KEY, "code": PROVIDER_KEY}})
    recording.gateway.answers.extend([json_answer(echo), refusal])
    question = {"role": "user", "content": f"a-private-question {CLIENT_KEY} {OTHER_CLIENT_KEY}"}
    recording.gateway.chat(question, user=CLIENT_KEY)
    recording.gateway.chat(question)

    assert active().capture_content is False
    everything = "".join(span.to_json() for span in finished(spans))
    for secret in (PROVIDER_KEY, CLIENT_KEY, OTHER_CLIENT_KEY, "a-private"):
        assert secret not in everything


def test_without_telemetry_nothing_is_traced(write_config: WriteConfig) -> None:
    settings = load_settings(write_config(), ENV)
    trace = Tracing.from_settings(settings, Scrubber()).request("chat", "m", {})
    assert trace.trace_id is None
    trace.end({}, error=None)


def test_there_is_no_trace_id_when_opentelemetry_is_switched_off(
    write_config: WriteConfig, spans: InMemorySpanExporter, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OTEL_SDK_DISABLED", "true")
    settings = load_settings(write_config(), ENV)
    tracing = Tracing.from_settings(settings, Scrubber(), exporter=spans)
    assert tracing.request("chat", "m", {}).trace_id is None
    tracing.shutdown()


def one_span() -> ReadableSpan:
    collected = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(collected))
    provider.get_tracer("t").start_span("named").end()
    (span,) = collected.get_finished_spans()
    return span


def exporter(handler: Any) -> HttpSpanExporter:
    return HttpSpanExporter(
        COLLECTOR,
        headers={"Authorization": SecretStr(TOKEN)},
        ca_context=None,
        timeout_seconds=1,
        transport=httpx.MockTransport(handler),
    )


def test_the_exporter_sends_what_the_configuration_says_and_no_more(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("OTEL_EXPORTER_OTLP_HEADERS", "OTEL_EXPORTER_OTLP_TRACES_HEADERS"):
        monkeypatch.setenv(name, "x-from-environment=1")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://elsewhere.example")
    sent: list[httpx.Request] = []

    def receive(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200)

    sender = exporter(receive)
    assert sender.export([one_span()]) is SpanExportResult.SUCCESS
    assert sender.force_flush()
    sender.shutdown()
    (request,) = sent
    assert str(request.url) == COLLECTOR
    assert request.headers["authorization"] == TOKEN
    assert request.headers["content-type"] == "application/x-protobuf"
    assert "x-from-environment" not in request.headers
    message = ExportTraceServiceRequest.FromString(request.content)
    assert message.resource_spans[0].scope_spans[0].spans[0].name == "named"


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(307, headers={"location": "https://elsewhere.example/v1/traces"}),
        httpx.Response(503),
        httpx.ConnectError(f"cannot reach {TOKEN}"),
    ],
)
def test_a_batch_that_cannot_be_sent_is_dropped_quietly(
    response: Any, caplog: pytest.LogCaptureFixture
) -> None:
    sent: list[str] = []

    def receive(request: httpx.Request) -> httpx.Response:
        sent.append(str(request.url))
        if isinstance(response, Exception):
            raise response
        return response  # type: ignore[no-any-return]

    with caplog.at_level(logging.DEBUG):
        assert exporter(receive).export([one_span()]) is SpanExportResult.FAILURE
    assert sent == [COLLECTOR]  # once, and a redirect is not followed
    assert "1 spans were dropped" in caplog.text
    assert TOKEN not in caplog.text


def test_exporting_after_shutdown_does_not_raise() -> None:
    sender = exporter(lambda _: httpx.Response(200))
    sender.shutdown()
    assert sender.export([one_span()]) is SpanExportResult.FAILURE


def telemetry(**fields: Any) -> dict[str, Any]:
    return {"traces_url": COLLECTOR, **fields}


def problems(write_config: WriteConfig, value: dict[str, Any]) -> str:
    with pytest.raises(ConfigError) as caught:
        load_config(write_config(telemetry=value))
    return "\n".join(caught.value.problems)


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (telemetry(traces_url="http://collector.example/v1/traces"), "must use https://"),
        (telemetry(traces_url="https://user:" + "pw@collector.example"), "user name or password"),
        (telemetry(traces_url="https://collector.example/?key=1"), "query string"),
        (telemetry(headers={"Content-Type": {"env": "A"}}), "must not set"),
        (telemetry(headers={"Host": {"env": "A"}}), "must not set"),
        (telemetry(headers={"X-A": {"env": "A"}, "x-a": {"env": "B"}}), "listed twice"),
        (telemetry(headers={"X-A": "a-pasted-token"}), "never write a key"),
        (telemetry(headers={"bad name": {"env": "A"}}), "telemetry.headers"),
        (telemetry(headers={"X-A": {"file_key": "a"}}), "needs secrets_file"),
        (telemetry(timeout_seconds=0), "greater than 0"),
        (telemetry(capture_content=True), "Extra inputs are not permitted"),
    ],
)
def test_unsafe_telemetry_settings_are_refused(
    write_config: WriteConfig, value: dict[str, Any], message: str
) -> None:
    found = problems(write_config, value)
    assert message in found
    assert "a-pasted-token" not in found


@pytest.mark.parametrize(
    "value",
    [
        telemetry(traces_url="http://127.0.0.1:4318/v1/traces"),
        telemetry(traces_url="http://collector:4318/v1/traces", allow_insecure_http=True),
    ],
)
def test_plain_http_needs_loopback_or_an_exception(
    write_config: WriteConfig, value: dict[str, Any]
) -> None:
    load_config(write_config(telemetry=value))


def test_header_values_are_secrets_that_are_checked_and_scrubbed(
    write_config: WriteConfig, certificates: Certificates
) -> None:
    value = telemetry(
        traces_url="http://collector:4318/v1/traces",
        allow_insecure_http=True,
        ca_bundle=str(certificates.ca),
        headers={"Authorization": {"env": "TOKEN"}},
    )
    path = write_config(telemetry=value)
    settings = load_settings(path, {**ENV, "TOKEN": TOKEN})
    assert TOKEN in [secret.get_secret_value() for secret in settings.known_secrets]
    assert settings.telemetry_ca_context is not None
    assert any("unencrypted HTTP" in warning for warning in settings.warnings)
    assert TOKEN not in repr(settings)
    tracing = Tracing.from_settings(settings, Scrubber(settings.known_secrets))
    assert tracing.request("chat", "m", {}).trace_id is not None
    # Nothing was ended, so shutting down sends nothing.
    tracing.shutdown()
    with pytest.raises(ConfigError) as caught:
        load_settings(path, ENV)
    assert "telemetry.headers.Authorization" in "\n".join(caught.value.problems)


def test_a_bad_ca_bundle_is_reported(write_config: WriteConfig, tmp_path: Path) -> None:
    (tmp_path / "ca.pem").write_text("not a certificate", encoding="utf-8")
    path = write_config(telemetry=telemetry(ca_bundle="ca.pem"))
    with pytest.raises(ConfigError) as caught:
        load_settings(path, ENV)
    assert "telemetry.ca_bundle" in "\n".join(caught.value.problems)


@pytest.mark.parametrize(
    ("config", "line"),
    [
        ({}, "traces:      off (nothing is sent)"),
        ({"telemetry": telemetry()}, f"traces:      sent to {COLLECTOR}"),
        ({}, "passports:   off (they need a store)"),
    ],
)
def test_check_says_what_is_kept_and_sent(
    write_config: WriteConfig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    config: dict[str, Any],
    line: str,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", PROVIDER_KEY)
    path = write_config(base_config(), **config)
    assert main(["check", "--config", str(path)]) == 0
    assert line in capsys.readouterr().out


def test_the_collector_is_not_contacted_by_check(
    write_config: WriteConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", PROVIDER_KEY)
    monkeypatch.setattr(httpx.Client, "post", lambda *_, **__: pytest.fail("check sent something"))
    path = write_config(telemetry=telemetry())
    assert main(["check", "--config", str(path)]) == 0
    assert json.dumps(load_config(path).model_dump(mode="json"))


def test_a_key_that_got_into_a_span_would_still_be_redacted(
    write_config: WriteConfig, spans: InMemorySpanExporter
) -> None:
    settings = load_settings(write_config(), ENV)
    tracing = Tracing.from_settings(settings, Scrubber(settings.known_secrets), exporter=spans)
    trace = tracing.request("chat", "m", {"anything": PROVIDER_KEY})
    trace.end({"more": f"x {PROVIDER_KEY}"}, error=None)
    (span,) = finished(spans)
    assert (attributes(span)["anything"], attributes(span)["more"]) == (
        "[REDACTED]",
        "x [REDACTED]",
    )
    tracing.shutdown()

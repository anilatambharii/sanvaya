"""One trace for each request, with a span for each attempt at a provider.

Spans carry names, counts, times and outcomes. They never carry a prompt, an answer, an
argument or a key, and everything is redacted again before it is exported. Setup goes through
Keelgate's ``instrument()``, so that agent runs can share it later. Attribute names beginning
``gen_ai.`` follow OpenTelemetry's GenAI conventions, which are still marked as in development.
"""

import time
from collections.abc import Mapping

from keelgate.telemetry import Telemetry, activate, instrument
from keelgate.telemetry import attributes as attr
from opentelemetry.context import Context
from opentelemetry.sdk.trace.export import SpanExporter
from opentelemetry.trace import Span, SpanKind, Status, StatusCode, set_span_in_context

from sanvaya import __version__
from sanvaya._brand import SLUG
from sanvaya.config.models import ProviderType
from sanvaya.config.settings import Settings
from sanvaya.redaction import Scrubber
from sanvaya.routing import Attempt
from sanvaya.telemetry.export import HttpSpanExporter

_PROVIDER_NAMES = {
    ProviderType.OPENAI: "openai",
    ProviderType.ANTHROPIC: "anthropic",
    ProviderType.GEMINI: "gcp.gemini",
    ProviderType.OPENAI_COMPATIBLE: ProviderType.OPENAI_COMPATIBLE.value,
}
_OPERATIONS = {"chat": "chat", "embeddings": "embeddings"}

AttributeValue = str | int | bool | list[str]


class Tracing:
    """Without a ``telemetry`` handle, nothing is traced."""

    def __init__(self, telemetry: Telemetry | None, settings: Settings) -> None:
        self._telemetry = telemetry
        self._providers = settings.config.providers

    @classmethod
    def from_settings(
        cls, settings: Settings, scrubber: Scrubber, *, exporter: SpanExporter | None = None
    ) -> "Tracing":
        """``exporter`` lets a test collect spans itself; they are then exported at once."""
        config = settings.config.telemetry
        if config is None and exporter is None:
            return cls(None, settings)
        batch = exporter is None
        if exporter is None and config is not None:
            exporter = HttpSpanExporter(
                config.traces_url,
                headers=settings.telemetry_headers,
                ca_context=settings.telemetry_ca_context,
                timeout_seconds=config.timeout_seconds,
            )
        telemetry = instrument(
            service_name=SLUG if config is None else config.service_name,
            exporter=exporter,
            redact=scrubber.redactor,
            # Set here so that an environment variable cannot turn capture on.
            capture_content=False,
            batch=batch,
            resource_attributes={"service.version": __version__},
        )
        return cls(telemetry, settings)

    def request(
        self,
        operation: str,
        route: str,
        attributes: Mapping[str, AttributeValue],
        *,
        join: bool = False,
    ) -> "RequestTrace":
        """Follow a request. With ``join``, it is a step of the trace that is already running."""
        if self._telemetry is None:
            return RequestTrace(self, None)
        span = self._telemetry.tracer.start_span(
            f"{operation} {route}",
            # Otherwise a new trace: a client cannot choose the parent.
            context=None if join else Context(),
            kind=SpanKind.INTERNAL if join else SpanKind.SERVER,
            attributes={**attributes, f"{SLUG}.operation": operation, f"{SLUG}.route": route},
        )
        return RequestTrace(self, span)

    def attempt_span(self, parent: Span, operation: str, attempt: Attempt) -> None:
        """Record an attempt that has ended, with the times it really took."""
        if self._telemetry is None:
            return
        ended = time.time_ns()
        provider = self._providers[attempt.provider]
        attributes: dict[str, AttributeValue] = {
            attr.GEN_AI_OPERATION_NAME: _OPERATIONS[operation],
            attr.GEN_AI_PROVIDER_NAME: _PROVIDER_NAMES[provider.type],
            attr.GEN_AI_REQUEST_MODEL: attempt.model,
            f"{SLUG}.provider": attempt.provider,
            f"{SLUG}.attempt": attempt.number,
            f"{SLUG}.called": attempt.called,
            f"{SLUG}.outcome": attempt.outcome,
        }
        span = self._telemetry.tracer.start_span(
            f"{operation} {attempt.model}",
            context=set_span_in_context(parent),
            kind=SpanKind.CLIENT,
            attributes=attributes,
            start_time=ended - int(max(attempt.seconds, 0.0) * 1e9),
        )
        if attempt.outcome != "ok":
            _mark_failed(span, attempt.outcome)
        span.end(end_time=ended)

    def shutdown(self) -> None:
        """Send what is waiting. This blocks for up to the exporter's time limit."""
        if self._telemetry is not None:
            self._telemetry.shutdown()
            activate(None)


class RequestTrace:
    def __init__(self, tracing: Tracing, span: Span | None) -> None:
        self._tracing = tracing
        self._span = span

    @property
    def trace_id(self) -> str | None:
        if self._span is None:
            return None
        context = self._span.get_span_context()
        # Invalid when OpenTelemetry is switched off, for example by OTEL_SDK_DISABLED.
        return f"{context.trace_id:032x}" if context.is_valid else None

    def attempt(self, operation: str, attempt: Attempt) -> None:
        if self._span is not None:
            self._tracing.attempt_span(self._span, operation, attempt)

    def end(self, attributes: Mapping[str, AttributeValue], *, error: str | None) -> None:
        if self._span is None:
            return
        for name, value in attributes.items():
            self._span.set_attribute(name, value)
        if error is not None:
            _mark_failed(self._span, error)
        self._span.end()


def _mark_failed(span: Span, error: str) -> None:
    span.set_attribute("error.type", error)
    span.set_status(Status(StatusCode.ERROR, error))

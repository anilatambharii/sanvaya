"""Send spans to one configured OTLP/HTTP address, and nowhere else.

OpenTelemetry's own HTTP exporter also reads headers, certificates and plug-ins from
environment variables, and proxies and netrc logins through ``requests``. This one uses only
what the configuration file says, with the same rules as calls to providers: certificates are
verified, redirects are not followed and the environment is ignored. A batch is sent once;
if that fails it is dropped, with a warning.
"""

import logging
import ssl
from collections.abc import Mapping, Sequence

import httpx
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from pydantic import SecretStr

from sanvaya import __version__
from sanvaya._brand import SLUG

logger = logging.getLogger(__name__)


class HttpSpanExporter(SpanExporter):
    def __init__(
        self,
        url: str,
        *,
        headers: Mapping[str, SecretStr],
        ca_context: ssl.SSLContext | None,
        timeout_seconds: float,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._url = url
        self._headers = dict(headers)
        self._client = httpx.Client(
            verify=ca_context if ca_context is not None else True,
            follow_redirects=False,
            trust_env=False,
            timeout=timeout_seconds,
            transport=transport,
            headers={"User-Agent": f"{SLUG}/{__version__}"},
        )

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        headers = {name: value.get_secret_value() for name, value in self._headers.items()}
        headers["Content-Type"] = "application/x-protobuf"
        try:
            response = self._client.post(
                self._url, content=encode_spans(spans).SerializeToString(), headers=headers
            )
        except (httpx.HTTPError, RuntimeError) as exc:  # RuntimeError: already shut down
            logger.warning(
                "%d spans were dropped: the collector could not be reached (%s)",
                len(spans),
                type(exc).__name__,
            )
            return SpanExportResult.FAILURE
        if not response.is_success:
            logger.warning(
                "%d spans were dropped: the collector answered with status %d",
                len(spans),
                response.status_code,
            )
            return SpanExportResult.FAILURE
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        self._client.close()

    def force_flush(self, timeout_millis: int = 30000) -> bool:  # noqa: ARG002
        return True  # nothing is held here

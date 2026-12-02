"""Settings for traces and Agent Passports."""

from enum import StrEnum
from typing import Annotated, Self

from pydantic import Field, StringConstraints, field_validator, model_validator

from sanvaya._brand import SLUG
from sanvaya.config.base import FilePath, SecretRef, StrictModel
from sanvaya.config.network import check_endpoint_url, is_cleartext_remote

HeaderName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9-]{1,64}$")]
# These describe the request body itself, which the exporter sets.
_RESERVED_HEADERS = frozenset(
    {"content-type", "content-length", "content-encoding", "host", "transfer-encoding"}
)


class TelemetryConfig(StrictModel):
    """Where to send traces. Without this section no trace leaves the process."""

    # The full OTLP/HTTP address for traces, which usually ends in /v1/traces.
    traces_url: str
    allow_insecure_http: bool = False
    ca_bundle: FilePath | None = None
    # Extra headers, such as a collector's access token. Each value is a secret reference.
    headers: dict[HeaderName, SecretRef] = Field(default_factory=dict)
    service_name: Annotated[str, StringConstraints(min_length=1, max_length=128)] = SLUG
    timeout_seconds: Annotated[float, Field(gt=0, le=60)] = 5

    @field_validator("traces_url")
    @classmethod
    def _safe_url(cls, value: str) -> str:
        check_endpoint_url(value)
        return value

    @model_validator(mode="after")
    def _rules(self) -> Self:
        if is_cleartext_remote(self.traces_url) and not self.allow_insecure_http:
            raise ValueError(
                "traces_url must use https://, unless the host is loopback or a trusted "
                "collector sets allow_insecure_http: true"
            )
        names = [name.lower() for name in self.headers]
        if len(set(names)) != len(names):
            raise ValueError("a header is listed twice")
        if _RESERVED_HEADERS.intersection(names):
            raise ValueError("headers must not set the content type, length, encoding or host")
        return self


class PassportContent(StrEnum):
    REDACTED = "redacted"
    HASH_ONLY = "hash_only"


class PassportConfig(StrictModel):
    """What an Agent Passport keeps of a request. Passports are written when there is a store."""

    # 'redacted' keeps the request with known keys and some personal data patterns removed.
    content: PassportContent = PassportContent.REDACTED

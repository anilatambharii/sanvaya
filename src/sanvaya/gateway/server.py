"""Run the application with Uvicorn, over HTTPS when TLS is built in."""

import logging
import ssl
from collections.abc import Callable

import uvicorn

from sanvaya.audit import AuditChain
from sanvaya.config.models import TlsMode
from sanvaya.config.settings import Settings
from sanvaya.exposure import (
    SERVER_STOPPED,
    ApprovalStore,
    ExposureError,
    ExposureGuard,
    listen_address,
    needs_approval,
    record_in_chain,
    surface_of,
)
from sanvaya.gateway.app import create_app
from sanvaya.gateway.timeouts import protocol_with
from sanvaya.store import StoreError

logger = logging.getLogger(__name__)

# How long requests in progress may continue after an approval ends.
SHUTDOWN_GRACE_SECONDS = 5


class Server(uvicorn.Server):
    """A Uvicorn server that stops when its exposure approval no longer holds."""

    def __init__(
        self,
        config: uvicorn.Config,
        exposure: ExposureGuard | None,
        chain: AuditChain | None = None,
    ) -> None:
        super().__init__(config)
        self.exposure = exposure
        self.chain = chain
        self.stop_reason: str | None = None

    async def on_tick(self, counter: int) -> bool:
        if self.exposure is not None and self.stop_reason is None:
            self.stop_reason = self.exposure.problem()
            if self.stop_reason is not None:
                self.should_exit = True
                self._log_stop(self.exposure, self.stop_reason)
        return await super().on_tick(counter)

    def _log_stop(self, exposure: ExposureGuard, reason: str) -> None:
        # Stopping matters more than either record of it.
        try:
            exposure.store.record("server_stopped", exposure.approval, detail=reason)
        except OSError:
            logger.exception("the exposure log could not be written")
        if self.chain is None:
            return
        try:
            record_in_chain(self.chain, SERVER_STOPPED, exposure.approval, detail=reason)
        except StoreError:
            logger.exception("the audit chain could not be written")


def build_server(settings: Settings, approvals: ApprovalStore | None = None) -> Server:
    """Build the server, or raise ``ExposureError`` if it needs an approval it does not have."""
    server = settings.config.server
    exposure = None
    if needs_approval(settings):
        if approvals is None:
            raise ExposureError("there is no approval")
        exposure = ExposureGuard(approvals, surface_of(settings))
    return Server(
        uvicorn.Config(
            create_app(settings, exposure),
            host=server.host,
            port=server.port,
            ssl_context_factory=_context_factory(settings.tls_context),
            access_log=False,  # request lines can carry data that must not be logged
            proxy_headers=False,  # no forwarded header is trusted
            server_header=False,
            ws="none",
            http=protocol_with(
                server.header_timeout_seconds,
                server.body_timeout_seconds,
                server.max_connections,
                0 if server.tls.mode is TlsMode.PROXY else server.max_connections_per_address,
                server.write_timeout_seconds,
            ),
            timeout_graceful_shutdown=None if exposure is None else SHUTDOWN_GRACE_SECONDS,
        ),
        exposure,
        None if settings.audit_path is None else AuditChain(settings.audit_path),
    )


def _context_factory(
    context: ssl.SSLContext | None,
) -> Callable[[uvicorn.Config, Callable[[], ssl.SSLContext]], ssl.SSLContext] | None:
    """Hand Uvicorn the context that was already validated, instead of letting it build one."""
    if context is None:
        return None
    return lambda _config, _default: context


def base_url(settings: Settings) -> str:
    server = settings.config.server
    scheme = "https" if settings.tls_context else "http"
    return f"{scheme}://{listen_address(server.host, server.port)}"

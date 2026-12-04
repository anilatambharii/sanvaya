"""Time limits on reading a request, which Uvicorn does not have.

Uvicorn waits as long as a client likes to finish a request line, the headers or the body, even
before any key has been checked. A client that sends one byte a minute holds a connection for
ever. These limits close such a connection with a ``408``.

- The **header limit** runs from the first byte of a request (or from the connection, for the first
  request) until the headers are complete.
- The **body limit** runs from the end of the headers until the whole body has arrived.

The **connection limits** refuse a connection beyond `max_connections`, or beyond the share of one
address, with a `503`. The **write limit** drops a client that leaves its output buffer full, which
means it is not reading what it was sent.

None of these limits a response, a stream that is being sent, or a connection that is idle between
requests: Uvicorn's own keep-alive timeout does the last.
"""

import asyncio

import h11
from uvicorn.protocols.http.h11_impl import H11Protocol, RequestResponseCycle

_TIMEOUT_RESPONSE = (
    b"HTTP/1.1 408 Request Timeout\r\n"
    b"content-type: application/json\r\n"
    b"connection: close\r\n"
    b"content-length: %d\r\n\r\n%s"
)
_BUSY_RESPONSE = (
    b"HTTP/1.1 503 Service Unavailable\r\nconnection: close\r\ncontent-length: 0\r\n\r\n"
)
_TIMEOUT_BODY = (
    b'{"error":{"message":"The request was not received in time.",'
    b'"type":"invalid_request_error","code":"request_timeout"}}'
)


class TimedProtocol(H11Protocol):
    """Uvicorn's HTTP/1.1 protocol with a time limit on reading each request."""

    header_timeout: float = 20.0
    body_timeout: float = 120.0
    max_connections: int = 1000
    max_per_address: int = 0  # 0 means no limit
    write_timeout: float = 60.0

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]
        self._header_timer: asyncio.TimerHandle | None = None
        self._body_timer: asyncio.TimerHandle | None = None
        self._write_timer: asyncio.TimerHandle | None = None

    def connection_made(self, transport: asyncio.Transport) -> None:  # type: ignore[override]
        super().connection_made(transport)
        if len(self.connections) > self.max_connections:
            transport.write(_BUSY_RESPONSE)
            transport.close()
            return
        if self.max_per_address and self._from_this_address() > self.max_per_address:
            transport.write(_BUSY_RESPONSE)
            transport.close()
            return
        self._arm_header_timer()

    def _from_this_address(self) -> int:
        client = self.client
        if client is None:
            return 0
        return sum(
            1
            for other in self.connections
            if isinstance(other, TimedProtocol) and other.client and other.client[0] == client[0]
        )

    def pause_writing(self) -> None:
        # The output buffer is full, which means the client is not reading. A client that slowly
        # reads starts and stops this over and over; one that has stopped leaves it paused.
        super().pause_writing()
        if self._write_timer is None:
            self._write_timer = self.loop.call_later(self.write_timeout, self._stop_writing)

    def resume_writing(self) -> None:
        super().resume_writing()
        if self._write_timer is not None:
            self._write_timer.cancel()
            self._write_timer = None

    def _stop_writing(self) -> None:
        self._write_timer = None
        if not self.transport.is_closing():
            self.transport.abort()  # close() would wait for the client to read what is left

    def connection_lost(self, exc: Exception | None) -> None:
        self._cancel_timers()
        if self._write_timer is not None:
            self._write_timer.cancel()
            self._write_timer = None
        super().connection_lost(exc)

    def data_received(self, data: bytes) -> None:
        super().data_received(data)
        state = self.conn.their_state
        if state is h11.IDLE:
            # Headers are still incomplete. The first bytes of a later request on this
            # connection start the clock here.
            self._arm_header_timer()
            return
        self._cancel(header=True)
        if state is h11.SEND_BODY:
            self._arm_body_timer()
        else:
            self._cancel(header=False)

    def _arm_header_timer(self) -> None:
        if self._header_timer is None:
            self._header_timer = self.loop.call_later(self.header_timeout, self._give_up)

    def _arm_body_timer(self) -> None:
        if self._body_timer is None:
            self._body_timer = self.loop.call_later(self.body_timeout, self._give_up)

    def _cancel(self, *, header: bool) -> None:
        timer = self._header_timer if header else self._body_timer
        if timer is not None:
            timer.cancel()
        if header:
            self._header_timer = None
        else:
            self._body_timer = None

    def _cancel_timers(self) -> None:
        self._cancel(header=True)
        self._cancel(header=False)

    def _give_up(self) -> None:
        self._header_timer = self._body_timer = None
        if self.transport.is_closing():
            return
        cycle: RequestResponseCycle | None = self.cycle
        answering = cycle is not None and cycle.response_started and not cycle.response_complete
        if not answering:
            self.transport.write(_TIMEOUT_RESPONSE % (len(_TIMEOUT_BODY), _TIMEOUT_BODY))
        self.transport.close()


def protocol_with(
    header_seconds: float,
    body_seconds: float,
    max_connections: int = 1000,
    max_per_address: int = 0,
    write_seconds: float = 60.0,
) -> type[TimedProtocol]:
    """A protocol class with these limits, in the form Uvicorn's ``http`` setting takes."""
    return type(
        "TimedProtocol",
        (TimedProtocol,),
        {
            "header_timeout": float(header_seconds),
            "body_timeout": float(body_seconds),
            "max_connections": max_connections,
            "max_per_address": max_per_address,
            "write_timeout": float(write_seconds),
        },
    )

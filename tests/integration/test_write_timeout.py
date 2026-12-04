"""A client that stops reading its response is disconnected, on a real socket."""

import socket
import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest
import uvicorn

from sanvaya.gateway.timeouts import protocol_with

CHUNK = b"x" * (1024 * 1024)
CHUNKS = 200  # 200 MiB, far more than any buffer between the two ends
WRITE_LIMIT = 1


async def big(scope: Any, receive: Any, send: Any) -> None:
    if scope["type"] != "http":
        return
    await send({"type": "http.response.start", "status": 200, "headers": []})
    for number in range(CHUNKS):
        await send({"type": "http.response.body", "body": CHUNK, "more_body": number < CHUNKS - 1})


async def small(scope: Any, receive: Any, send: Any) -> None:
    if scope["type"] != "http":
        return
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok"})


@pytest.fixture
def server_port(free_port: int) -> Iterator[int]:
    async def app(scope: Any, receive: Any, send: Any) -> None:
        await (small if scope.get("path") == "/small" else big)(scope, receive, send)

    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=free_port,
        http=protocol_with(20, 120, 1000, 0, WRITE_LIMIT),
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started:
        assert thread.is_alive()
        assert time.monotonic() < deadline
        time.sleep(0.02)
    yield free_port
    server.should_exit = True
    thread.join(timeout=20)


def request(port: int, path: str) -> socket.socket:
    sock = socket.create_connection(("127.0.0.1", port), timeout=20)
    sock.sendall(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode())
    return sock


def test_a_client_that_does_not_read_is_dropped_before_the_answer_is_sent(
    server_port: int,
) -> None:
    sock = request(server_port, "/big")
    try:
        time.sleep(WRITE_LIMIT + 3)  # reads nothing, while the server's buffer fills
        received = 0
        try:
            while True:
                chunk = sock.recv(1024 * 1024)
                if not chunk:
                    break
                received += len(chunk)
        except (ConnectionResetError, ConnectionAbortedError):
            pass
    finally:
        sock.close()
    assert received < len(CHUNK) * CHUNKS  # cut off, not sent in full


def test_a_client_that_reads_slowly_but_steadily_is_not_dropped(server_port: int) -> None:
    sock = request(server_port, "/small")
    try:
        time.sleep(WRITE_LIMIT + 2)  # a short answer fits in the buffer: nothing to stall on
        assert sock.recv(4096).startswith(b"HTTP/1.1 200")
    finally:
        sock.close()

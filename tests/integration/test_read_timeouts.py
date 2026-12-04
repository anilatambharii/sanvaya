"""A client that sends a request too slowly is cut off, on a real server and real sockets.

Everything is on 127.0.0.1. The limits are one and two seconds here, so that the tests are quick.
"""

import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from sanvaya.config import load_settings
from sanvaya.gateway import build_server
from support import ENV, WriteConfig

HEADER_LIMIT = 1
BODY_LIMIT = 2
POST = b"POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1\r\n"


@pytest.fixture
def port(write_config: WriteConfig, free_port: int) -> Iterator[int]:
    server_config = {
        "host": "127.0.0.1",
        "port": free_port,
        "header_timeout_seconds": HEADER_LIMIT,
        "body_timeout_seconds": BODY_LIMIT,
    }
    server = build_server(load_settings(write_config(server=server_config), ENV))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started:
        assert thread.is_alive(), "the server stopped during start-up"
        assert time.monotonic() < deadline, "the server did not start"
        time.sleep(0.02)
    yield free_port
    server.should_exit = True
    thread.join(timeout=20)


def connect(port: int) -> socket.socket:
    sock = socket.create_connection(("127.0.0.1", port), timeout=10)
    sock.settimeout(10)
    return sock


def read_until_closed(sock: socket.socket) -> tuple[bytes, float]:
    """What the server sent before it closed the connection, and how long that took."""
    started = time.monotonic()
    received = b""
    while True:
        try:
            chunk = sock.recv(4096)
        except (ConnectionResetError, ConnectionAbortedError):
            break
        if not chunk:
            break
        received += chunk
    return received, time.monotonic() - started


def get_health(port: int) -> bytes:
    with connect(port) as sock:
        sock.sendall(b"GET /healthz HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        return read_until_closed(sock)[0]


def test_headers_that_never_finish_are_cut_off(port: int) -> None:
    with connect(port) as sock:
        sock.sendall(POST + b"X-Slow: ")
        answer, seconds = read_until_closed(sock)
    assert answer.startswith(b"HTTP/1.1 408")
    assert b"request_timeout" in answer
    assert HEADER_LIMIT - 0.5 <= seconds < HEADER_LIMIT + 4


def test_a_connection_that_sends_nothing_is_closed(port: int) -> None:
    with connect(port) as sock:
        answer, seconds = read_until_closed(sock)
    assert answer.startswith(b"HTTP/1.1 408")
    assert HEADER_LIMIT - 0.5 <= seconds < HEADER_LIMIT + 4


def test_a_drip_of_header_bytes_does_not_restart_the_clock(port: int) -> None:
    with connect(port) as sock:
        started = time.monotonic()
        sock.sendall(POST)
        try:
            while time.monotonic() - started < HEADER_LIMIT + 3:
                sock.sendall(b"X")
                time.sleep(0.3)
        except OSError:
            pass  # the server closed the connection, which is what is expected
        answer, _ = read_until_closed(sock)
    assert time.monotonic() - started < HEADER_LIMIT + 3.5
    assert answer.startswith(b"HTTP/1.1 408") or answer == b""


def test_a_body_that_never_finishes_is_cut_off(port: int) -> None:
    with connect(port) as sock:
        sock.sendall(POST + b"Content-Type: application/json\r\nContent-Length: 100\r\n\r\n{")
        answer, seconds = read_until_closed(sock)
    assert answer.startswith(b"HTTP/1.1 408")
    assert BODY_LIMIT - 0.5 <= seconds < BODY_LIMIT + 4


def test_a_later_request_on_the_same_connection_is_limited_too(port: int) -> None:
    with connect(port) as sock:
        sock.sendall(b"GET /healthz HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        first = b""
        while b'"status"' not in first:
            first += sock.recv(4096)
        assert first.startswith(b"HTTP/1.1 200")
        sock.sendall(b"GET /healthz HTTP/1.1\r\nHost: ")
        answer, seconds = read_until_closed(sock)
    assert answer.startswith(b"HTTP/1.1 408")
    assert seconds < HEADER_LIMIT + 4


def test_slow_clients_do_not_stop_a_normal_request(port: int) -> None:
    slow = [connect(port) for _ in range(30)]
    try:
        for sock in slow:
            sock.sendall(POST + b"X-Slow: ")
        assert get_health(port).startswith(b"HTTP/1.1 200")
        time.sleep(HEADER_LIMIT + 2)
        assert all(read_until_closed(sock)[0].startswith(b"HTTP/1.1 408") for sock in slow)
    finally:
        for sock in slow:
            sock.close()
    assert get_health(port).startswith(b"HTTP/1.1 200")


def test_a_request_inside_the_limits_is_not_cut_off(port: int) -> None:
    body = b'{"model":"nothing","messages":[]}'
    head = POST + b"Content-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(body)
    with connect(port) as sock:
        sock.sendall(head + body[:5])
        time.sleep(0.5)
        sock.sendall(body[5:])
        answer = sock.recv(4096)
    assert not answer.startswith(b"HTTP/1.1 408")
    assert answer.startswith(b"HTTP/1.1 4")  # refused for its content, after being read in full


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("header_timeout_seconds", 0),
        ("header_timeout_seconds", 301),
        ("body_timeout_seconds", 0),
        ("body_timeout_seconds", 3601),
    ],
)
def test_the_limits_have_bounds(
    name: str, value: int, write_config: WriteConfig, tmp_path: Path
) -> None:
    with pytest.raises(Exception, match=name):
        load_settings(write_config(server={name: value}), ENV)


@pytest.fixture
def small_port(write_config: WriteConfig, free_port: int) -> Iterator[int]:
    server_config = {"host": "127.0.0.1", "port": free_port, "max_connections": 3}
    server = build_server(load_settings(write_config(server=server_config), ENV))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started:
        assert thread.is_alive(), "the server stopped during start-up"
        assert time.monotonic() < deadline, "the server did not start"
        time.sleep(0.02)
    yield free_port
    server.should_exit = True
    thread.join(timeout=20)


def test_a_connection_beyond_the_limit_is_refused_and_a_freed_slot_is_reused(
    small_port: int,
) -> None:
    held = [connect(small_port) for _ in range(3)]
    try:
        for sock in held:
            sock.sendall(b"GET /healthz HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
            assert sock.recv(4096).startswith(b"HTTP/1.1 200")
        with connect(small_port) as extra:  # not sent anything: the answer comes at once
            refused, _ = read_until_closed(extra)
        assert refused.startswith(b"HTTP/1.1 503")
        held.pop().close()
        time.sleep(0.5)
        assert get_health(small_port).startswith(b"HTTP/1.1 200")
    finally:
        for sock in held:
            sock.close()


@pytest.mark.parametrize("value", [0, 100_001])
def test_the_connection_limit_has_bounds(value: int, write_config: WriteConfig) -> None:
    with pytest.raises(Exception, match="max_connections"):
        load_settings(write_config(server={"max_connections": value}), ENV)


@pytest.fixture
def per_address_port(write_config: WriteConfig, free_port: int) -> Iterator[int]:
    server_config = {"host": "127.0.0.1", "port": free_port, "max_connections_per_address": 2}
    server = build_server(load_settings(write_config(server=server_config), ENV))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started:
        assert thread.is_alive(), "the server stopped during start-up"
        assert time.monotonic() < deadline, "the server did not start"
        time.sleep(0.02)
    yield free_port
    server.should_exit = True
    thread.join(timeout=20)


def test_one_address_cannot_use_more_than_its_share_of_connections(per_address_port: int) -> None:
    held = [connect(per_address_port) for _ in range(2)]
    try:
        for sock in held:
            sock.sendall(b"GET /healthz HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
            assert sock.recv(4096).startswith(b"HTTP/1.1 200")
        with connect(per_address_port) as extra:
            refused, _ = read_until_closed(extra)
        assert refused.startswith(b"HTTP/1.1 503")
        held.pop().close()
        time.sleep(0.5)
        assert get_health(per_address_port).startswith(b"HTTP/1.1 200")
    finally:
        for sock in held:
            sock.close()


@pytest.mark.parametrize(
    "setting",
    [
        {"max_connections_per_address": 0},
        {"max_connections_per_address": 100_001},
        {"write_timeout_seconds": 0},
        {"write_timeout_seconds": 3601},
    ],
)
def test_the_new_limits_have_bounds(setting: dict[str, int], write_config: WriteConfig) -> None:
    with pytest.raises(Exception, match=next(iter(setting))):
        load_settings(write_config(server=setting), ENV)

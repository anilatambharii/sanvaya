"""A real server stops when its approval ends.

Proxy mode needs an approval even on loopback, so this never listens beyond this machine.
"""

import json
import threading
import time
from datetime import timedelta
from pathlib import Path

import pytest

from sanvaya.config import load_settings
from sanvaya.exposure import ApprovalStore, new_approval, surface_of, utc_now
from sanvaya.gateway import base_url, build_server
from sanvaya.gateway.server import Server
from support import ENV, WriteConfig, client_key_entry, fetch


def start(
    write_config: WriteConfig, tmp_path: Path, port: int, lifetime: timedelta
) -> tuple[Server, threading.Thread, ApprovalStore, str]:
    server_config = {"host": "127.0.0.1", "port": port, "tls": {"mode": "proxy"}}
    path = write_config(server=server_config, client_keys=[client_key_entry()])
    settings = load_settings(path, ENV)
    store = ApprovalStore(tmp_path / "state", path)
    store.save(
        new_approval(
            surface_of(settings),
            approved_by="test",
            os_user="test",
            reason="test",
            now=utc_now(),
            lifetime=lifetime,
        )
    )
    server = build_server(settings, store)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started:
        assert thread.is_alive(), "the server stopped during start-up"
        assert time.monotonic() < deadline, "the server did not start"
        time.sleep(0.02)
    return server, thread, store, base_url(settings)


def assert_stopped(thread: threading.Thread, url: str) -> None:
    thread.join(timeout=20)
    assert not thread.is_alive(), "the server kept running"
    with pytest.raises(OSError, match=r".*"):
        fetch(f"{url}/healthz")


def stop_entry(store: ApprovalStore) -> dict[str, str]:
    last = store.log_path.read_text("utf-8").splitlines()[-1]
    entry: dict[str, str] = json.loads(last)
    return entry


def test_revoking_stops_a_running_server(
    write_config: WriteConfig, tmp_path: Path, free_port: int
) -> None:
    server, thread, store, url = start(write_config, tmp_path, free_port, timedelta(hours=1))
    try:
        assert fetch(f"{url}/healthz")[0] == 200
        store.revoke("test")
        assert_stopped(thread, url)
    finally:
        server.should_exit = True
    assert server.stop_reason == "there is no approval"
    assert stop_entry(store)["event"] == "server_stopped"


def test_expiry_stops_a_running_server(
    write_config: WriteConfig, tmp_path: Path, free_port: int
) -> None:
    server, thread, store, url = start(write_config, tmp_path, free_port, timedelta(seconds=3))
    try:
        assert_stopped(thread, url)
    finally:
        server.should_exit = True
    assert server.stop_reason is not None
    assert "expired" in server.stop_reason
    assert stop_entry(store)["event"] == "server_stopped"


def test_the_server_stops_even_if_the_log_cannot_be_written(
    write_config: WriteConfig, tmp_path: Path, free_port: int
) -> None:
    server, thread, store, url = start(write_config, tmp_path, free_port, timedelta(hours=1))
    try:
        store.log_path.unlink()
        store.log_path.mkdir()
        store.path.unlink()
        assert_stopped(thread, url)
    finally:
        server.should_exit = True

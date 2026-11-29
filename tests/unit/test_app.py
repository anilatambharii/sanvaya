"""Endpoints and client authentication."""

import asyncio
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from sanvaya.config import load_settings
from sanvaya.gateway import create_app
from support import CLIENT_KEY, ENV, PROVIDER_KEY, WriteConfig, client_key_entry


class Client:
    """Call the application in process, without a socket."""

    def __init__(self, app: FastAPI) -> None:
        self._app = app

    def request(
        self, method: str, path: str, headers: dict[str, str] | None = None
    ) -> httpx.Response:
        async def send() -> httpx.Response:
            transport = httpx.ASGITransport(app=self._app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://127.0.0.1:8080"
            ) as http:
                return await http.request(method, path, headers=headers)

        return asyncio.run(send())

    def get(self, path: str, headers: dict[str, str] | None = None) -> httpx.Response:
        return self.request("GET", path, headers)


def client(write_config: WriteConfig, **overrides: Any) -> Client:
    return Client(create_app(load_settings(write_config(**overrides), ENV)))


def ids(response: Any) -> list[str]:
    return [model["id"] for model in response.json()["data"]]


def test_health(write_config: WriteConfig) -> None:
    response = client(write_config).get("/healthz")
    assert (response.status_code, response.json()) == (200, {"status": "ok"})


def test_models_come_from_config(write_config: WriteConfig) -> None:
    response = client(write_config).get("/v1/models")
    assert response.json()["object"] == "list"
    assert ids(response) == ["fast", "smart"]
    assert response.json()["data"][0] == {
        "id": "fast",
        "object": "model",
        "created": 0,
        "owned_by": "sanvaya",
    }
    assert "model-a" not in response.text  # provider model names are not exposed


@pytest.mark.parametrize(
    "authorization",
    [None, "", "Bearer", "Bearer wrong", f"Basic {CLIENT_KEY}", CLIENT_KEY,
     f"Bearer {PROVIDER_KEY}", f"Bearer {CLIENT_KEY}x"],
)  # fmt: skip
def test_models_need_a_valid_client_key(
    write_config: WriteConfig, authorization: str | None
) -> None:
    headers = {} if authorization is None else {"Authorization": authorization}
    app = client(write_config, client_keys=[client_key_entry()])
    response = app.get("/v1/models", headers=headers)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json()["error"]["code"] == "invalid_api_key"
    assert CLIENT_KEY not in response.text


@pytest.mark.parametrize("scheme", ["Bearer", "bearer"])
def test_valid_key(write_config: WriteConfig, scheme: str) -> None:
    app = client(write_config, client_keys=[client_key_entry()])
    response = app.get("/v1/models", headers={"Authorization": f"{scheme} {CLIENT_KEY}"})
    assert ids(response) == ["fast", "smart"]


def test_a_key_sees_only_its_routes(write_config: WriteConfig) -> None:
    app = client(write_config, client_keys=[client_key_entry(routes=["smart"])])
    response = app.get("/v1/models", headers={"Authorization": f"Bearer {CLIENT_KEY}"})
    assert ids(response) == ["smart"]


def test_health_needs_no_key(write_config: WriteConfig) -> None:
    assert client(write_config, client_keys=[client_key_entry()]).get("/healthz").status_code == 200


@pytest.mark.parametrize("host", ["attacker.example", "127.0.0.1.nip.io", "192.168.1.4:8080"])
def test_without_keys_foreign_host_names_are_refused(write_config: WriteConfig, host: str) -> None:
    response = client(write_config).get("/v1/models", headers={"Host": host})
    assert response.status_code == 421
    assert response.json()["error"]["code"] == "misdirected_request"


@pytest.mark.parametrize("host", ["localhost:8080", "[::1]:8080", "127.0.0.1"])
def test_without_keys_loopback_host_names_work(write_config: WriteConfig, host: str) -> None:
    assert client(write_config).get("/v1/models", headers={"Host": host}).status_code == 200


@pytest.mark.parametrize("origin", ["https://attacker.example", "null", "http://[broken", ""])
def test_without_keys_foreign_origins_are_refused(write_config: WriteConfig, origin: str) -> None:
    response = client(write_config).get("/v1/models", headers={"Origin": origin})
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden_origin"


@pytest.mark.parametrize("origin", ["http://localhost:3000", "http://127.0.0.1", "http://[::1]:5"])
def test_without_keys_local_origins_work(write_config: WriteConfig, origin: str) -> None:
    assert client(write_config).get("/v1/models", headers={"Origin": origin}).status_code == 200


def test_with_keys_any_host_name_and_origin_work(write_config: WriteConfig) -> None:
    app = client(write_config, client_keys=[client_key_entry()])
    headers = {
        "Host": "gateway.example",
        "Origin": "https://app.example",
        "Authorization": f"Bearer {CLIENT_KEY}",
    }
    assert app.get("/v1/models", headers=headers).status_code == 200


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json", "/nope"])
def test_nothing_else_is_served(write_config: WriteConfig, path: str) -> None:
    response = client(write_config).get(path)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_wrong_method(write_config: WriteConfig) -> None:
    response = client(write_config).request("POST", "/v1/models")
    assert response.status_code == 405
    assert response.json()["error"]["code"] == "http_error"

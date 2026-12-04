"""Nothing beyond this machine without an approval. Nothing here listens on a socket."""

import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from sanvaya.config import load_settings
from sanvaya.config.settings import Settings
from sanvaya.exposure import (
    MAX_LIFETIME,
    ApprovalStore,
    ExposureError,
    ExposureGuard,
    Surface,
    listen_address,
    needs_approval,
    new_approval,
    surface_of,
)
from sanvaya.gateway import build_server, create_app
from support import CLIENT_KEY, ENV, Certificates, WriteConfig, client_key_entry

NOW = datetime(2026, 1, 1, tzinfo=UTC)
PROXY = {"tls": {"mode": "proxy"}}


@pytest.fixture
def state_dir(tmp_path: Path) -> Path:
    return tmp_path / "state"


def exposed(write_config: WriteConfig, **overrides: Any) -> Settings:
    values: dict[str, Any] = {"server": PROXY, "client_keys": [client_key_entry()], **overrides}
    return load_settings(write_config(**values), ENV)


def store_for(state_dir: Path, tmp_path: Path) -> ApprovalStore:
    return ApprovalStore(state_dir, tmp_path / "sanvaya.yaml")


def grant(
    store: ApprovalStore,
    surface: Surface,
    *,
    now: datetime = NOW,
    lifetime: timedelta = timedelta(hours=1),
) -> None:
    store.save(
        new_approval(
            surface,
            approved_by="A Person",
            os_user="user",
            reason="test",
            now=now,
            lifetime=lifetime,
        )
    )


def events(store: ApprovalStore) -> list[str]:
    return [json.loads(line)["event"] for line in store.log_path.read_text("utf-8").splitlines()]


class Clock:
    def __init__(self) -> None:
        self.wall = NOW
        self.elapsed = 0.0

    def advance(self, seconds: float, *, wall: float | None = None) -> None:
        self.elapsed += seconds
        self.wall += timedelta(seconds=seconds if wall is None else wall)

    def guard(self, store: ApprovalStore, surface: Surface) -> ExposureGuard:
        return ExposureGuard(store, surface, now=lambda: self.wall, monotonic=lambda: self.elapsed)


@pytest.mark.parametrize(
    ("host", "mode", "expected"),
    [
        ("127.0.0.1", "off", False),
        ("localhost", "off", False),
        ("127.0.0.1", "proxy", True),
        ("0.0.0.0", "proxy", True),
        ("192.168.1.10", "proxy", True),
        ("::", "proxy", True),
    ],
)
def test_what_needs_approval(
    host: str, mode: str, expected: bool, write_config: WriteConfig
) -> None:
    settings = exposed(write_config, server={"host": host, "tls": {"mode": mode}})
    assert needs_approval(settings) is expected


def test_builtin_tls_on_loopback_needs_none_but_beyond_it_does(
    write_config: WriteConfig, certificates: Certificates
) -> None:
    tls = {
        "mode": "builtin",
        "cert_file": str(certificates.cert),
        "key_file": str(certificates.key),
    }
    assert not needs_approval(exposed(write_config, server={"tls": tls}))
    remote = exposed(write_config, server={"host": "0.0.0.0", "tls": tls})
    assert needs_approval(remote)
    digest = surface_of(remote).certificate_sha256
    assert digest is not None
    assert len(digest) == 64
    with pytest.raises(ExposureError):
        build_server(remote)


def test_surface_spells_out_routes_and_holds_no_key(write_config: WriteConfig) -> None:
    surface = surface_of(exposed(write_config))
    assert surface.client_keys[0].routes == ("fast", "smart")
    assert CLIENT_KEY not in surface.model_dump_json()


def test_nothing_is_built_without_an_approval(
    write_config: WriteConfig, state_dir: Path, tmp_path: Path
) -> None:
    settings = exposed(write_config)
    with pytest.raises(ExposureError, match="not approved"):
        create_app(settings)
    with pytest.raises(ExposureError, match="no approval"):
        build_server(settings)
    with pytest.raises(ExposureError, match="no approval"):
        build_server(settings, store_for(state_dir, tmp_path))


def test_a_guard_for_other_settings_is_refused(
    write_config: WriteConfig, state_dir: Path, tmp_path: Path
) -> None:
    store = store_for(state_dir, tmp_path)
    approved = exposed(write_config)
    grant(store, surface_of(approved))
    guard = Clock().guard(store, surface_of(approved))
    other = exposed(write_config, server={**PROXY, "port": 9999})
    with pytest.raises(ExposureError, match="not approved"):
        create_app(other, guard)


@pytest.mark.parametrize(
    ("change", "named"),
    [
        ({"server": {**PROXY, "port": 9999}}, "port"),
        ({"server": {**PROXY, "host": "0.0.0.0"}}, "host"),
        ({"client_keys": [client_key_entry(routes=["fast"])]}, "client_keys"),
        ({"client_keys": [client_key_entry(name="other")]}, "client_keys"),
        ({"client_keys": [client_key_entry(team="other")]}, "client_keys"),
    ],
)
def test_a_change_voids_the_approval(
    change: dict[str, Any],
    named: str,
    write_config: WriteConfig,
    state_dir: Path,
    tmp_path: Path,
) -> None:
    store = store_for(state_dir, tmp_path)
    grant(store, surface_of(exposed(write_config)))
    verdict = store.check(surface_of(exposed(write_config, **change)), NOW)
    assert verdict.problem == f"these changed since the approval: {named}"


def _agent(**changes: Any) -> dict[str, Any]:
    from agents import EXAMPLE  # noqa: PLC0415

    return {
        "name": "refunds",
        "route": "fast",
        "tools": f"{EXAMPLE / 'tools.py'}:build_tools",
        "capabilities": ["orders:read"],
        "policy": {
            "pack": str(EXAMPLE / "policy"),
            "query": "data.sanvaya_example.refunds.decision",
            "limits": {},
        },
        **changes,
    }


@pytest.mark.parametrize(
    ("change", "named"),
    [
        ({"client_keys": [client_key_entry()]}, "client_keys"),
        ({"agents": [_agent(capabilities=["orders:read", "refunds:paper_issue"])]}, "agents"),
        ({"agents": [_agent(route="smart")]}, "agents"),
        ({"agents": [_agent(verifier_route="smart")]}, "agents"),
    ],
)
def test_what_a_key_or_an_agent_can_reach_voids_the_approval(
    change: dict[str, Any],
    named: str,
    write_config: WriteConfig,
    state_dir: Path,
    tmp_path: Path,
) -> None:
    store_config = {"store": {"sqlite_path": str(tmp_path / "s.db")}}
    base = {
        **store_config,
        "client_keys": [client_key_entry(agents=["refunds"])],
        "agents": [_agent()],
    }
    store = store_for(state_dir, tmp_path)
    grant(store, surface_of(exposed(write_config, **base)))
    changed = {**base, **change}
    verdict = store.check(surface_of(exposed(write_config, **changed)), NOW)
    assert verdict.problem is not None and named in verdict.problem


@pytest.mark.parametrize("field", ["machine", "certificate_sha256", "tls_mode"])
def test_other_parts_are_covered_too(
    field: str, write_config: WriteConfig, state_dir: Path, tmp_path: Path
) -> None:
    store = store_for(state_dir, tmp_path)
    surface = surface_of(exposed(write_config))
    grant(store, surface)
    changed = surface.model_copy(update={field: "different"})
    assert store.check(changed, NOW).problem == f"these changed since the approval: {field}"


def test_a_new_route_voids_a_key_that_may_use_every_route(
    write_config: WriteConfig, state_dir: Path, tmp_path: Path
) -> None:
    store = store_for(state_dir, tmp_path)
    settings = exposed(write_config)
    grant(store, surface_of(settings))
    extra = {"model": "new", "targets": [{"provider": "openai", "model": "model-c"}]}
    routes = [route.model_dump() for route in settings.config.routes]
    changed = exposed(write_config, routes=[*routes, extra])
    assert store.check(surface_of(changed), NOW).problem is not None


def test_expiry_and_future_dates(
    write_config: WriteConfig, state_dir: Path, tmp_path: Path
) -> None:
    store = store_for(state_dir, tmp_path)
    surface = surface_of(exposed(write_config))
    grant(store, surface)
    assert store.check(surface, NOW + timedelta(minutes=59)).problem is None
    assert "expired" in str(store.check(surface, NOW + timedelta(hours=1)).problem)
    assert "future" in str(store.check(surface, NOW - timedelta(hours=1)).problem)


@pytest.mark.parametrize("lifetime", [timedelta(0), MAX_LIFETIME + timedelta(seconds=1)])
def test_lifetime_is_limited(lifetime: timedelta, write_config: WriteConfig) -> None:
    surface = surface_of(exposed(write_config))
    with pytest.raises(ValueError, match="at most 90 days"):
        new_approval(surface, approved_by="a", os_user="u", reason="r", now=NOW, lifetime=lifetime)


@pytest.mark.parametrize(
    "tamper",
    [
        lambda data: data["surface"].update(port=1),
        lambda data: data.update(expires_at="2126-01-01T00:00:00Z"),
        lambda data: data.update(approved_by="  "),
        lambda data: data.update(extra=True),
        lambda data: data.update(method="none"),
    ],
)
def test_an_edited_file_is_not_trusted(
    tamper: Any, write_config: WriteConfig, state_dir: Path, tmp_path: Path
) -> None:
    store = store_for(state_dir, tmp_path)
    surface = surface_of(exposed(write_config))
    grant(store, surface)
    data = json.loads(store.path.read_text("utf-8"))
    tamper(data)
    store.path.write_text(json.dumps(data), "utf-8")
    verdict = store.check(surface, NOW)
    assert verdict.approval is None
    assert "not valid" in str(verdict.problem)


@pytest.mark.skipif(os.name == "nt", reason="POSIX file permissions")
def test_a_file_others_can_change_is_not_trusted(
    write_config: WriteConfig, state_dir: Path, tmp_path: Path
) -> None:
    store = store_for(state_dir, tmp_path)
    surface = surface_of(exposed(write_config))
    grant(store, surface)
    store.path.chmod(0o666)
    assert "other users can change" in str(store.check(surface, NOW).problem)


def test_approvals_may_not_live_in_a_repository(write_config: WriteConfig, tmp_path: Path) -> None:
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    store = store_for(tmp_path / "repo" / "state", tmp_path)
    surface = surface_of(exposed(write_config))
    assert "outside any Git repository" in str(store.check(surface, NOW).problem)
    with pytest.raises(ExposureError, match="outside any Git repository"):
        grant(store, surface)
    assert not (tmp_path / "repo" / "state").exists()


def test_an_approval_is_for_one_configuration_path(
    write_config: WriteConfig, state_dir: Path, tmp_path: Path
) -> None:
    surface = surface_of(exposed(write_config))
    grant(store_for(state_dir, tmp_path), surface)
    elsewhere = ApprovalStore(state_dir, tmp_path / "copy.yaml")
    assert elsewhere.check(surface, NOW).problem == "there is no approval"


def test_state_dir_comes_from_the_environment_or_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    default = ApprovalStore.from_environment({}, tmp_path / "c.yaml")
    assert default.path.parent == (tmp_path / "home" / ".sanvaya").resolve()
    chosen = ApprovalStore.from_environment(
        {"SANVAYA_STATE_DIR": str(tmp_path / "s")}, tmp_path / "c.yaml"
    )
    assert chosen.path.parent == (tmp_path / "s").resolve()


def test_every_approval_and_revocation_is_logged(
    write_config: WriteConfig, state_dir: Path, tmp_path: Path
) -> None:
    store = store_for(state_dir, tmp_path)
    surface = surface_of(exposed(write_config))
    assert not store.revoke("someone")
    grant(store, surface)
    assert store.revoke("someone")
    assert store.check(surface, NOW).problem == "there is no approval"
    assert events(store) == ["approved", "revoked"]
    assert CLIENT_KEY not in store.log_path.read_text("utf-8")


def test_no_approval_if_it_cannot_be_logged(
    write_config: WriteConfig, state_dir: Path, tmp_path: Path
) -> None:
    store = store_for(state_dir, tmp_path)
    store.log_path.mkdir(parents=True)  # a directory cannot be appended to
    with pytest.raises(ExposureError, match="could not be saved"):
        grant(store, surface_of(exposed(write_config)))
    assert not store.path.exists()


def test_revoking_works_even_if_logging_fails(
    write_config: WriteConfig, state_dir: Path, tmp_path: Path
) -> None:
    store = store_for(state_dir, tmp_path)
    grant(store, surface_of(exposed(write_config)))
    store.log_path.unlink()
    store.log_path.mkdir()
    with pytest.raises(ExposureError, match="did not complete"):
        store.revoke("someone")
    assert not store.path.exists()


def test_guard_notices_expiry_even_if_the_clock_is_turned_back(
    write_config: WriteConfig, state_dir: Path, tmp_path: Path
) -> None:
    store = store_for(state_dir, tmp_path)
    surface = surface_of(exposed(write_config))
    grant(store, surface)
    clock = Clock()
    guard = clock.guard(store, surface)
    clock.advance(3599, wall=0)
    assert guard.problem() is None
    clock.advance(1, wall=0)
    assert guard.problem() == "the approval expired"


def test_guard_notices_revocation_and_stays_stopped(
    write_config: WriteConfig, state_dir: Path, tmp_path: Path
) -> None:
    store = store_for(state_dir, tmp_path)
    surface = surface_of(exposed(write_config))
    grant(store, surface)
    clock = Clock()
    guard = clock.guard(store, surface)
    store.revoke("someone")
    assert guard.problem() is None  # not re-read within the same second
    clock.advance(1)
    assert guard.problem() == "there is no approval"
    grant(store, surface)
    clock.advance(5)
    assert guard.problem() == "there is no approval"


def test_guard_accepts_a_renewal_made_while_running(
    write_config: WriteConfig, state_dir: Path, tmp_path: Path
) -> None:
    store = store_for(state_dir, tmp_path)
    surface = surface_of(exposed(write_config))
    grant(store, surface)
    clock = Clock()
    guard = clock.guard(store, surface)
    grant(store, surface, lifetime=timedelta(hours=5))
    clock.advance(2)
    assert guard.problem() is None
    clock.advance(2 * 3600)
    assert guard.problem() is None


def test_requests_are_refused_once_the_approval_ends(
    write_config: WriteConfig, state_dir: Path, tmp_path: Path
) -> None:
    store = store_for(state_dir, tmp_path)
    settings = exposed(write_config)
    grant(store, surface_of(settings))
    clock = Clock()
    app = create_app(settings, clock.guard(store, surface_of(settings)))

    def get(path: str) -> httpx.Response:
        async def send() -> httpx.Response:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://gateway") as client:
                return await client.get(path, headers={"Authorization": f"Bearer {CLIENT_KEY}"})

        return asyncio.run(send())

    assert get("/v1/models").status_code == 200
    clock.advance(3600)
    for path in ("/v1/models", "/healthz"):
        response = get(path)
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "exposure_not_approved"


@pytest.mark.parametrize(("host", "expected"), [("10.0.0.1", "10.0.0.1:8080"), ("::", "[::]:8080")])
def test_listen_address(host: str, expected: str) -> None:
    assert listen_address(host, 8080) == expected


@pytest.mark.parametrize(
    "change",
    [
        {"server": {**PROXY, "max_request_bytes": 100 * 1024 * 1024}},
        {
            "providers": {
                "openai": {
                    "type": "openai",
                    "api_key": {"env": "OPENAI_API_KEY"},
                    "base_url": "https://other.example/v1",
                }
            }
        },
        {
            "routes": [
                {"model": "fast", "targets": [{"provider": "openai", "model": "other-model"}]}
            ]
        },
        {
            "routes": [
                {
                    "model": "fast",
                    "targets": [{"provider": "openai", "model": "model-a"}],
                    "retries": 5,
                }
            ]
        },
    ],
    ids=["request-size", "provider-address", "route-target", "route-retries"],
)
def test_settings_that_decide_what_a_caller_can_do_void_the_approval(
    change: dict[str, Any], write_config: WriteConfig, state_dir: Path, tmp_path: Path
) -> None:
    store = store_for(state_dir, tmp_path)
    base = {"routes": [{"model": "fast", "targets": [{"provider": "openai", "model": "model-a"}]}]}
    grant(store, surface_of(exposed(write_config, **base)))
    verdict = store.check(surface_of(exposed(write_config, **{**base, **change})), NOW)
    assert verdict.problem is not None
    assert verdict.problem.startswith("these changed since the approval:")


@pytest.mark.parametrize(
    "change",
    [
        {"grant": {"max_cost": 1_000_000}},
        {"stop": {"max_iterations": 99}},
        {"policy": {"limits": {"refund_approval_threshold": 1_000_000}}},
        {"context_sources": [f"{__file__}:extra"]},
    ],
    ids=["grant-cost", "stop-limit", "policy-limit", "context-source"],
)
def test_an_agents_limits_and_grant_void_the_approval(
    change: dict[str, Any], write_config: WriteConfig, state_dir: Path, tmp_path: Path
) -> None:
    base = {
        "store": {"sqlite_path": str(tmp_path / "s.db")},
        "client_keys": [client_key_entry(agents=["refunds"])],
        "agents": [_agent()],
    }
    store = store_for(state_dir, tmp_path)
    grant(store, surface_of(exposed(write_config, **base)))
    changed = {**base, "agents": [_agent(**change)]}
    verdict = store.check(surface_of(exposed(write_config, **changed)), NOW)
    assert verdict.problem is not None and "agents" in verdict.problem


def test_rotating_a_keys_secret_does_not_void_the_approval(
    write_config: WriteConfig, state_dir: Path, tmp_path: Path
) -> None:
    # Deliberate: a key's value is not part of the approval, so that rotating keys needs none.
    store = store_for(state_dir, tmp_path)
    grant(store, surface_of(exposed(write_config)))
    rotated = {**ENV, "APP_KEY": "rotated-key-" + "z" * 40}
    changed = load_settings(write_config(server=PROXY, client_keys=[client_key_entry()]), rotated)
    assert changed.client_keys[0].digest != exposed(write_config).client_keys[0].digest
    assert store.check(surface_of(changed), NOW).problem is None


def test_a_revoked_approval_cannot_be_put_back_from_a_copy(
    write_config: WriteConfig, state_dir: Path, tmp_path: Path
) -> None:
    store = store_for(state_dir, tmp_path)
    surface = surface_of(exposed(write_config))
    grant(store, surface)
    copy = store.path.read_bytes()
    store.revoke("someone")
    store.path.write_bytes(copy)
    assert store.check(surface, NOW).problem == "this approval was revoked"
    grant(store, surface)  # a new approval has a new id and is accepted
    assert store.check(surface, NOW).problem is None


def test_the_approval_prompt_shows_agents_and_what_else_is_covered(
    write_config: WriteConfig, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from sanvaya.cli.expose import _show  # noqa: PLC0415

    settings = exposed(
        write_config,
        store={"sqlite_path": str(tmp_path / "s.db")},
        client_keys=[client_key_entry(agents=["refunds"])],
        agents=[_agent()],
    )
    _show(surface_of(settings))
    shown = capsys.readouterr().out
    assert "may run agents: refunds" in shown
    assert "agent:       refunds, route fast" in shown
    assert "may be granted: orders:read" in shown
    assert "does not cover a key's secret value" in shown


_PRICE = {
    "provider": "openai",
    "model": "model-a",
    "input_usd_per_million": 1,
    "output_usd_per_million": 2,
}
_BUDGET = {"name": "cap", "route": "fast", "period": "total", "limit_usd": 5}


def _spending(tmp_path: Path, **changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "routes": [{"model": "fast", "targets": [{"provider": "openai", "model": "model-a"}]}],
        "store": {"sqlite_path": str(tmp_path / "s.db")},
        "prices": [_PRICE],
        "budgets": [_BUDGET],
        "passports": {"content": "hash_only"},
        "telemetry": {"traces_url": "https://collector.example/v1/traces"},
    }
    return {**base, **changes}


@pytest.mark.parametrize(
    "change",
    [
        lambda t: {"budgets": []},
        lambda t: {"budgets": [{**_BUDGET, "limit_usd": 5000}]},
        lambda t: {"prices": [{**_PRICE, "input_usd_per_million": 0}]},
        lambda t: {"passports": {"content": "redacted"}},
        lambda t: {"telemetry": {"traces_url": "https://elsewhere.example/v1/traces"}},
        lambda t: {"store": {"sqlite_path": str(t / "other.db")}},
    ],
    ids=["budget-removed", "budget-raised", "price-zeroed", "passports", "telemetry", "store"],
)
def test_spending_passports_telemetry_and_store_void_the_approval(
    change: Any, write_config: WriteConfig, state_dir: Path, tmp_path: Path
) -> None:
    store = store_for(state_dir, tmp_path)
    grant(store, surface_of(exposed(write_config, **_spending(tmp_path))))
    changed = _spending(tmp_path, **change(tmp_path))
    verdict = store.check(surface_of(exposed(write_config, **changed)), NOW)
    assert verdict.problem is not None
    assert "settings_sha256" in verdict.problem


def test_pointing_a_key_at_another_secret_voids_the_approval(
    write_config: WriteConfig, state_dir: Path, tmp_path: Path
) -> None:
    # Rotating a value is free (see above), but a different place to read the secret is a change.
    store = store_for(state_dir, tmp_path)
    grant(store, surface_of(exposed(write_config)))
    env = {**ENV, "OTHER_KEY": CLIENT_KEY}
    entry = client_key_entry(secret={"env": "OTHER_KEY"})
    changed = load_settings(write_config(server=PROXY, client_keys=[entry]), env)
    verdict = store.check(surface_of(changed), NOW)
    assert verdict.problem is not None and "settings_sha256" in verdict.problem


def test_an_approval_others_could_change_is_still_revoked_by_id(
    write_config: WriteConfig,
    state_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = store_for(state_dir, tmp_path)
    surface = surface_of(exposed(write_config))
    grant(store, surface)
    approval_id = store.current().approval_id  # type: ignore[union-attr]
    monkeypatch.setattr("sanvaya.exposure.store.is_writable_by_others", lambda _path: True)
    assert store.current() is None  # refused when read
    assert store.revoke("tester")
    assert approval_id in store.revoked_path.read_text(encoding="utf-8").split()
    assert events(store)[-1] == "revoked"


def test_an_approval_that_belongs_to_another_user_is_refused(
    write_config: WriteConfig,
    state_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = store_for(state_dir, tmp_path)
    surface = surface_of(exposed(write_config))
    grant(store, surface)
    assert store.check(surface, NOW).problem is None
    monkeypatch.setattr("sanvaya.exposure.store.owned_by_someone_else", lambda _path: True)
    problem = store.check(surface, NOW).problem
    assert problem is not None and "belongs to another user" in problem


def test_a_keys_limit_on_running_requests_voids_the_approval(
    write_config: WriteConfig, state_dir: Path, tmp_path: Path
) -> None:
    store = store_for(state_dir, tmp_path)
    grant(store, surface_of(exposed(write_config)))
    changed = {"client_keys": [client_key_entry(max_concurrent_requests=1000)]}
    verdict = store.check(surface_of(exposed(write_config, **changed)), NOW)
    assert verdict.problem is not None and "client_keys" in verdict.problem

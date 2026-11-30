"""The short-lived store for tool conversations: its limits are the point."""

from sanvaya.providers.toolstate import ToolStateStore


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


def key(name: str) -> tuple[str, str, tuple[str, ...]]:
    return "provider", "model", (name,)


def store(clock: Clock | None = None, limit: int = 10) -> ToolStateStore:
    return ToolStateStore(ttl_seconds=100, max_bytes_per_team=limit, clock=clock or Clock())


def test_values_expire_and_use_renews_them() -> None:
    clock = Clock()
    held = store(clock)
    held.put("t", key("a"), b"aa")
    held.put("t", key("b"), b"bb")
    clock.now = 99
    assert held.get("t", key("a")) == b"aa"
    clock.now = 100
    assert held.get("t", key("b")) is None
    clock.now = 198
    assert held.get("t", key("a")) == b"aa"
    clock.now = 298
    assert held.get("t", key("a")) is None


def test_expired_data_of_every_team_is_removed_on_any_use() -> None:
    clock = Clock()
    held = store(clock)
    held.put("quiet", key("a"), b"private")
    clock.now = 100
    held.get("busy", key("b"))
    assert held._teams == {}  # gone, not only unreachable


def test_a_team_makes_room_only_from_its_own_oldest_data() -> None:
    held = store(limit=10)
    held.put("other", key("z"), b"z" * 10)
    held.put("t", key("a"), b"aaaa")
    held.put("t", key("b"), b"bbbb")
    assert held.get("t", key("a")) == b"aaaa"  # now the most recently used
    held.put("t", key("c"), b"cccc")
    assert held.get("t", key("b")) is None
    assert held.get("t", key("a")) == b"aaaa"
    assert held.get("t", key("c")) == b"cccc"
    assert held.get("other", key("z")) == b"z" * 10


def test_replacing_a_value_does_not_count_it_twice() -> None:
    held = store(limit=10)
    held.put("t", key("a"), b"a" * 6)
    held.put("t", key("b"), b"b" * 4)
    held.put("t", key("a"), b"A" * 6)
    assert held.get("t", key("b")) == b"b" * 4


def test_a_value_larger_than_the_limit_is_not_kept_and_costs_nothing_else() -> None:
    held = store(limit=10)
    held.put("t", key("small"), b"s")
    held.put("t", key("big"), b"b" * 11)
    assert held.get("t", key("big")) is None
    assert held.get("t", key("small")) == b"s"


def test_teams_cannot_read_each_other() -> None:
    held = store()
    held.put("t", key("a"), b"mine")
    held.put(None, key("a"), b"local")
    assert held.get("u", key("a")) is None
    assert held.get("t", key("a")) == b"mine"
    assert held.get(None, key("a")) == b"local"

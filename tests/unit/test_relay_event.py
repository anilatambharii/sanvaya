"""A provider's event reaches the client as events that every line reader reads the same way."""

import pytest

from sanvaya.gateway.relay import _event


@pytest.mark.parametrize("separator", ["\n", "\r", "\r\n"])
def test_each_line_of_a_providers_event_is_its_own_data_line(separator: str) -> None:
    sent = _event(f'{{"a": 1,{separator}"b": 2}}').decode()
    lines = sent.split("\n")
    # No carriage return is left to start a line that has no 'data:' in front of it.
    assert "\r" not in sent
    assert lines == ['data: {"a": 1,', 'data: "b": 2}', "", ""]


def test_a_plain_event_is_one_data_line() -> None:
    assert _event('{"a": 1}') == b'data: {"a": 1}\n\n'

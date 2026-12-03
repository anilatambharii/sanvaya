"""A configuration error says which line it is on and what a misspelt key probably meant."""

from pathlib import Path

import pytest

from sanvaya.config.errors import ConfigError
from sanvaya.config.loader import load_config

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "sanvaya.yaml"


def problems(tmp_path: Path, old: str, new: str) -> list[str]:
    path = tmp_path / "sanvaya.yaml"
    path.write_text(EXAMPLE.read_text(encoding="utf-8").replace(old, new, 1), encoding="utf-8")
    with pytest.raises(ConfigError) as raised:
        load_config(path)
    return list(raised.value.problems)


def test_a_misspelt_top_level_key_gets_a_line_and_a_suggestion(tmp_path: Path) -> None:
    shown = problems(tmp_path, "\nroutes:", "\nroutez:")
    assert any("routez: Extra inputs are not permitted (line " in item for item in shown)
    assert any("did you mean 'routes'?" in item for item in shown)


def test_a_misspelt_nested_key_gets_a_line_and_a_suggestion(tmp_path: Path) -> None:
    shown = problems(tmp_path, "    api_key:", "    api_keyy:")
    assert any(
        item.startswith("providers.openai.api_keyy:") and "did you mean 'api_key'?" in item
        for item in shown
    )


def test_a_key_with_no_close_name_gets_a_line_but_no_guess(tmp_path: Path) -> None:
    shown = problems(tmp_path, "\nroutes:", "\nqqqqqqqq:")
    extra = next(item for item in shown if item.startswith("qqqqqqqq:"))
    assert "line " in extra
    assert "did you mean" not in extra


def test_the_line_is_the_one_the_key_is_on(tmp_path: Path) -> None:
    shown = problems(tmp_path, "\nroutes:", "\nroutez:")
    extra = next(item for item in shown if item.startswith("routez:"))
    lines = EXAMPLE.read_text(encoding="utf-8").splitlines()
    expected = next(number for number, text in enumerate(lines, 1) if text.startswith("routes:"))
    assert f"line {expected}" in extra


def test_no_value_from_the_file_is_in_the_message(tmp_path: Path) -> None:
    path = tmp_path / "sanvaya.yaml"
    path.write_text("version: 0\nsecretish_value_zzz: hunter2hunter2\n", encoding="utf-8")
    with pytest.raises(ConfigError) as raised:
        load_config(path)
    assert "hunter2hunter2" not in str(raised.value)

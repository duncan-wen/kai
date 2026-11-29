"""`.env` 載入規則：shell 優先於 .env，啟動與 /reload-config 一致。"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from loguru import logger

from core import config


@pytest.fixture
def warnings() -> Iterator[list[str]]:
    msgs: list[str] = []
    sink = logger.add(lambda m: msgs.append(m.record["message"]), level="WARNING")
    yield msgs
    logger.remove(sink)


def _write_env(tmp_path: Path, text: str) -> str:
    p = tmp_path / ".env"
    p.write_text(text, encoding="utf-8")
    return str(p)


def test_shell_wins_over_dotenv_and_warns_without_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, warnings: list[str]
) -> None:
    monkeypatch.setattr(config, "_SHELL_ENV", frozenset({"KAI_T_KEY"}))
    monkeypatch.setenv("KAI_T_KEY", "from-shell")
    config._load_dotenv(_write_env(tmp_path, "KAI_T_KEY=from-dotenv\n"))

    assert os.environ["KAI_T_KEY"] == "from-shell"
    assert any("KAI_T_KEY" in m for m in warnings)
    assert not any("from-shell" in m or "from-dotenv" in m for m in warnings)


def test_same_value_in_shell_and_dotenv_does_not_warn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, warnings: list[str]
) -> None:
    monkeypatch.setattr(config, "_SHELL_ENV", frozenset({"KAI_T_KEY"}))
    monkeypatch.setenv("KAI_T_KEY", "same")
    config._load_dotenv(_write_env(tmp_path, "KAI_T_KEY=same\n"))

    assert warnings == []


def test_reload_picks_up_changed_dotenv_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "_SHELL_ENV", frozenset())
    monkeypatch.delenv("KAI_T_KEY", raising=False)
    path = _write_env(tmp_path, "KAI_T_KEY=v1\n")
    config._load_dotenv(path)
    assert os.environ["KAI_T_KEY"] == "v1"

    # .env 載入的變數不算 shell 的：改 .env 後重新載入要拿到新值
    _write_env(tmp_path, "KAI_T_KEY=v2\n")
    config._load_dotenv(path)
    assert os.environ["KAI_T_KEY"] == "v2"
    monkeypatch.delenv("KAI_T_KEY")

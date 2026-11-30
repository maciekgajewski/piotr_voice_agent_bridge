"""CLI fail-closed behaviour when production config is incomplete."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from test_config import GROK_TOML, _write_dir

from piotr_voice_agent_bridge.__main__ import main


def test_main_missing_grok_key_exits_2(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    _write_dir(tmp_path, GROK_TOML)
    caplog.set_level(logging.ERROR, logger="piotr_voice_agent_bridge")
    with pytest.raises(SystemExit) as caught:
        main(["--config-dir", str(tmp_path)])
    assert caught.value.code == 2
    assert "config error: missing secret GROK_WEBHOOK_KEY" in caplog.text


def test_main_missing_config_dir_exits_2(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    missing = tmp_path / "no-such-config"
    caplog.set_level(logging.ERROR, logger="piotr_voice_agent_bridge")
    with pytest.raises(SystemExit) as caught:
        main(["--config-dir", str(missing)])
    assert caught.value.code == 2
    assert "config error:" in caplog.text
    assert "config directory does not exist" in caplog.text


def test_main_invalid_encoding_exits_2(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    _write_dir(tmp_path, GROK_TOML, "GROK_WEBHOOK_KEY=secret-value\n")
    (tmp_path / "config.toml").write_bytes(b"backend = \xff")
    caplog.set_level(logging.ERROR, logger="piotr_voice_agent_bridge")
    with pytest.raises(SystemExit) as caught:
        main(["--config-dir", str(tmp_path)])
    assert caught.value.code == 2
    assert "config error:" in caplog.text
    assert "config.toml is not valid UTF-8" in caplog.text
    assert "\xff" not in caplog.text

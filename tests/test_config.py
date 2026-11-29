import os
import stat
from pathlib import Path

import pytest

from piotr_voice_agent_bridge.config import (
    CONFIG_FILENAME,
    PRODUCTION_CONFIG_DIRNAME,
    AppConfig,
    ConfigError,
    Secret,
    load_config,
    production_config_dir,
)

UNIQUE_SECRET = "test-only-secret-value-not-for-production"


def _write_env(directory: Path, content: str, name: str = "secrets.env", mode: int = 0o600) -> Path:
    path = directory / name
    path.write_text(content, encoding="utf-8")
    path.chmod(mode)
    return path


def _write_config(directory: Path, content: str) -> Path:
    path = directory / CONFIG_FILENAME
    path.write_text(content, encoding="utf-8")
    return path


def test_load_fake_backend_without_secrets(tmp_path: Path) -> None:
    _write_config(tmp_path, 'backend = "fake"\n')
    config = load_config(tmp_path)
    assert config.backend == "fake"
    assert config.grok_webhook is None
    assert config.openclaw is None


def test_load_grok_webhook_settings(tmp_path: Path) -> None:
    _write_config(
        tmp_path,
        """
backend = "grok_webhook"

[grok_webhook]
webhook_url = "https://example.invalid/webhook"
""",
    )
    _write_env(tmp_path, f"GROK_WEBHOOK_KEY={UNIQUE_SECRET}\n")
    config = load_config(tmp_path)
    assert config.backend == "grok_webhook"
    assert config.grok_webhook is not None
    assert config.grok_webhook.webhook_url == "https://example.invalid/webhook"
    assert config.grok_webhook.api_key.get_secret_value() == UNIQUE_SECRET
    assert UNIQUE_SECRET not in repr(config)
    assert UNIQUE_SECRET not in str(config)
    assert UNIQUE_SECRET not in repr(config.grok_webhook.api_key)
    assert UNIQUE_SECRET not in str(config.grok_webhook.api_key)
    assert os.environ.get("GROK_WEBHOOK_KEY") != UNIQUE_SECRET


def test_load_openclaw_defaults_and_secret(tmp_path: Path) -> None:
    _write_config(tmp_path, 'backend = "openclaw"\n')
    _write_env(tmp_path, f"OPENCLAW_TOKEN={UNIQUE_SECRET}\n")
    config = load_config(tmp_path)
    assert config.backend == "openclaw"
    assert config.openclaw is not None
    assert config.openclaw.base_url == "http://127.0.0.1:18789"
    assert config.openclaw.model == "openclaw/voice"
    assert config.openclaw.timeout_seconds == 85
    assert config.openclaw.api_key.get_secret_value() == UNIQUE_SECRET
    assert UNIQUE_SECRET not in repr(config)
    assert UNIQUE_SECRET not in str(config)


def test_openclaw_rejects_non_loopback_url(tmp_path: Path) -> None:
    _write_config(
        tmp_path,
        """
backend = "openclaw"

[openclaw]
base_url = "http://example.invalid:18789"
""",
    )
    _write_env(tmp_path, f"OPENCLAW_TOKEN={UNIQUE_SECRET}\n")
    with pytest.raises(ConfigError, match="loopback"):
        load_config(tmp_path)


def test_grok_http_url_only_on_loopback(tmp_path: Path) -> None:
    _write_config(
        tmp_path,
        """
backend = "grok_webhook"

[grok_webhook]
webhook_url = "http://example.invalid/webhook"
""",
    )
    _write_env(tmp_path, f"GROK_WEBHOOK_KEY={UNIQUE_SECRET}\n")
    with pytest.raises(ConfigError, match="https"):
        load_config(tmp_path)


def test_grok_rejects_http_even_on_loopback(tmp_path: Path) -> None:
    _write_config(
        tmp_path,
        """
backend = "grok_webhook"

[grok_webhook]
webhook_url = "http://127.0.0.1:8752/hook"
""",
    )
    _write_env(tmp_path, f"GROK_WEBHOOK_KEY={UNIQUE_SECRET}\n")
    with pytest.raises(ConfigError, match="https"):
        load_config(tmp_path)


def test_missing_secret_is_error(tmp_path: Path) -> None:
    _write_config(
        tmp_path,
        """
backend = "grok_webhook"

[grok_webhook]
webhook_url = "https://example.invalid/webhook"
""",
    )
    with pytest.raises(ConfigError, match="GROK_WEBHOOK_KEY"):
        load_config(tmp_path)


def test_unknown_backend_is_error(tmp_path: Path) -> None:
    _write_config(tmp_path, 'backend = "slack"\n')
    with pytest.raises(ConfigError, match="backend must be"):
        load_config(tmp_path)


def test_missing_config_file_is_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="missing config.toml"):
        load_config(tmp_path)


def test_env_file_must_not_be_world_readable(tmp_path: Path) -> None:
    _write_config(tmp_path, 'backend = "fake"\n')
    path = _write_env(tmp_path, f"GROK_WEBHOOK_KEY={UNIQUE_SECRET}\n", mode=0o644)
    assert path.stat().st_mode & stat.S_IROTH
    with pytest.raises(ConfigError, match="group- or world-accessible") as exc_info:
        load_config(tmp_path)
    assert UNIQUE_SECRET not in str(exc_info.value)


def test_load_config_does_not_read_cwd_or_production_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trap = tmp_path / "cwd"
    trap.mkdir()
    (trap / ".env").write_text(f"GROK_WEBHOOK_KEY={UNIQUE_SECRET}\n", encoding="utf-8")
    (trap / "secrets.env").write_text(f"GROK_WEBHOOK_KEY={UNIQUE_SECRET}\n", encoding="utf-8")
    (trap / CONFIG_FILENAME).write_text('backend = "grok_webhook"\n', encoding="utf-8")

    isolated = tmp_path / "isolated"
    isolated.mkdir()
    _write_config(isolated, 'backend = "fake"\n')

    monkeypatch.chdir(trap)
    config = load_config(isolated)
    assert config == AppConfig(backend="fake")
    # The unique secret must not have been loaded from the working directory.
    assert UNIQUE_SECRET not in repr(config)


def test_production_config_dir_is_under_user_config_and_is_not_read() -> None:
    path = production_config_dir()
    assert path.parts[-2:] == PRODUCTION_CONFIG_DIRNAME.parts
    # Do not stat or read the production directory in tests.


def test_secret_repr_hides_value() -> None:
    secret = Secret(UNIQUE_SECRET)
    assert secret.get_secret_value() == UNIQUE_SECRET
    assert UNIQUE_SECRET not in repr(secret)
    assert UNIQUE_SECRET not in str(secret)
    assert os.getenv("GROK_WEBHOOK_KEY") != UNIQUE_SECRET


def test_backend_non_string_is_config_error(tmp_path: Path) -> None:
    _write_config(tmp_path, 'backend = ["fake"]\n')
    with pytest.raises(ConfigError, match="backend must be"):
        load_config(tmp_path)


def test_openclaw_rejects_timeout_override(tmp_path: Path) -> None:
    _write_config(
        tmp_path,
        """
backend = "openclaw"

[openclaw]
timeout_seconds = 120
""",
    )
    _write_env(tmp_path, f"OPENCLAW_TOKEN={UNIQUE_SECRET}\n")
    with pytest.raises(ConfigError, match="fixed at 85"):
        load_config(tmp_path)


def test_env_symlink_is_rejected(tmp_path: Path) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    _write_config(
        config_dir,
        """
backend = "grok_webhook"

[grok_webhook]
webhook_url = "https://example.invalid/webhook"
""",
    )
    outside = tmp_path / "outside.env"
    outside.write_text(f"GROK_WEBHOOK_KEY={UNIQUE_SECRET}\n", encoding="utf-8")
    outside.chmod(0o600)
    (config_dir / "secrets.env").symlink_to(outside)
    with pytest.raises(ConfigError, match="regular file in the config directory"):
        load_config(config_dir)

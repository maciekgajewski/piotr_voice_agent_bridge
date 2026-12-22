import os
import signal
from pathlib import Path

import pytest

from piotr_voice_agent_bridge.config import (
    DEFAULT_DEDUPE_WINDOW_S,
    DEFAULT_FILLER_INTERVAL_S,
    ConfigError,
    Secret,
    load_config,
    production_config_dir,
)

GROK_TOML = """backend = "grok_webhook"

[grok_webhook]
webhook_url = "https://example.invalid/webhook"
"""

OPENCLAW_TOML = """backend = "openclaw"
"""


def _write_dir(tmp_path: Path, toml: str, env: str | None = None, *, mode: int = 0o600) -> Path:
    tmp_path.chmod(0o700)
    (tmp_path / "config.toml").write_text(toml, encoding="utf-8")
    if env is not None:
        path = tmp_path / "secrets.env"
        path.write_text(env, encoding="utf-8")
        path.chmod(mode)
    return tmp_path


def test_load_fake_backend(tmp_path: Path) -> None:
    _write_dir(tmp_path, 'backend = "fake"\n')
    config = load_config(tmp_path)
    assert config.backend == "fake"
    assert config.grok_webhook is None
    assert config.openclaw is None


def test_missing_config_toml(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    with pytest.raises(ConfigError, match="missing config.toml"):
        load_config(tmp_path)


def test_invalid_backend(tmp_path: Path) -> None:
    _write_dir(tmp_path, 'backend = "other"\n')
    with pytest.raises(ConfigError, match="backend must be"):
        load_config(tmp_path)


def test_non_string_backend(tmp_path: Path) -> None:
    _write_dir(tmp_path, "backend = 1\n")
    with pytest.raises(ConfigError, match="backend must be"):
        load_config(tmp_path)


def test_invalid_toml(tmp_path: Path) -> None:
    _write_dir(tmp_path, "backend = \n")
    with pytest.raises(ConfigError, match="invalid config.toml"):
        load_config(tmp_path)


def test_grok_webhook_settings(tmp_path: Path) -> None:
    _write_dir(tmp_path, GROK_TOML, "GROK_WEBHOOK_KEY=secret-value\n")
    config = load_config(tmp_path)
    assert config.backend == "grok_webhook"
    assert config.grok_webhook is not None
    assert config.grok_webhook.webhook_url == "https://example.invalid/webhook"
    assert config.grok_webhook.api_key.get_secret_value() == "secret-value"


def test_missing_grok_secret(tmp_path: Path) -> None:
    _write_dir(tmp_path, GROK_TOML)
    with pytest.raises(ConfigError, match="missing secret GROK_WEBHOOK_KEY"):
        load_config(tmp_path)


def test_grok_url_must_be_https(tmp_path: Path) -> None:
    toml = """backend = "grok_webhook"

[grok_webhook]
webhook_url = "http://example.invalid/webhook"
"""
    _write_dir(tmp_path, toml, "GROK_WEBHOOK_KEY=secret-value\n")
    with pytest.raises(ConfigError, match="must be https"):
        load_config(tmp_path)


def test_url_rejects_userinfo(tmp_path: Path) -> None:
    toml = """backend = "grok_webhook"

[grok_webhook]
webhook_url = "https://user:pass@example.invalid/webhook"
"""
    _write_dir(tmp_path, toml, "GROK_WEBHOOK_KEY=secret-value\n")
    with pytest.raises(ConfigError, match="userinfo") as exc:
        load_config(tmp_path)
    assert "user:pass" not in str(exc.value)
    assert "example.invalid" not in str(exc.value)


def test_url_rejects_whitespace(tmp_path: Path) -> None:
    toml = """backend = "grok_webhook"

[grok_webhook]
webhook_url = "https://example.invalid/web hook"
"""
    _write_dir(tmp_path, toml, "GROK_WEBHOOK_KEY=secret-value\n")
    with pytest.raises(ConfigError, match="whitespace or control") as exc:
        load_config(tmp_path)
    assert "example.invalid" not in str(exc.value)


def test_url_rejects_del_character(tmp_path: Path) -> None:
    # TOML unicode escape so the file is valid; the parsed URL contains DEL.
    toml = (
        'backend = "grok_webhook"\n\n'
        "[grok_webhook]\n"
        'webhook_url = "https://example.invalid/web\\u007Fhook"\n'
    )
    _write_dir(tmp_path, toml, "GROK_WEBHOOK_KEY=secret-value\n")
    with pytest.raises(ConfigError, match="whitespace or control") as exc:
        load_config(tmp_path)
    assert "\x7f" not in str(exc.value)
    assert "example.invalid" not in str(exc.value)


def test_url_rejects_non_numeric_port(tmp_path: Path) -> None:
    toml = """backend = "grok_webhook"

[grok_webhook]
webhook_url = "https://example.invalid:abc/webhook"
"""
    _write_dir(tmp_path, toml, "GROK_WEBHOOK_KEY=secret-value\n")
    with pytest.raises(ConfigError, match="non-numeric port") as exc:
        load_config(tmp_path)
    assert "example.invalid" not in str(exc.value)
    assert ":abc" not in str(exc.value)


def test_malformed_ipv6_is_config_error_without_echo(tmp_path: Path) -> None:
    toml = """backend = "openclaw"

[openclaw]
base_url = "http://[::1"
"""
    _write_dir(tmp_path, toml, "OPENCLAW_TOKEN=token-value\n")
    with pytest.raises(ConfigError, match="is not a valid URL") as exc:
        load_config(tmp_path)
    assert "[::1" not in str(exc.value)


def test_openclaw_defaults(tmp_path: Path) -> None:
    _write_dir(tmp_path, OPENCLAW_TOML, "OPENCLAW_TOKEN=token-value\n")
    config = load_config(tmp_path)
    assert config.openclaw is not None
    assert config.openclaw.base_url == "http://127.0.0.1:18789/v1/chat/completions"
    assert config.openclaw.model == "openclaw/voice"
    assert config.openclaw.timeout_seconds == 85.0
    assert config.openclaw.session_idle_seconds == 3600.0
    assert config.openclaw.api_key.get_secret_value() == "token-value"


def test_openclaw_custom_path_is_preserved(tmp_path: Path) -> None:
    toml = """backend = "openclaw"

[openclaw]
base_url = "http://127.0.0.1:18789/custom/chat"
"""
    _write_dir(tmp_path, toml, "OPENCLAW_TOKEN=token-value\n")
    config = load_config(tmp_path)
    assert config.openclaw is not None
    assert config.openclaw.base_url == "http://127.0.0.1:18789/custom/chat"


def test_openclaw_accepts_ipv6_loopback(tmp_path: Path) -> None:
    toml = """backend = "openclaw"

[openclaw]
base_url = "http://[::1]:18789"
"""
    _write_dir(tmp_path, toml, "OPENCLAW_TOKEN=token-value\n")
    config = load_config(tmp_path)
    assert config.openclaw is not None
    assert config.openclaw.base_url == "http://[::1]:18789"


def test_openclaw_section_must_be_a_table(tmp_path: Path) -> None:
    _write_dir(tmp_path, 'backend = "openclaw"\nopenclaw = 1\n', "OPENCLAW_TOKEN=token-value\n")
    with pytest.raises(ConfigError, match="must be a table"):
        load_config(tmp_path)


def _openclaw_model_toml(model_literal: str) -> str:
    return f"""backend = "openclaw"

[openclaw]
model = {model_literal}
"""


@pytest.mark.parametrize(
    "model",
    [
        "openclaw/voice",
        "openclaw/ryszard",
        "openclaw/richard",
        "openclaw/agent-1",
        "openclaw/agent_2",
        "openclaw/A",
        "openclaw/0",
        "openclaw/" + "a" * 64,
    ],
)
def test_openclaw_model_accepts_valid_agent_ids(tmp_path: Path, model: str) -> None:
    _write_dir(tmp_path, _openclaw_model_toml(f'"{model}"'), "OPENCLAW_TOKEN=token-value\n")
    config = load_config(tmp_path)
    assert config.openclaw is not None
    assert config.openclaw.model == model
    assert config.openclaw.timeout_seconds == 85.0


@pytest.mark.parametrize(
    "model_literal",
    [
        "1",
        "true",
        "1.5",
        '["openclaw/voice"]',
        '{ id = "openclaw/voice" }',
        '""',
        '"openclaw/"',
        '"voice"',
        '"openclaw"',
        '"Openclaw/voice"',
        '"openai/voice"',
        '"openclaw:voice"',
        '"openclaw/voice/extra"',
        '"openclaw/../main"',
        '"openclaw/.."',
        '"openclaw/."',
        '"openclaw/voice other"',
        '" openclaw/voice"',
        '"openclaw/voice "',
        '"openclaw/voice\\n"',
        '"openclaw/voi\\tce"',
        '"openclaw/voi\\u0000ce"',
        '"openclaw/voice\\u007f"',
        '"openclaw/-voice"',
        '"openclaw/_voice"',
        '"openclaw/voíce"',
        '"openclaw/голос"',
        '"openclaw/١"',
        '"openclaw/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"',
    ],
)
def test_openclaw_model_rejects_invalid_values(tmp_path: Path, model_literal: str) -> None:
    _write_dir(tmp_path, _openclaw_model_toml(model_literal), "OPENCLAW_TOKEN=token-value\n")
    with pytest.raises(ConfigError, match=r"openclaw\.model must be openclaw/<agentId>") as exc:
        load_config(tmp_path)
    # The message is fixed, so no rejected value is echoed.
    assert str(exc.value) == (
        "openclaw.model must be openclaw/<agentId> with an agent id of 1-64 "
        "ASCII letters, digits, _ or -, starting with a letter or digit"
    )


def test_openclaw_custom_model_keeps_timeout_and_loopback_checks(tmp_path: Path) -> None:
    toml = """backend = "openclaw"

[openclaw]
model = "openclaw/ryszard"
timeout_seconds = 30
"""
    _write_dir(tmp_path, toml, "OPENCLAW_TOKEN=token-value\n")
    with pytest.raises(ConfigError, match="fixed at 85"):
        load_config(tmp_path)

    toml = """backend = "openclaw"

[openclaw]
model = "openclaw/ryszard"
base_url = "http://10.0.0.1:18789/v1/chat/completions"
"""
    _write_dir(tmp_path, toml, "OPENCLAW_TOKEN=token-value\n")
    with pytest.raises(ConfigError, match="loopback"):
        load_config(tmp_path)


def test_openclaw_timeout_cannot_be_overridden(tmp_path: Path) -> None:
    toml = """backend = "openclaw"

[openclaw]
timeout_seconds = 30
"""
    _write_dir(tmp_path, toml, "OPENCLAW_TOKEN=token-value\n")
    with pytest.raises(ConfigError, match="fixed at 85"):
        load_config(tmp_path)


def test_openclaw_rejects_localhost(tmp_path: Path) -> None:
    toml = """backend = "openclaw"

[openclaw]
base_url = "http://localhost:18789"
"""
    _write_dir(tmp_path, toml, "OPENCLAW_TOKEN=token-value\n")
    with pytest.raises(ConfigError, match="loopback"):
        load_config(tmp_path)


def test_openclaw_must_be_loopback(tmp_path: Path) -> None:
    toml = """backend = "openclaw"

[openclaw]
base_url = "http://10.0.0.1:18789"
"""
    _write_dir(tmp_path, toml, "OPENCLAW_TOKEN=token-value\n")
    with pytest.raises(ConfigError, match="loopback"):
        load_config(tmp_path)


def test_env_symlink_is_rejected(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    (tmp_path / "config.toml").write_text('backend = "fake"\n', encoding="utf-8")
    target = tmp_path / "real.env"
    target.write_text("GROK_WEBHOOK_KEY=secret-value\n", encoding="utf-8")
    target.chmod(0o600)
    (tmp_path / "secrets.env").symlink_to(target)
    with pytest.raises(ConfigError, match="regular file"):
        load_config(tmp_path)


def test_env_file_must_be_mode_0600(tmp_path: Path) -> None:
    _write_dir(tmp_path, 'backend = "fake"\n', "GROK_WEBHOOK_KEY=secret-value\n", mode=0o640)
    with pytest.raises(ConfigError, match="must be mode 0600"):
        load_config(tmp_path)


def test_env_file_must_not_be_world_readable(tmp_path: Path) -> None:
    _write_dir(tmp_path, 'backend = "fake"\n', "GROK_WEBHOOK_KEY=secret-value\n", mode=0o644)
    with pytest.raises(ConfigError, match="must be mode 0600"):
        load_config(tmp_path)


def test_config_dir_must_not_be_group_or_world_writable(tmp_path: Path) -> None:
    _write_dir(tmp_path, 'backend = "fake"\n')
    tmp_path.chmod(0o770)
    with pytest.raises(ConfigError, match="must not be group- or world-writable"):
        load_config(tmp_path)


def test_config_dir_must_be_owned_by_current_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_dir(tmp_path, 'backend = "fake"\n')
    other = 0 if os.geteuid() != 0 else 1
    monkeypatch.setattr(os, "geteuid", lambda: other)
    with pytest.raises(ConfigError, match="owned by the current user"):
        load_config(tmp_path)


def test_config_toml_symlink_is_rejected(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    real = tmp_path / "real.toml"
    real.write_text('backend = "fake"\n', encoding="utf-8")
    (tmp_path / "config.toml").symlink_to(real)
    with pytest.raises(ConfigError, match="must not be a symlink"):
        load_config(tmp_path)


def test_whole_line_env_comments_are_allowed(tmp_path: Path) -> None:
    env = "# a comment\nGROK_WEBHOOK_KEY=secret-value\n"
    _write_dir(tmp_path, GROK_TOML, env)
    config = load_config(tmp_path)
    assert config.grok_webhook is not None
    assert config.grok_webhook.api_key.get_secret_value() == "secret-value"


def test_inline_env_comments_are_rejected(tmp_path: Path) -> None:
    _write_dir(tmp_path, GROK_TOML, "GROK_WEBHOOK_KEY=secret-value # not a comment\n")
    with pytest.raises(ConfigError, match="inline comment"):
        load_config(tmp_path)


def test_quoted_env_value_may_contain_hash(tmp_path: Path) -> None:
    _write_dir(tmp_path, GROK_TOML, 'GROK_WEBHOOK_KEY="secret#value"\n')
    config = load_config(tmp_path)
    assert config.grok_webhook is not None
    assert config.grok_webhook.api_key.get_secret_value() == "secret#value"


def test_quoted_secret_with_trailing_comment_is_rejected(tmp_path: Path) -> None:
    _write_dir(tmp_path, GROK_TOML, 'GROK_WEBHOOK_KEY="example" # for "voice"\n')
    with pytest.raises(ConfigError, match="trailing content"):
        load_config(tmp_path)


def test_unterminated_quoted_secret_is_rejected(tmp_path: Path) -> None:
    _write_dir(tmp_path, GROK_TOML, 'GROK_WEBHOOK_KEY="secret-value\n')
    with pytest.raises(ConfigError, match="unterminated quoted value"):
        load_config(tmp_path)


def test_export_prefix_is_accepted(tmp_path: Path) -> None:
    _write_dir(tmp_path, GROK_TOML, "export GROK_WEBHOOK_KEY=secret-value\n")
    config = load_config(tmp_path)
    assert config.grok_webhook is not None
    assert config.grok_webhook.api_key.get_secret_value() == "secret-value"


def test_duplicate_secret_across_files(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    (tmp_path / "config.toml").write_text(GROK_TOML, encoding="utf-8")
    first = tmp_path / "a.env"
    second = tmp_path / "b.env"
    first.write_text("GROK_WEBHOOK_KEY=one\n", encoding="utf-8")
    second.write_text("GROK_WEBHOOK_KEY=two\n", encoding="utf-8")
    first.chmod(0o600)
    second.chmod(0o600)
    with pytest.raises(ConfigError, match="duplicate secret"):
        load_config(tmp_path)


def test_empty_secret_is_rejected(tmp_path: Path) -> None:
    _write_dir(tmp_path, GROK_TOML, "GROK_WEBHOOK_KEY=\n")
    with pytest.raises(ConfigError, match="secret value is empty"):
        load_config(tmp_path)


def test_secret_does_not_leak_in_repr() -> None:
    secret = Secret("super-secret")
    assert "super-secret" not in str(secret)
    assert "super-secret" not in repr(secret)
    assert secret.get_secret_value() == "super-secret"


def test_production_config_dir_is_under_home() -> None:
    path = production_config_dir()
    assert path == Path.home() / ".config" / "piotr_voice_agent_bridge"


def test_load_config_does_not_read_implicit_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_dir(tmp_path, 'backend = "fake"\n')
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ConfigError, match="config directory does not exist"):
        load_config(tmp_path / "missing")


def test_env_fifo_is_rejected_without_blocking(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    (tmp_path / "config.toml").write_text('backend = "fake"\n', encoding="utf-8")
    os.mkfifo(tmp_path / "secrets.env")

    def _alarm(_signum: int, _frame: object) -> None:
        raise TimeoutError("opening a FIFO .env blocked config loading")

    signal.signal(signal.SIGALRM, _alarm)
    signal.alarm(2)
    try:
        with pytest.raises(ConfigError, match="regular file"):
            load_config(tmp_path)
    finally:
        signal.alarm(0)


def test_hub_websocket_url_defaults(tmp_path: Path) -> None:
    _write_dir(tmp_path, 'backend = "fake"\n', "")
    config = load_config(tmp_path)
    assert config.hub.websocket_url == "ws://127.0.0.1:8750/ws"


def test_hub_websocket_url_custom_loopback_path_is_preserved(tmp_path: Path) -> None:
    toml = """backend = "fake"

[hub]
websocket_url = "ws://127.0.0.1:9999/custom"
"""
    _write_dir(tmp_path, toml, "")
    config = load_config(tmp_path)
    assert config.hub.websocket_url == "ws://127.0.0.1:9999/custom"


def test_hub_websocket_url_rejects_non_loopback(tmp_path: Path) -> None:
    toml = """backend = "fake"

[hub]
websocket_url = "ws://10.0.0.1:8750/ws"
"""
    _write_dir(tmp_path, toml, "")
    with pytest.raises(ConfigError, match="loopback"):
        load_config(tmp_path)


def test_dedupe_window_defaults(tmp_path: Path) -> None:
    _write_dir(tmp_path, 'backend = "fake"\n', "")
    config = load_config(tmp_path)
    assert config.bridge.dedupe_window_s == DEFAULT_DEDUPE_WINDOW_S


def test_dedupe_window_custom_value(tmp_path: Path) -> None:
    toml = """backend = "fake"

[bridge]
dedupe_window_s = 1.5
"""
    _write_dir(tmp_path, toml, "")
    config = load_config(tmp_path)
    assert config.bridge.dedupe_window_s == 1.5


def test_dedupe_window_rejects_non_positive(tmp_path: Path) -> None:
    toml = """backend = "fake"

[bridge]
dedupe_window_s = 0
"""
    _write_dir(tmp_path, toml, "")
    with pytest.raises(ConfigError, match="dedupe_window_s"):
        load_config(tmp_path)


def test_config_toml_must_be_utf8(tmp_path: Path) -> None:
    _write_dir(tmp_path, GROK_TOML, "GROK_WEBHOOK_KEY=secret-value\n")
    (tmp_path / "config.toml").write_bytes(b"backend = \xff")
    with pytest.raises(ConfigError, match="config.toml is not valid UTF-8"):
        load_config(tmp_path)


def test_secrets_env_must_be_utf8(tmp_path: Path) -> None:
    _write_dir(tmp_path, GROK_TOML, "GROK_WEBHOOK_KEY=secret-value\n")
    (tmp_path / "secrets.env").write_bytes(b"GROK_WEBHOOK_KEY=\xff\n")
    with pytest.raises(ConfigError, match="secrets.env is not valid UTF-8"):
        load_config(tmp_path)


def test_unreadable_config_directory_is_config_error(tmp_path: Path) -> None:
    _write_dir(tmp_path, 'backend = "fake"\n')
    tmp_path.chmod(0o000)
    try:
        with pytest.raises(ConfigError, match="failed to read"):
            load_config(tmp_path)
    finally:
        tmp_path.chmod(0o700)


def test_config_directory_stat_oserror_is_config_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # chmod 000 is not enough to reach the folder-stat handler: the
    # owner can still stat the directory inode, and the existing
    # unreadable-directory test is then satisfied by a later
    # ConfigError from reading config.toml. Force OSError on Path.stat
    # for this directory only.
    _write_dir(tmp_path, 'backend = "fake"\n')
    resolved = tmp_path.resolve()
    original_stat = Path.stat

    def _stat(self: Path, *, follow_symlinks: bool = True) -> os.stat_result:
        if Path(self) == resolved:
            raise OSError("stat failed")
        return original_stat(self, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(Path, "stat", _stat)
    with pytest.raises(ConfigError, match="failed to read the config directory"):
        load_config(tmp_path)


def test_huge_toml_integer_is_config_error(tmp_path: Path) -> None:
    _write_dir(tmp_path, 'backend = "fake"\nn = ' + "9" * 5000 + "\n")
    with pytest.raises(ConfigError, match="invalid config.toml"):
        load_config(tmp_path)


def test_toml_overflowerror_is_config_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tomllib

    _write_dir(tmp_path, 'backend = "fake"\n')

    def _boom(_data: str) -> object:
        raise OverflowError("too big")

    monkeypatch.setattr(tomllib, "loads", _boom)
    with pytest.raises(ConfigError, match="invalid config.toml"):
        load_config(tmp_path)


@pytest.mark.parametrize(
    ("literal", "expected"),
    [
        ("1800", 1800.0),
        ("3600", 3600.0),
        ("0.5", 0.5),
        ("7200.25", 7200.25),
    ],
)
def test_openclaw_session_idle_seconds_valid(tmp_path: Path, literal: str, expected: float) -> None:
    toml = f"""backend = "openclaw"

[openclaw]
session_idle_seconds = {literal}
"""
    _write_dir(tmp_path, toml, "OPENCLAW_TOKEN=token-value\n")
    config = load_config(tmp_path)
    assert config.openclaw is not None
    assert config.openclaw.session_idle_seconds == expected


@pytest.mark.parametrize(
    ("literal", "forbidden_echo"),
    [
        ("0", "0"),
        ("-60", "-60"),
        ("-0.5", "-0.5"),
        ("nan", "nan"),
        ("inf", "inf"),
        ("-inf", "-inf"),
        ("true", "true"),
        ("false", "false"),
        ('"3600"', "3600"),
        ('"secret-idle-value"', "secret-idle-value"),
        ("[]", "[]"),
        ("{}", "{}"),
        ("9" * 400, "99999"),
    ],
)
def test_openclaw_session_idle_seconds_invalid(
    tmp_path: Path, literal: str, forbidden_echo: str
) -> None:
    toml = f"""backend = "openclaw"

[openclaw]
session_idle_seconds = {literal}
"""
    _write_dir(tmp_path, toml, "OPENCLAW_TOKEN=token-value\n")
    with pytest.raises(ConfigError, match="openclaw.session_idle_seconds") as exc:
        load_config(tmp_path)
    assert forbidden_echo not in str(exc.value)


def test_filler_interval_defaults(tmp_path: Path) -> None:
    _write_dir(tmp_path, 'backend = "fake"\n', "")
    config = load_config(tmp_path)
    assert config.bridge.filler_interval_s == DEFAULT_FILLER_INTERVAL_S


def test_filler_interval_custom_value(tmp_path: Path) -> None:
    toml = """backend = "fake"

[bridge]
filler_interval_s = 7.5
"""
    _write_dir(tmp_path, toml, "")
    config = load_config(tmp_path)
    assert config.bridge.filler_interval_s == 7.5


def test_filler_interval_zero_disables(tmp_path: Path) -> None:
    toml = """backend = "fake"

[bridge]
filler_interval_s = 0
"""
    _write_dir(tmp_path, toml, "")
    config = load_config(tmp_path)
    assert config.bridge.filler_interval_s == 0.0


@pytest.mark.parametrize("raw_value", ["-1", "-0.1", "nan", "inf", "true", '"5"'])
def test_filler_interval_rejects_invalid(tmp_path: Path, raw_value: str) -> None:
    toml = f"""backend = "fake"

[bridge]
filler_interval_s = {raw_value}
"""
    _write_dir(tmp_path, toml, "")
    with pytest.raises(ConfigError, match="filler_interval_s"):
        load_config(tmp_path)


def test_openclaw_with_optional_grok_webhook(tmp_path: Path) -> None:
    toml = """backend = "openclaw"

[grok_webhook]
webhook_url = "https://example.invalid/webhook"
"""
    _write_dir(
        tmp_path,
        toml,
        "OPENCLAW_TOKEN=openclaw-secret\nGROK_WEBHOOK_KEY=grok-secret\n",
    )
    config = load_config(tmp_path)
    assert config.backend == "openclaw"
    assert config.openclaw is not None
    assert config.openclaw.api_key.get_secret_value() == "openclaw-secret"
    assert config.grok_webhook is not None
    assert config.grok_webhook.webhook_url == "https://example.invalid/webhook"
    assert config.grok_webhook.api_key.get_secret_value() == "grok-secret"


def test_openclaw_with_grok_webhook_missing_secret_raises(tmp_path: Path) -> None:
    toml = """backend = "openclaw"

[grok_webhook]
webhook_url = "https://example.invalid/webhook"
"""
    _write_dir(tmp_path, toml, "OPENCLAW_TOKEN=openclaw-secret\n")
    with pytest.raises(ConfigError, match="missing secret GROK_WEBHOOK_KEY"):
        load_config(tmp_path)


def test_openclaw_with_invalid_grok_webhook_raises(tmp_path: Path) -> None:
    toml = """backend = "openclaw"

[grok_webhook]
webhook_url = "http://example.invalid/webhook"
"""
    _write_dir(
        tmp_path,
        toml,
        "OPENCLAW_TOKEN=openclaw-secret\nGROK_WEBHOOK_KEY=grok-secret\n",
    )
    with pytest.raises(ConfigError, match="must be https"):
        load_config(tmp_path)


def test_openclaw_cascade_defaults(tmp_path: Path) -> None:
    _write_dir(tmp_path, OPENCLAW_TOML, "OPENCLAW_TOKEN=openclaw-secret\n")
    config = load_config(tmp_path)
    assert config.openclaw is not None
    assert config.openclaw.escalate_model == "openclaw/main"
    assert config.openclaw.escalate_leg1_timeout_s == 25.0
    assert (
        config.openclaw.error_messages["ha_unavailable"] == "Home Assistant jest teraz niedostępny."
    )
    assert config.openclaw.error_messages["timeout"] == "Przekroczono czas odpowiedzi."


def test_openclaw_escalate_model_disabled_and_same_as_model(tmp_path: Path) -> None:
    _write_dir(
        tmp_path,
        'backend = "openclaw"\n\n[openclaw]\nescalate_model = ""\n',
        "OPENCLAW_TOKEN=openclaw-secret\n",
    )
    cfg = load_config(tmp_path)
    assert cfg.openclaw is not None and cfg.openclaw.escalate_model is None

    _write_dir(
        tmp_path,
        'backend = "openclaw"\n\n[openclaw]\nmodel = "openclaw/main"\n',
        "OPENCLAW_TOKEN=openclaw-secret\n",
    )
    cfg2 = load_config(tmp_path)
    assert cfg2.openclaw is not None and cfg2.openclaw.escalate_model is None


def test_openclaw_cascade_custom_and_invalid_config(tmp_path: Path) -> None:
    toml = """backend = "openclaw"

[openclaw]
model = "openclaw/voice"
escalate_model = "openclaw/astra"
escalate_leg1_timeout_s = 12.5

[openclaw.error_messages]
ha_unavailable = "HA padło."
custom_err = "Błąd własny."
"""
    _write_dir(tmp_path, toml, "OPENCLAW_TOKEN=openclaw-secret\n")
    cfg = load_config(tmp_path)
    assert cfg.openclaw is not None
    assert cfg.openclaw.escalate_model == "openclaw/astra"
    assert cfg.openclaw.escalate_leg1_timeout_s == 12.5
    assert cfg.openclaw.error_messages["ha_unavailable"] == "HA padło."
    assert cfg.openclaw.error_messages["custom_err"] == "Błąd własny."
    assert cfg.openclaw.error_messages["timeout"] == "Przekroczono czas odpowiedzi."

    for bad in (
        'backend = "openclaw"\n[openclaw]\nescalate_model = "bad"\n',
        'backend = "openclaw"\n[openclaw]\nescalate_leg1_timeout_s = 0\n',
        'backend = "openclaw"\n[openclaw]\nescalate_leg1_timeout_s = 85\n',
        'backend = "openclaw"\n[openclaw]\nescalate_leg1_timeout_s = true\n',
        'backend = "openclaw"\n[openclaw]\nerror_messages = "bad"\n',
        'backend = "openclaw"\n[openclaw.error_messages]\nha_unavailable = "   "\n',
    ):
        _write_dir(tmp_path, bad, "OPENCLAW_TOKEN=openclaw-secret\n")
        with pytest.raises(ConfigError):
            load_config(tmp_path)

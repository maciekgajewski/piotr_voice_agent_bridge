"""Load backend selection from a config directory.

Production loads from the host config directory named in AGENTS.md. Callers
must pass that directory explicitly. Tests pass a temporary directory and
must never point this loader at the production directory.
"""

from __future__ import annotations

import stat
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

CONFIG_FILENAME = "config.toml"
BackendName = Literal["fake", "grok_webhook", "openclaw"]
_BACKENDS: frozenset[str] = frozenset(("fake", "grok_webhook", "openclaw"))
_SECRET_KEYS = frozenset(("GROK_WEBHOOK_KEY", "OPENCLAW_TOKEN"))
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})

PRODUCTION_CONFIG_DIRNAME = Path(".config") / "piotr_voice_agent_bridge"


class ConfigError(Exception):
    """The config directory, file, or secrets cannot be used."""


class Secret:
    """A secret value that never appears in str/repr."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        if not value:
            raise ConfigError("secret value is empty")
        self._value = value

    def get_secret_value(self) -> str:
        return self._value

    def __str__(self) -> str:
        return "***"

    def __repr__(self) -> str:
        return "Secret('***')"

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Secret) and self._value == other._value


@dataclass(frozen=True, slots=True)
class GrokWebhookSettings:
    webhook_url: str
    api_key: Secret


@dataclass(frozen=True, slots=True)
class OpenclawSettings:
    base_url: str
    model: str
    timeout_seconds: float
    api_key: Secret


@dataclass(frozen=True, slots=True)
class AppConfig:
    backend: BackendName
    grok_webhook: GrokWebhookSettings | None = None
    openclaw: OpenclawSettings | None = None


def production_config_dir() -> Path:
    """Return the production config directory, without reading it."""
    return Path.home() / PRODUCTION_CONFIG_DIRNAME


def _backend_name(value: object) -> BackendName:
    if value == "fake":
        return "fake"
    if value == "grok_webhook":
        return "grok_webhook"
    if value == "openclaw":
        return "openclaw"
    raise ConfigError("backend must be 'fake', 'grok_webhook' or 'openclaw'")


def load_config(directory: Path) -> AppConfig:
    """Load config.toml and *.env from ``directory`` only.

    Does not search the process working directory or any other path.
    ``*.env`` files must not be group- or world-accessible.
    """
    directory = directory.resolve()
    if not directory.is_dir():
        raise ConfigError(f"config directory does not exist: {directory}")

    config_path = directory / CONFIG_FILENAME
    if not config_path.is_file():
        raise ConfigError(f"missing {CONFIG_FILENAME} in config directory")

    try:
        raw = tomllib.loads(config_path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid {CONFIG_FILENAME}") from exc

    backend = _backend_name(raw.get("backend"))

    secrets = _load_secrets(directory)
    grok: GrokWebhookSettings | None = None
    openclaw: OpenclawSettings | None = None

    if backend == "grok_webhook":
        grok = _parse_grok(raw.get("grok_webhook"), secrets)
    elif backend == "openclaw":
        openclaw = _parse_openclaw(raw.get("openclaw"), secrets)

    return AppConfig(backend=backend, grok_webhook=grok, openclaw=openclaw)


def _load_secrets(directory: Path) -> dict[str, Secret]:
    secrets: dict[str, Secret] = {}
    env_files = sorted(
        path for path in directory.iterdir() if path.is_file() and path.suffix == ".env"
    )
    for path in env_files:
        if path.is_symlink() or path.resolve().parent != directory:
            raise ConfigError(f"{path.name} must be a regular file in the config directory")
        mode = path.stat().st_mode
        if mode & (stat.S_IRWXG | stat.S_IRWXO):
            raise ConfigError(f"{path.name} must not be group- or world-accessible")
        parsed = _parse_env_file(path)
        for key, value in parsed.items():
            if key in secrets:
                raise ConfigError(f"duplicate secret {key}")
            secrets[key] = Secret(value)
    return secrets


def _parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line_no, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            raise ConfigError(f"{path.name}:{line_no} is not KEY=VALUE")
        key, _, raw_value = line.partition("=")
        key = key.strip()
        if not key or not key.isidentifier() or key != key.upper():
            raise ConfigError(f"{path.name}:{line_no} has an invalid key")
        if key not in _SECRET_KEYS:
            continue
        value = _unquote_env_value(raw_value.strip())
        if key in values:
            raise ConfigError(f"{path.name}: duplicate key {key}")
        values[key] = value
    return values


def _unquote_env_value(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    return value


def _require_secret(secrets: Mapping[str, Secret], key: str) -> Secret:
    if key not in secrets:
        raise ConfigError(f"missing secret {key}")
    return secrets[key]


def _parse_grok(section: object, secrets: Mapping[str, Secret]) -> GrokWebhookSettings:
    if not isinstance(section, dict):
        raise ConfigError("grok_webhook settings are required")
    url = section.get("webhook_url")
    if not isinstance(url, str) or not url:
        raise ConfigError("grok_webhook.webhook_url is required")
    _validate_webhook_url(url)
    return GrokWebhookSettings(
        webhook_url=url,
        api_key=_require_secret(secrets, "GROK_WEBHOOK_KEY"),
    )


def _parse_openclaw(section: object, secrets: Mapping[str, Secret]) -> OpenclawSettings:
    raw = section if isinstance(section, dict) else {}
    if "timeout_seconds" in raw:
        raise ConfigError("openclaw.timeout_seconds is fixed at 85")
    base_url = raw.get("base_url", "http://127.0.0.1:18789")
    model = raw.get("model", "openclaw/voice")
    if not isinstance(base_url, str) or not base_url:
        raise ConfigError("openclaw.base_url must be a non-empty string")
    if not isinstance(model, str) or not model:
        raise ConfigError("openclaw.model must be a non-empty string")
    _validate_loopback_url(base_url)
    return OpenclawSettings(
        base_url=base_url,
        model=model,
        timeout_seconds=85.0,
        api_key=_require_secret(secrets, "OPENCLAW_TOKEN"),
    )


def _validate_webhook_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme == "https" and parsed.hostname:
        return
    raise ConfigError("grok_webhook.webhook_url must be https")


def _validate_loopback_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or parsed.hostname not in _LOOPBACK_HOSTS:
        raise ConfigError("openclaw.base_url must be a loopback http(s) URL")

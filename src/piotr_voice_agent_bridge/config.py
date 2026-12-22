"""Load backend selection from a config directory.

Production loads from the host config directory named in AGENTS.md. Callers
must pass that directory explicitly. Tests pass a temporary directory and
must never point this loader at the production directory.

``*.env`` files may contain whole-line comments starting with ``#``. Inline
comments (a ``#`` in a value) are rejected so a secret is never silently
truncated or extended.
"""

from __future__ import annotations

import math
import os
import re
import stat
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from urllib.parse import ParseResult, urlparse

from piotr_voice_agent_bridge.cascade import (
    DEFAULT_ERROR_MESSAGES,
    DEFAULT_ESCALATE_LEG1_TIMEOUT_S,
    DEFAULT_ESCALATE_MODEL,
)

CONFIG_FILENAME = "config.toml"
DEFAULT_HUB_URL = "ws://127.0.0.1:8750/ws"
DEFAULT_DEDUPE_WINDOW_S = 3.0
DEFAULT_FILLER_INTERVAL_S = 5.0
BackendName = Literal["fake", "grok_webhook", "openclaw"]
_SECRET_KEYS = frozenset(("GROK_WEBHOOK_KEY", "OPENCLAW_TOKEN"))
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1"})
DEFAULT_OPENCLAW_MODEL = "openclaw/voice"
DEFAULT_OPENCLAW_SESSION_IDLE_S = 3600.0
# "openclaw/<agentId>": 1-64 ASCII letters, digits, "_" or "-", starting
# with a letter or digit. fullmatch plus ASCII rejects trailing newlines
# and non-ASCII characters.
_OPENCLAW_MODEL_RE = re.compile(r"openclaw/[A-Za-z0-9][A-Za-z0-9_-]{0,63}", re.ASCII)
_ERROR_CODE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", re.ASCII)
DEFAULT_OPENCLAW_ESCALATE_MODEL = DEFAULT_ESCALATE_MODEL
DEFAULT_OPENCLAW_ESCALATE_LEG1_TIMEOUT_S = DEFAULT_ESCALATE_LEG1_TIMEOUT_S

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
    session_idle_seconds: float = DEFAULT_OPENCLAW_SESSION_IDLE_S
    escalate_model: str | None = DEFAULT_OPENCLAW_ESCALATE_MODEL
    escalate_leg1_timeout_s: float = DEFAULT_OPENCLAW_ESCALATE_LEG1_TIMEOUT_S
    error_messages: Mapping[str, str] = field(default_factory=lambda: dict(DEFAULT_ERROR_MESSAGES))


@dataclass(frozen=True, slots=True)
class HubSettings:
    websocket_url: str


@dataclass(frozen=True, slots=True)
class BridgeSettings:
    dedupe_window_s: float = DEFAULT_DEDUPE_WINDOW_S
    filler_interval_s: float = DEFAULT_FILLER_INTERVAL_S


@dataclass(frozen=True, slots=True)
class AppConfig:
    backend: BackendName
    grok_webhook: GrokWebhookSettings | None = None
    openclaw: OpenclawSettings | None = None
    hub: HubSettings = field(default_factory=lambda: HubSettings(websocket_url=DEFAULT_HUB_URL))
    bridge: BridgeSettings = field(default_factory=BridgeSettings)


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
    The directory must be owned by the current user and must not be group-
    or world-writable. ``config.toml`` must not be a symlink. ``*.env`` files
    are opened with ``O_NOFOLLOW`` and must be regular files, owned by the
    current user, and mode 0600.
    """
    try:
        directory = directory.resolve()
        if not directory.is_dir():
            raise ConfigError(f"config directory does not exist: {directory}")
        dir_info = directory.stat()
    except OSError:
        raise ConfigError("failed to read the config directory") from None
    if dir_info.st_uid != os.geteuid():
        raise ConfigError("config directory must be owned by the current user")
    if dir_info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise ConfigError("config directory must not be group- or world-writable")

    config_path = directory / CONFIG_FILENAME
    try:
        if config_path.is_symlink():
            raise ConfigError(f"{CONFIG_FILENAME} must not be a symlink")
        if not config_path.is_file():
            raise ConfigError(f"missing {CONFIG_FILENAME} in config directory")
    except OSError:
        raise ConfigError(f"failed to read {CONFIG_FILENAME}") from None

    try:
        raw = tomllib.loads(_read_config_text(config_path))
    except (tomllib.TOMLDecodeError, OverflowError, ValueError) as exc:
        raise ConfigError(f"invalid {CONFIG_FILENAME}") from exc

    backend = _backend_name(raw.get("backend"))

    secrets = _load_secrets(directory)
    grok: GrokWebhookSettings | None = None
    openclaw: OpenclawSettings | None = None

    if backend == "grok_webhook":
        grok = _parse_grok(raw.get("grok_webhook"), secrets)
    elif backend == "openclaw":
        openclaw = _parse_openclaw(raw.get("openclaw"), secrets)
        if raw.get("grok_webhook") is not None:
            grok = _parse_grok(raw.get("grok_webhook"), secrets)

    hub = _parse_hub(raw.get("hub"))
    bridge = _parse_bridge(raw.get("bridge"))
    return AppConfig(backend=backend, grok_webhook=grok, openclaw=openclaw, hub=hub, bridge=bridge)


def _read_config_text(path: Path) -> str:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        raise ConfigError(f"{path.name} must be a regular file in the config directory") from None
    closer = fd
    try:
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            closer = -1
            try:
                return handle.read()
            except UnicodeDecodeError:
                raise ConfigError(f"{path.name} is not valid UTF-8") from None
            except OSError:
                raise ConfigError(f"failed to read {path.name}") from None
    finally:
        if closer >= 0:
            os.close(closer)


def _load_secrets(directory: Path) -> dict[str, Secret]:
    secrets: dict[str, Secret] = {}
    try:
        env_files = sorted(
            path for path in directory.iterdir() if path.suffix == ".env" and not path.is_dir()
        )
    except OSError:
        raise ConfigError("failed to read the config directory") from None
    for path in env_files:
        parsed = _parse_env_file(path, _read_secret_file(path))
        for key, value in parsed.items():
            if key in secrets:
                raise ConfigError(f"duplicate secret {key}")
            secrets[key] = Secret(value)
    return secrets


def _read_secret_file(path: Path) -> str:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise ConfigError(f"{path.name} must be a regular file in the config directory") from None
    closer = fd
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ConfigError(f"{path.name} must be a regular file in the config directory")
        if info.st_uid != os.geteuid():
            raise ConfigError(f"{path.name} must be owned by the current user")
        if stat.S_IMODE(info.st_mode) != 0o600:
            raise ConfigError(f"{path.name} must be mode 0600")
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            closer = -1
            try:
                return handle.read()
            except UnicodeDecodeError:
                raise ConfigError(f"{path.name} is not valid UTF-8") from None
            except OSError:
                raise ConfigError(f"failed to read {path.name}") from None
    finally:
        if closer >= 0:
            os.close(closer)


def _parse_env_file(path: Path, content: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line_no, raw_line in enumerate(content.splitlines(), start=1):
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
        stripped = raw_value.strip()
        if stripped[:1] in {"'", '"'}:
            quote = stripped[0]
            end = stripped.find(quote, 1)
            if end < 0:
                raise ConfigError(f"{path.name}:{line_no} has an unterminated quoted value")
            if stripped[end + 1 :].strip():
                raise ConfigError(
                    f"{path.name}:{line_no} has trailing content after a quoted value"
                )
            value = stripped[1:end]
        else:
            if "#" in stripped:
                raise ConfigError(f"{path.name}:{line_no} has an inline comment")
            value = stripped
        if key in values:
            raise ConfigError(f"{path.name}: duplicate key {key}")
        values[key] = value
    return values


def _require_secret(secrets: Mapping[str, Secret], key: str) -> Secret:
    if key not in secrets:
        raise ConfigError(f"missing secret {key}")
    return secrets[key]


def _parse_hub(section: object) -> HubSettings:
    if section is None:
        return HubSettings(websocket_url=DEFAULT_HUB_URL)
    if not isinstance(section, dict):
        raise ConfigError("hub settings must be a table")
    raw_url = section.get("websocket_url", DEFAULT_HUB_URL)
    if not isinstance(raw_url, str) or not raw_url:
        raise ConfigError("hub.websocket_url must be a non-empty string")
    return HubSettings(websocket_url=validate_hub_url(raw_url))


def _parse_bridge(section: object) -> BridgeSettings:
    if section is None:
        return BridgeSettings()
    if not isinstance(section, dict):
        raise ConfigError("bridge settings must be a table")
    raw = section.get("dedupe_window_s", DEFAULT_DEDUPE_WINDOW_S)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ConfigError("bridge.dedupe_window_s must be a positive number")
    try:
        dedupe_window_s = float(raw)
    except OverflowError:
        raise ConfigError("bridge.dedupe_window_s must be a positive number") from None
    if not math.isfinite(dedupe_window_s) or dedupe_window_s <= 0:
        raise ConfigError("bridge.dedupe_window_s must be a positive number")

    raw_filler = section.get("filler_interval_s", DEFAULT_FILLER_INTERVAL_S)
    if isinstance(raw_filler, bool) or not isinstance(raw_filler, (int, float)):
        raise ConfigError("bridge.filler_interval_s must be a non-negative number")
    try:
        filler_interval_s = float(raw_filler)
    except OverflowError:
        raise ConfigError("bridge.filler_interval_s must be a non-negative number") from None
    if not math.isfinite(filler_interval_s) or filler_interval_s < 0:
        raise ConfigError("bridge.filler_interval_s must be a non-negative number")

    return BridgeSettings(
        dedupe_window_s=dedupe_window_s,
        filler_interval_s=filler_interval_s,
    )


def validate_hub_url(url: str) -> str:
    """Return ``url`` if it is a loopback ``ws``/``wss`` URL, else raise ConfigError."""
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 0x7F for ch in url):
        raise ConfigError("hub.websocket_url contains whitespace or control characters")
    try:
        parsed = urlparse(url)
        _ = parsed.port
        hostname = parsed.hostname
    except ValueError:
        raise ConfigError("hub.websocket_url is not a valid URL") from None
    if parsed.username is not None or parsed.password is not None:
        raise ConfigError("hub.websocket_url must not include userinfo")
    if parsed.scheme not in {"ws", "wss"} or hostname not in _LOOPBACK_HOSTS:
        raise ConfigError("hub.websocket_url must be a loopback ws or wss URL")
    if not parsed.path:
        raise ConfigError("hub.websocket_url must include a path")
    return url


def _parse_url(url: str, *, what: str) -> tuple[ParseResult, str | None]:
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 0x7F for ch in url):
        raise ConfigError(f"{what} contains whitespace or control characters")
    try:
        parsed = urlparse(url)
    except ValueError:
        raise ConfigError(f"{what} is not a valid URL") from None
    try:
        _ = parsed.port
    except ValueError:
        raise ConfigError(f"{what} has a non-numeric port") from None
    if parsed.username is not None or parsed.password is not None:
        raise ConfigError(f"{what} must not include userinfo")
    try:
        hostname = parsed.hostname
    except ValueError:
        raise ConfigError(f"{what} is not a valid URL") from None
    return parsed, hostname


def _parse_grok(section: object, secrets: Mapping[str, Secret]) -> GrokWebhookSettings:
    if not isinstance(section, dict):
        raise ConfigError("grok_webhook settings are required")
    url = section.get("webhook_url")
    if not isinstance(url, str) or not url:
        raise ConfigError("grok_webhook.webhook_url is required")
    parsed, hostname = _parse_url(url, what="grok_webhook.webhook_url")
    if parsed.scheme != "https" or not hostname:
        raise ConfigError("grok_webhook.webhook_url must be https")
    return GrokWebhookSettings(
        webhook_url=url,
        api_key=_require_secret(secrets, "GROK_WEBHOOK_KEY"),
    )


def _parse_openclaw(section: object, secrets: Mapping[str, Secret]) -> OpenclawSettings:
    if section is None:
        raw: dict[str, object] = {}
    elif not isinstance(section, dict):
        raise ConfigError("openclaw settings must be a table")
    else:
        raw = section
    if "timeout_seconds" in raw:
        raise ConfigError("openclaw.timeout_seconds is fixed at 85")
    model = raw.get("model", DEFAULT_OPENCLAW_MODEL)
    if not isinstance(model, str) or _OPENCLAW_MODEL_RE.fullmatch(model) is None:
        raise ConfigError(
            "openclaw.model must be openclaw/<agentId> with an agent id of 1-64 "
            "ASCII letters, digits, _ or -, starting with a letter or digit"
        )
    # Loopback-only override (approved): default production endpoint, but
    # tests may point at another 127.0.0.1 / ::1 URL. Timeout stays fixed.
    base_url = raw.get("base_url", "http://127.0.0.1:18789/v1/chat/completions")
    if not isinstance(base_url, str) or not base_url:
        raise ConfigError("openclaw.base_url must be a non-empty string")
    parsed, hostname = _parse_url(base_url, what="openclaw.base_url")
    if parsed.scheme not in {"http", "https"} or hostname not in _LOOPBACK_HOSTS:
        raise ConfigError("openclaw.base_url must be a loopback http(s) URL")
    raw_idle = raw.get("session_idle_seconds", DEFAULT_OPENCLAW_SESSION_IDLE_S)
    if isinstance(raw_idle, bool) or not isinstance(raw_idle, (int, float)):
        raise ConfigError("openclaw.session_idle_seconds must be a positive number")
    try:
        session_idle_seconds = float(raw_idle)
    except OverflowError:
        raise ConfigError("openclaw.session_idle_seconds must be a positive number") from None
    if not math.isfinite(session_idle_seconds) or session_idle_seconds <= 0:
        raise ConfigError("openclaw.session_idle_seconds must be a positive number")
    raw_esc = raw.get("escalate_model", DEFAULT_OPENCLAW_ESCALATE_MODEL)
    escalate_model: str | None
    if raw_esc == "":
        escalate_model = None
    elif isinstance(raw_esc, str) and _OPENCLAW_MODEL_RE.fullmatch(raw_esc) is not None:
        escalate_model = None if raw_esc == model else raw_esc
    else:
        raise ConfigError(
            "openclaw.escalate_model must be empty or openclaw/<agentId> with an agent id "
            "of 1-64 ASCII letters, digits, _ or -, starting with a letter or digit"
        )
    raw_leg1 = raw.get("escalate_leg1_timeout_s", DEFAULT_OPENCLAW_ESCALATE_LEG1_TIMEOUT_S)
    if isinstance(raw_leg1, bool) or not isinstance(raw_leg1, (int, float)):
        raise ConfigError("openclaw.escalate_leg1_timeout_s must be a positive number under 85")
    try:
        escalate_leg1_timeout_s = float(raw_leg1)
    except OverflowError:
        raise ConfigError(
            "openclaw.escalate_leg1_timeout_s must be a positive number under 85"
        ) from None
    if not math.isfinite(escalate_leg1_timeout_s) or not (0 < escalate_leg1_timeout_s < 85.0):
        raise ConfigError("openclaw.escalate_leg1_timeout_s must be a positive number under 85")
    error_messages: dict[str, str] = dict(DEFAULT_ERROR_MESSAGES)
    raw_errors = raw.get("error_messages")
    if raw_errors is not None:
        if not isinstance(raw_errors, dict):
            raise ConfigError("openclaw.error_messages must be a table")
        for err_key, err_val in raw_errors.items():
            if not isinstance(err_key, str) or _ERROR_CODE_RE.fullmatch(err_key) is None:
                raise ConfigError("openclaw.error_messages keys must be valid error codes")
            if not isinstance(err_val, str) or not err_val.strip():
                raise ConfigError("openclaw.error_messages values must be non-empty strings")
            error_messages[err_key.lower()] = err_val.strip()
    return OpenclawSettings(
        base_url=base_url,
        model=model,
        timeout_seconds=85.0,
        api_key=_require_secret(secrets, "OPENCLAW_TOKEN"),
        session_idle_seconds=session_idle_seconds,
        escalate_model=escalate_model,
        escalate_leg1_timeout_s=escalate_leg1_timeout_s,
        error_messages=error_messages,
    )

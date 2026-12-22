"""Pure voice-escalation cascade contract, parser, refusal table, and local time."""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo

DEFAULT_ESCALATE_MODEL = "openclaw/main"
DEFAULT_ESCALATE_LEG1_TIMEOUT_S = 25.0
MAX_ESCALATION_CONTEXT_TURNS = 3
MAX_CONTEXT_TURN_LEN = 200
LOCAL_TIMEZONE = ZoneInfo("Europe/Warsaw")

DEFAULT_ERROR_MESSAGES: dict[str, str] = {
    "ha_unavailable": "Home Assistant jest teraz niedostępny.",
    "timeout": "Przekroczono czas odpowiedzi.",
}

VOICE_CASCADE_INSTRUCTION = (
    "Try your available tools before saying you cannot answer. "
    "If you lack a tool or the request needs deeper work, return status=escalate. "
    'Respond as JSON {"status": "ok"|"escalate"|"error", "speech": "<Polish>", '
    '"code": "no_tool"|"ha_unavailable"|"timeout"|"", "reason": "<short>"} '
    "or start with 'STATUS: ok', 'STATUS: escalate', or 'STATUS: error:<code>' "
    "followed on the next line by the Polish speech."
)

LEG1_RESPONSE_FORMAT: dict[str, object] = {
    "type": "json_schema",
    "json_schema": {
        "name": "voice_cascade_reply",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["ok", "escalate", "error"]},
                "speech": {"type": "string"},
                "code": {"type": "string"},
                "reason": {"type": "string"},
            },
            "required": ["status", "speech", "code", "reason"],
            "additionalProperties": False,
        },
    },
}

_WEEKDAYS_EN = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)

_REFUSAL_PHRASES = (
    "nie mam dostepu",
    "nie moge tego sprawdzic",
    "nie moge sprawdzic",
    "nie mam narzedzi",
    "brak narzedzia",
    "nie jestem w stanie sprawdzic",
    "nie posiadam dostepu",
    "nie mam mozliwosci sprawdzenia",
)

_TAG_RE = re.compile(
    r"^STATUS:\s*(ok|escalate|error(?::([A-Za-z0-9_-]+))?)\s*$",
    re.IGNORECASE | re.ASCII,
)
_FENCE_RE = re.compile(r"^```(?:json)?\s*\n(.*?)\n```\s*$", re.DOTALL | re.IGNORECASE)

DecisionKind = Literal["ok", "escalate", "error"]


@dataclass(frozen=True, slots=True)
class Leg1Decision:
    kind: DecisionKind
    speech: str = ""
    code: str = ""
    reason: str = ""


def format_local_time_line(wall_ts: float) -> str:
    """Format current Europe/Warsaw local date and time for OpenClaw system prompts."""
    dt = datetime.fromtimestamp(wall_ts, tz=LOCAL_TIMEZONE)
    weekday = _WEEKDAYS_EN[dt.weekday()]
    return (
        f"Current local date and time: {dt.strftime('%Y-%m-%d %H:%M')} (Europe/Warsaw, {weekday})."
    )


def _sanitize_turn_text(value: str) -> str:
    cleaned = "".join(ch if ch.isprintable() else " " for ch in value)
    collapsed = " ".join(cleaned.split())
    return collapsed[:MAX_CONTEXT_TURN_LEN]


def format_recent_context(turns: Sequence[tuple[str, str]]) -> str | None:
    """Format up to the last MAX_ESCALATION_CONTEXT_TURNS turns for Leg 2."""
    window = list(turns)[-MAX_ESCALATION_CONTEXT_TURNS:]
    if not window:
        return None
    lines = ["Recent context:"]
    for user_text, assistant_text in window:
        u = _sanitize_turn_text(user_text)
        a = _sanitize_turn_text(assistant_text)
        if u:
            lines.append(f"User: {u}")
        if a:
            lines.append(f"Assistant: {a}")
    return "\n".join(lines) if len(lines) > 1 else None


def _normalize_polish(text: str) -> str:
    folded = text.replace("ł", "l").replace("Ł", "L").lower()
    stripped = "".join(
        ch for ch in unicodedata.normalize("NFKD", folded) if not unicodedata.combining(ch)
    )
    return " ".join(stripped.split())


def is_refusal_phrase(text: str) -> bool:
    """Return True if text contains a recognised Polish capability refusal."""
    normalized = _normalize_polish(text)
    return any(phrase in normalized for phrase in _REFUSAL_PHRASES)


def _decide_fields(status: str, speech: str, code: str, reason: str) -> Leg1Decision:
    status_norm = status.strip().lower()
    speech_clean = speech.strip()
    code_norm = code.strip().lower()
    reason_clean = reason.strip()

    if status_norm == "ok":
        if not speech_clean:
            return Leg1Decision(kind="escalate", reason="empty_speech")
        if is_refusal_phrase(speech_clean):
            return Leg1Decision(kind="escalate", reason="refusal_phrase")
        return Leg1Decision(kind="ok", speech=speech_clean, reason=reason_clean)

    if status_norm == "escalate":
        return Leg1Decision(kind="escalate", reason=reason_clean or "model_escalate")

    if status_norm == "error":
        if code_norm == "no_tool":
            return Leg1Decision(kind="escalate", code="no_tool", reason=reason_clean or "no_tool")
        if not code_norm:
            return Leg1Decision(kind="escalate", reason="missing_error_code")
        return Leg1Decision(
            kind="error",
            code=code_norm,
            speech=speech_clean,
            reason=reason_clean,
        )

    return Leg1Decision(kind="escalate", reason="unknown_status")


def _parse_json_object(candidate: str) -> Leg1Decision:
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError:
        return Leg1Decision(kind="escalate", reason="malformed")
    if not isinstance(parsed, dict):
        return Leg1Decision(kind="escalate", reason="malformed")
    raw_status = parsed.get("status")
    raw_speech = parsed.get("speech", "")
    raw_code = parsed.get("code", "")
    raw_reason = parsed.get("reason", "")
    if not isinstance(raw_status, str):
        return Leg1Decision(kind="escalate", reason="invalid_status_type")
    speech_str = raw_speech if isinstance(raw_speech, str) else ""
    code_str = raw_code if isinstance(raw_code, str) else ""
    reason_str = raw_reason if isinstance(raw_reason, str) else ""
    return _decide_fields(raw_status, speech_str, code_str, reason_str)


def parse_leg1_reply(raw_text: str) -> Leg1Decision:
    """Parse a Leg 1 reply (JSON, tagged STATUS prefix, or plain Polish speech).

    Syntactically broken structured output (starting with ``{``, a code fence,
    or ``STATUS:``) escalates as ``malformed``. Plain Polish text is spoken as
    ``ok`` unless it matches the refusal phrase table.
    """
    stripped = raw_text.strip()
    if not stripped:
        return Leg1Decision(kind="escalate", reason="empty")

    # 1. Fenced JSON block
    if stripped.startswith("```"):
        fence_match = _FENCE_RE.match(stripped)
        if fence_match is None:
            return Leg1Decision(kind="escalate", reason="malformed")
        inner = fence_match.group(1).strip()
        if not inner.startswith("{"):
            return Leg1Decision(kind="escalate", reason="malformed")
        return _parse_json_object(inner)

    # 2. Raw JSON object
    if stripped.startswith("{"):
        return _parse_json_object(stripped)

    # 3. Tagged prefix fallback: STATUS: ok | escalate | error:<code>
    first_line, _, rest = stripped.partition("\n")
    first_stripped = first_line.strip()
    if first_stripped.lower().startswith("status:"):
        tag_match = _TAG_RE.match(first_stripped)
        if tag_match is None:
            return Leg1Decision(kind="escalate", reason="malformed")
        full_tag = tag_match.group(1).lower()
        err_code = tag_match.group(2) or ""
        if full_tag.startswith("error"):
            return _decide_fields("error", rest, err_code, "")
        return _decide_fields(full_tag, rest, "", "")

    # 4. Plain text: escalate on refusal phrase, otherwise speak as ok
    if is_refusal_phrase(stripped):
        return Leg1Decision(kind="escalate", reason="refusal_phrase")
    return Leg1Decision(kind="ok", speech=stripped)


def resolve_error_speech(code: str, error_messages: Mapping[str, str]) -> str | None:
    """Return the configured Polish spoken message for code, or None if unknown."""
    return error_messages.get(code.strip().lower())

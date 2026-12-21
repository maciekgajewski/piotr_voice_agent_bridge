"""Explicit Polish prefix routing from the default backend to Grok webhook."""

from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import replace

from piotr_voice_agent_bridge.backend import Backend
from piotr_voice_agent_bridge.utterance import Utterance

logger = logging.getLogger(__name__)

_WAKE_WORD = "ryszardzie"
_ROUTING_VERBS = frozenset({"powiedz", "zapytaj", "spytaj"})
_GROK_FORMS = frozenset(
    {
        "grok",
        "groka",
        "grokowi",
        "groku",
        "grock",
        "grocka",
        "grockowi",
        "grocku",
    }
)
# Word token allowing internal apostrophe or hyphen for Polish loanword
# declensions such as "Grok-a" or "Grok'owi".
_WORD_RE = re.compile(r"[^\W_]+(?:['’-][^\W_]+)*")
# Allowed leading/inter-token punctuation before and inside the trigger phrase.
_EDGE_PUNCTUATION = ".,!?…;:-–—\"'„”“«»"
# Separator punctuation stripped between the trigger phrase and the remainder
# (quotes are kept so quoted requests stay balanced).
_SEP_PUNCTUATION = ".,!?…;:-–—"


def _normalize_token(token: str) -> str:
    """Fold case, Polish diacritics, and loanword joiners for matching."""
    compact = token.replace("'", "").replace("’", "").replace("-", "")
    folded = compact.replace("ł", "l").replace("Ł", "L").lower()
    return "".join(
        ch for ch in unicodedata.normalize("NFKD", folded) if not unicodedata.combining(ch)
    )


def _is_edge_gap(text: str) -> bool:
    return all(ch.isspace() or ch in _EDGE_PUNCTUATION for ch in text)


def strip_grok_prefix(text: str) -> str | None:
    """Return the stripped request if ``text`` starts with a Grok routing phrase.

    Matches only at the start of ``text`` (after optional leading whitespace /
    punctuation and an optional leading wake word ``Ryszardzie``). Returns
    ``None`` when the phrase does not match or when the stripped remainder has
    no alphanumeric content (so bare phrases like ``"Powiedz grokowi."`` fall
    through to the default backend instead of submitting an empty prompt).
    """
    nfc = unicodedata.normalize("NFC", text)
    words = list(_WORD_RE.finditer(nfc))
    if len(words) < 2:
        return None

    idx = 0
    prev_end = 0
    while idx < len(words):
        if not _is_edge_gap(nfc[prev_end : words[idx].start()]):
            return None
        if _normalize_token(words[idx].group()) != _WAKE_WORD:
            break
        prev_end = words[idx].end()
        idx += 1

    if idx + 1 >= len(words):
        return None

    verb_match = words[idx]
    grok_match = words[idx + 1]
    if not _is_edge_gap(nfc[prev_end : verb_match.start()]):
        return None
    if not _is_edge_gap(nfc[verb_match.end() : grok_match.start()]):
        return None
    if _normalize_token(verb_match.group()) not in _ROUTING_VERBS:
        return None
    if _normalize_token(grok_match.group()) not in _GROK_FORMS:
        return None

    remainder = nfc[grok_match.end() :]
    while remainder:
        if remainder[0].isspace():
            remainder = remainder.lstrip()
            continue
        if remainder[0] == "-" and len(remainder) >= 2 and remainder[1].isdigit():
            break
        if remainder[0] in _SEP_PUNCTUATION:
            remainder = remainder[1:]
            continue
        break
    remainder = remainder.rstrip()
    if not any(ch.isalnum() for ch in remainder):
        return None
    return remainder


class RoutingBackend:
    """Route explicit Grok-prefixed utterances to ``grok``, everything else to ``default``."""

    def __init__(self, *, default: Backend, grok: Backend) -> None:
        self._default = default
        self._grok = grok

    def submit(self, utterance: Utterance) -> None:
        remainder = strip_grok_prefix(utterance.text)
        if remainder is None:
            self._default.submit(utterance)
            return
        routed = replace(utterance, text=remainder, history=())
        logger.info(
            "Satellite[%s] routing %s to grok_webhook",
            utterance.satellite,
            utterance.utterance_id,
        )
        self._grok.submit(routed)

    def close(self) -> None:
        try:
            self._default.close()
        finally:
            self._grok.close()

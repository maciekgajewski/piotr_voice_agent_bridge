"""Utterance payload passed to every backend."""

from dataclasses import dataclass
from typing import Literal, get_args

Role = Literal["user", "assistant"]
_ROLES = get_args(Role)


@dataclass(frozen=True, slots=True)
class HistoryTurn:
    role: Role
    text: str

    def __post_init__(self) -> None:
        if self.role not in _ROLES:
            raise ValueError(f"history turn role must be one of {_ROLES}, got {self.role!r}")
        if not self.text:
            raise ValueError("history turn text must be non-empty")


@dataclass(frozen=True, slots=True)
class Utterance:
    """The text fields listed in design.md §2 (see also §7)."""

    utterance_id: str
    satellite: str
    area: str
    text: str
    speaker: str | None
    follow_up: bool
    history: tuple[HistoryTurn, ...]

    def __post_init__(self) -> None:
        if not self.utterance_id:
            raise ValueError("utterance_id must be non-empty")
        if not self.satellite:
            raise ValueError("satellite must be non-empty")
        if not self.area:
            raise ValueError("area must be non-empty")
        if not self.text:
            raise ValueError("text must be non-empty")
        if self.speaker is not None and not self.speaker:
            raise ValueError("speaker must be None or non-empty")

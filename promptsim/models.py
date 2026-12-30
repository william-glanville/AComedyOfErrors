"""Shared data structures: story clock, diagnostics and parsed events."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_DAY_INDEX = {d.lower(): i for i, d in enumerate(DAYS)}
_TIME_RE = re.compile(
    r"(?P<day>monday|tuesday|wednesday|thursday|friday|saturday|sunday)\s*,?\s*(?P<h>\d{1,2}):(?P<m>\d{2})",
    re.IGNORECASE,
)


@dataclass(frozen=True, order=True)
class StoryTime:
    """A moment in the fictional week, measured in minutes from Monday 00:00."""

    minutes: int

    @classmethod
    def parse(cls, text: str) -> "StoryTime | None":
        match = _TIME_RE.search(text or "")
        if not match:
            return None
        hour, minute = int(match.group("h")), int(match.group("m"))
        if hour > 23 or minute > 59:
            return None
        day = _DAY_INDEX[match.group("day").lower()]
        return cls(day * 1440 + hour * 60 + minute)

    @classmethod
    def from_parts(cls, day: str, hour: int, minute: int) -> "StoryTime":
        return cls(_DAY_INDEX[day.lower()] * 1440 + hour * 60 + minute)

    @property
    def day(self) -> str:
        return DAYS[(self.minutes // 1440) % 7]

    @property
    def hour(self) -> int:
        return (self.minutes % 1440) // 60

    @property
    def minute(self) -> int:
        return self.minutes % 60

    @property
    def label(self) -> str:
        return f"{self.day} {self.hour:02d}:{self.minute:02d}"

    def to_dict(self) -> dict[str, Any]:
        return {"minutes": self.minutes, "day": self.day, "label": self.label}


@dataclass
class Problem:
    level: str  # "error" | "warning"
    message: str
    line: int | None = None
    source: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def __str__(self) -> str:
        where = f" (line {self.line})" if self.line else ""
        src = f"[{self.source}] " if self.source else ""
        return f"{src}{self.level.upper()}: {self.message}{where}"


# Event kinds produced by the parser.
SECTION = "section"
NARRATION = "narration"
MESSAGE = "message"
PLANNING_LOG = "planning_log"
SYSTEM = "system"
REPORT = "report"
# Authored stage directions recognised from ``**[LABEL: ...]**`` brackets.
ANNOTATION = "annotation"  # generic PLAYBACK / DIAGNOSTICS directions
TELEMETRY = "telemetry"  # [DELEGATE TELEMETRY: ...]
GIT_EVENT = "git_event"  # [GIT: ...]
VISUAL_CUE = "visual_cue"  # [VISUAL CUE: ...] contamination stages
MODEL_CARD = "model_card"  # [MODEL CARD REVEAL: ...] + "### ...: Model Card" block
MODEL_CARD_CLOSE = "model_card_close"  # [MODEL CARD: Dismissed ...]
# Additional kinds that may be injected by companion metadata.
ACTIVITY = "activity"
DOCUMENT = "document"
FILE_CHANGE = "file_change"
MODEL_CHANGE = "model_change"
STATE = "state"

PARSED_KINDS = {SECTION, NARRATION, MESSAGE, PLANNING_LOG, SYSTEM, REPORT, ANNOTATION, TELEMETRY, GIT_EVENT, VISUAL_CUE, MODEL_CARD, MODEL_CARD_CLOSE}
INJECTED_KINDS = {ACTIVITY, DOCUMENT, FILE_CHANGE, MODEL_CHANGE, STATE, SYSTEM, NARRATION, MESSAGE, PLANNING_LOG, TELEMETRY, GIT_EVENT, MODEL_CARD, MODEL_CARD_CLOSE}
ALL_KINDS = PARSED_KINDS | INJECTED_KINDS


@dataclass
class RawEvent:
    """A unit of story content in source order, before timing is applied."""

    kind: str
    text: str = ""
    speaker: str | None = None
    target: str | None = None
    title: str | None = None
    label: str | None = None  # original speaker label as written
    section: str | None = None
    story_time: StoryTime | None = None
    line: int | None = None
    eid: str | None = None  # stable id derived from content, assigned after parsing
    flags: list[str] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["story_time"] = self.story_time.to_dict() if self.story_time else None
        return data


@dataclass
class StoryHeader:
    title: str | None = None
    subtitle: str | None = None
    document: str | None = None
    revision: str | None = None
    status: str | None = None
    description: str | None = None


@dataclass
class ParsedStory:
    header: StoryHeader
    events: list[RawEvent]
    problems: list[Problem]

    @property
    def errors(self) -> list[Problem]:
        return [p for p in self.problems if p.level == "error"]

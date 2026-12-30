"""Participant registry.

Speakers are identified by stable ids. Markdown dialogue refers to them by a
variety of labels ("Me", "Primary Agent", "EconomyCoder", ...). Each speaker has
presentation and simulation characteristics: colour role, typing speed range,
fictional model and credit cost, and templates for its thinking indicator.

Companion metadata may add speakers or override any field.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Any

DEVELOPER = "developer"
PRIMARY = "primary"
DELEGATE = "delegate"
ARCHITECT = "architect"
SQUIRE = "squire"
PLATFORM = "platform"
NARRATOR = "narrator"


@dataclass(frozen=True)
class Speaker:
    id: str
    name: str
    role: str  # developer | primary | delegate | architect | specialist | system | narrator
    aliases: tuple[str, ...]
    color: str  # presentation token used by the frontend
    cps_min: float
    cps_max: float
    model: str | None = None
    cost_per_1k: float = 0.0  # credits per 1,000 output tokens
    token_multiplier: float = 1.0  # hidden work (tool calls, context) per visible token
    depth: int = 0  # indentation level in the delegation chain
    instant: bool = False  # system notices appear almost immediately
    thinking_labels: tuple[str, ...] = ()
    think_scale: float = 1.0  # multiplies the default thinking duration
    tokens_per_sec: float = 30.0  # fictional output cadence shown in telemetry (CAD-01)
    first_token_ms: tuple[float, float] = (400.0, 900.0)  # fictional first-token latency range (CAD-03)
    font: str | None = None  # signature typeface token, e.g. "fraktur" for CodeSquire

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "role": self.role,
            "color": self.color,
            "cps": [self.cps_min, self.cps_max],
            "model": self.model,
            "cost_per_1k": self.cost_per_1k,
            "depth": self.depth,
            "instant": self.instant,
            "thinking_labels": list(self.thinking_labels),
            "tokens_per_sec": self.tokens_per_sec,
            "first_token_ms": list(self.first_token_ms),
            "font": self.font,
        }


DEFAULT_SPEAKERS: tuple[Speaker, ...] = (
    Speaker(
        id=DEVELOPER,
        name="Developer",
        role="developer",
        aliases=("Me", "Developer", "User", "Dev"),
        color="blue",
        cps_min=35,
        cps_max=65,
        token_multiplier=0.0,
        thinking_labels=("Developer is typing...",),
    ),
    Speaker(
        id=PRIMARY,
        name="Primary Agent",
        role="primary",
        aliases=("Primary Agent", "Primary", "Agent"),
        color="green",
        cps_min=90,
        cps_max=160,
        model="Primary Agent",
        cost_per_1k=40,
        token_multiplier=9.0,
        depth=0,
        tokens_per_sec=48.0,
        first_token_ms=(350.0, 800.0),
        thinking_labels=(
            "Primary Agent is analyzing the repository...",
            "Primary Agent is reviewing delegate output...",
            "Primary Agent is reconciling instructions...",
            "Primary Agent is preparing a response...",
            "Primary Agent is verifying acceptance criteria...",
        ),
    ),
    Speaker(
        id=DELEGATE,
        name="EconomyCoder",
        role="delegate",
        aliases=("EconomyCoder", "EconomyCoder-Lite", "Delegate Agent", "Delegate", "Coding Delegate"),
        color="purple",
        cps_min=120,
        cps_max=220,
        model="EconomyCoder-Lite",
        cost_per_1k=2,
        token_multiplier=14.0,
        depth=1,
        tokens_per_sec=11.0,
        first_token_ms=(900.0, 1800.0),
        thinking_labels=(
            "EconomyCoder is preparing implementation...",
            "EconomyCoder is assessing readiness...",
            "EconomyCoder is partitioning context...",
            "EconomyCoder is drafting a plan...",
            "EconomyCoder is demonstrating diligence...",
        ),
    ),
    Speaker(
        id=ARCHITECT,
        name="Architecture Agent",
        role="architect",
        aliases=("Architecture Agent", "Architect", "Steward of Architecture"),
        color="teal",
        cps_min=80,
        cps_max=140,
        model="Architecture Agent",
        cost_per_1k=40,
        token_multiplier=9.0,
        depth=1,
        tokens_per_sec=40.0,
        first_token_ms=(500.0, 1100.0),
        thinking_labels=(
            "Architecture Agent is reviewing architectural compliance...",
            "Architecture Agent is consulting the approved design...",
        ),
        think_scale=1.4,
    ),
    Speaker(
        id=SQUIRE,
        name="CodeSquire",
        role="specialist",
        aliases=("CodeSquire", "CodeSquire-0.3B-Open", "Squire"),
        color="gold",
        cps_min=45,
        cps_max=100,
        model="CodeSquire-0.3B-Open",
        cost_per_1k=0,
        token_multiplier=10.0,
        depth=2,
        tokens_per_sec=4.5,
        first_token_ms=(1500.0, 3000.0),
        font="fraktur",
        thinking_labels=(
            "CodeSquire is consulting the royal charter...",
            "CodeSquire is weighing the bytes upon the royal scales...",
            "CodeSquire is composing a petition...",
        ),
        think_scale=1.2,
    ),
    Speaker(
        id=PLATFORM,
        name="Platform",
        role="system",
        aliases=("Platform Notice", "Platform", "System", "System Notice", "Notice"),
        color="amber",
        cps_min=2000,
        cps_max=2000,
        instant=True,
        thinking_labels=(),
    ),
    Speaker(
        id=NARRATOR,
        name="Narration",
        role="narrator",
        aliases=("Narrator", "Narration"),
        color="grey",
        cps_min=400,
        cps_max=400,
        instant=True,
    ),
)


def _norm(label: str) -> str:
    return re.sub(r"[\s_\-]+", " ", label.strip().lower())


class SpeakerRegistry:
    def __init__(self, speakers: tuple[Speaker, ...] | list[Speaker] = DEFAULT_SPEAKERS):
        self._by_id: dict[str, Speaker] = {}
        self._by_alias: dict[str, str] = {}
        for speaker in speakers:
            self.add(speaker)

    def add(self, speaker: Speaker) -> None:
        self._by_id[speaker.id] = speaker
        self._by_alias[_norm(speaker.id)] = speaker.id
        self._by_alias[_norm(speaker.name)] = speaker.id
        for alias in speaker.aliases:
            self._by_alias[_norm(alias)] = speaker.id

    def resolve(self, label: str) -> Speaker | None:
        """Return the speaker for a dialogue label, or None when unknown."""
        speaker_id = self._by_alias.get(_norm(label))
        return self._by_id.get(speaker_id) if speaker_id else None

    def get(self, speaker_id: str) -> Speaker | None:
        return self._by_id.get(speaker_id)

    def __contains__(self, speaker_id: str) -> bool:
        return speaker_id in self._by_id

    def all(self) -> list[Speaker]:
        return list(self._by_id.values())

    def with_overrides(self, overrides: dict[str, dict[str, Any]] | None) -> "SpeakerRegistry":
        """Build a new registry applying companion-metadata speaker overrides."""
        if not overrides:
            return self
        speakers = list(self._by_id.values())
        by_id = {s.id: s for s in speakers}
        for speaker_id, fields in overrides.items():
            fields = dict(fields or {})
            if "aliases" in fields:
                fields["aliases"] = tuple(fields["aliases"])
            if "thinking_labels" in fields:
                fields["thinking_labels"] = tuple(fields["thinking_labels"])
            if "cps" in fields:
                cps = fields.pop("cps")
                fields["cps_min"], fields["cps_max"] = float(cps[0]), float(cps[1])
            if "first_token_ms" in fields:
                ft = fields["first_token_ms"]
                fields["first_token_ms"] = (float(ft), float(ft)) if isinstance(ft, (int, float)) else (float(ft[0]), float(ft[1]))
            if speaker_id in by_id:
                by_id[speaker_id] = replace(by_id[speaker_id], **fields)
            else:
                fields.setdefault("name", speaker_id.title())
                fields.setdefault("role", "specialist")
                fields.setdefault("aliases", (fields["name"],))
                fields.setdefault("color", "grey")
                fields.setdefault("cps_min", 80)
                fields.setdefault("cps_max", 140)
                by_id[speaker_id] = Speaker(id=speaker_id, **fields)
        return SpeakerRegistry(tuple(by_id.values()))


SPEAKER_FIELDS = set(Speaker.__dataclass_fields__) | {"cps"}

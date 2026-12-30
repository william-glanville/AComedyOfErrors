"""Timeline compiler.

Turns ordered raw events into a deterministic, fully timed timeline. Every
event receives phase durations (wait -> thinking -> preparing -> typing ->
hold), absolute start/end offsets on a single virtual clock running at 1x, a
fictional story-clock reading, and a complete diagnostics snapshot describing
the state of the simulated project *after* the event.

Because each event carries a full snapshot, seeking to any position is simply
"render events 0..i as complete and adopt snapshot i".

Token and credit totals are interpolated between authoritative anchors defined
in companion metadata, so explicit story values are honoured exactly and are
never double counted. Where no anchor follows, natural per-message rates apply.
"""

from __future__ import annotations

import copy
import math
import random
import re
from dataclasses import dataclass, field
from typing import Any

from .compose import propose_compose, time_steps, validate_steps
from .gitsim import GitState, apply_ops
from .models import (
    ACTIVITY,
    ANNOTATION,
    DOCUMENT,
    FILE_CHANGE,
    GIT_EVENT,
    MESSAGE,
    MODEL_CARD,
    MODEL_CARD_CLOSE,
    MODEL_CHANGE,
    NARRATION,
    PLANNING_LOG,
    REPORT,
    SECTION,
    STATE,
    SYSTEM,
    TELEMETRY,
    VISUAL_CUE,
    Problem,
    RawEvent,
    StoryTime,
)
from .speakers import DEVELOPER, SpeakerRegistry

DEFAULT_TIMING: dict[str, Any] = {
    "think_ranges": {
        "none": [0, 0],
        "simple": [500, 2000],
        "technical": [2000, 6000],
        "architectural": [4000, 10000],
        "investigation": [6000, 15000],
        "absurd": [8000, 20000],
    },
    "prepare_ms": [300, 900],
    "hold_ms": [700, 1500],
    "developer_read_ms_per_char": 14,
    "developer_read_cap_ms": 4500,
    "developer_min_wait_ms": 500,
    "type_cap_ms": 9000,
    "type_cap_long_ms": 16000,
    # CAD-10 narrative compression: fictional durations above these caps are
    # presented compressed; the telemetry keeps reporting the fictional value.
    "think_cap_ms": 12000,
    "first_token_cap_ms": 4000,
    "slow_type_cap_ms": 10000,
    "slow_tokens_per_sec": 6.0,  # below this the delegate is visibly slow
    "backspace_ms": 45,
    "model_card_field_ms": 900,
    "model_card_punchline_ms": 1400,
    "telemetry_hold_ms": 2200,
    "git_hold_ms": 2400,
    "planning_log_cps": 320,
    "report_cps": 420,
    "section_hold_ms": 2600,
    "narration_hold_ms": 2200,
    "activity_default_ms": 4000,
    "notice_hold_ms": 2500,
    "blocker_hold_ms": 4000,
    "card_hold_ms": 1400,
    "story_minutes_per_event": 2,
}

BILLING_NONE, BILLING_PREMIUM, BILLING_DELEGATE, BILLING_FREE = "none", "premium", "delegate", "free"
_PERCENT_ROW_RE = re.compile(r"^\|\s*(?P<name>[^|]+?)\s*\|\s*(?P<pct>\d{1,3}(?:\.\d+)?)\s*%\s*\|\s*$")


@dataclass
class Deliverable:
    name: str
    progress: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "progress": round(self.progress, 1)}


@dataclass
class PlaybackState:
    """Diagnostics snapshot. All values are simulated."""

    story_minutes: int = 0
    deadline_minutes: int | None = None
    tokens_premium: int = 0
    tokens_delegate: int = 0
    tokens_free: int = 0
    credits_used: float = 0.0
    credits_limit: float = 8000.0
    documents_generated: int = 0
    files_modified: list[str] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)
    blockers_total: int = 0
    acceptance_passed: int = 0
    acceptance_total: int = 6
    deliverables: list[Deliverable] = field(default_factory=list)
    current_agent: str | None = None
    current_task: str | None = None
    current_stage: str | None = None
    estimated_completion: str | None = None
    active_model: str | None = None
    context_compressions: int = 0
    session_status: str = "idle"
    section: str | None = None
    cadence: dict[str, dict[str, Any]] = field(default_factory=dict)  # speaker -> fictional tokens/sec etc. (CAD-01)
    contamination: int = 0  # 0 normal .. 3 full UnifrakturCook for EconomyCoder
    model_card: dict[str, Any] | None = None  # revealed CodeSquire card (None before the reveal)
    git: GitState = field(default_factory=GitState)
    last_telemetry: dict[str, Any] | None = None

    @property
    def tokens_total(self) -> int:
        return self.tokens_premium + self.tokens_delegate + self.tokens_free

    @property
    def credits_remaining(self) -> float:
        return max(0.0, round(self.credits_limit - self.credits_used, 4))

    @property
    def deliverables_completed(self) -> int:
        return sum(1 for d in self.deliverables if d.progress >= 100)

    def to_dict(self) -> dict[str, Any]:
        story_time = StoryTime(self.story_minutes)
        deadline = StoryTime(self.deadline_minutes) if self.deadline_minutes is not None else None
        return {
            "story_time": story_time.to_dict(),
            "deadline": deadline.to_dict() if deadline else None,
            "deadline_remaining_minutes": (self.deadline_minutes - self.story_minutes) if self.deadline_minutes is not None else None,
            "tokens_total": self.tokens_total,
            "tokens_premium": self.tokens_premium,
            "tokens_delegate": self.tokens_delegate,
            "tokens_free": self.tokens_free,
            "credits_used": round(self.credits_used),
            "credits_limit": round(self.credits_limit),
            "credits_remaining": round(self.credits_remaining),
            "credits_pct": round(100 * self.credits_used / self.credits_limit, 1) if self.credits_limit else 0,
            "documents_generated": self.documents_generated,
            "files_modified": list(self.files_modified),
            "blockers": list(self.blockers),
            "blockers_total": self.blockers_total,
            "acceptance_passed": self.acceptance_passed,
            "acceptance_total": self.acceptance_total,
            "deliverables": [d.to_dict() for d in self.deliverables],
            "deliverables_completed": self.deliverables_completed,
            "deliverables_total": len(self.deliverables),
            "current_agent": self.current_agent,
            "current_task": self.current_task,
            "current_stage": self.current_stage,
            "estimated_completion": self.estimated_completion,
            "active_model": self.active_model,
            "context_compressions": self.context_compressions,
            "session_status": self.session_status,
            "section": self.section,
            "cadence": copy.deepcopy(self.cadence),
            "contamination": self.contamination,
            "model_card": copy.deepcopy(self.model_card),
            "git": self.git.to_dict(),
            "last_telemetry": copy.deepcopy(self.last_telemetry),
        }


@dataclass
class TimelineEvent:
    index: int
    kind: str
    speaker: str | None
    target: str | None
    title: str | None
    text: str
    section: str | None
    flags: list[str]
    line: int | None
    wait: int
    think: int
    prepare: int
    type_ms: int
    hold: int
    start: int = 0
    activity: dict[str, Any] | None = None
    presentation: dict[str, Any] | None = None
    payload: dict[str, Any] = field(default_factory=dict)
    story_time: StoryTime | None = None
    state: PlaybackState | None = None
    chars: int = 0
    billing: str = BILLING_NONE
    eid: str | None = None
    narrative: dict[str, Any] = field(default_factory=dict)  # fictional durations before compression (CAD-10)

    @property
    def duration(self) -> int:
        return self.wait + self.think + self.prepare + self.type_ms + self.hold

    @property
    def end(self) -> int:
        return self.start + self.duration

    def to_dict(self) -> dict[str, Any]:
        think_start = self.start + self.wait
        prepare_start = think_start + self.think
        type_start = prepare_start + self.prepare
        complete_at = type_start + self.type_ms
        return {
            "id": f"e{self.index:03d}",
            "eid": self.eid,
            "index": self.index,
            "kind": self.kind,
            "speaker": self.speaker,
            "target": self.target,
            "title": self.title,
            "text": self.text,
            "section": self.section,
            "flags": list(self.flags),
            "line": self.line,
            "chars": self.chars,
            "billing": self.billing,
            "activity": self.activity,
            "presentation": self.presentation,
            "payload": self.payload,
            "narrative": self.narrative,
            "timing": {
                "wait": self.wait,
                "think": self.think,
                "prepare": self.prepare,
                "type": self.type_ms,
                "hold": self.hold,
                "start": self.start,
                "think_start": think_start,
                "prepare_start": prepare_start,
                "type_start": type_start,
                "complete_at": complete_at,
                "end": self.end,
                "duration": self.duration,
            },
            "story_time": self.story_time.to_dict() if self.story_time else None,
            "state": self.state.to_dict() if self.state else None,
        }


@dataclass
class Timeline:
    story: dict[str, Any]
    speakers: list[dict[str, Any]]
    events: list[TimelineEvent]
    initial_state: PlaybackState
    problems: list[Problem]

    @property
    def duration_ms(self) -> int:
        return self.events[-1].end if self.events else 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "story": {**self.story, "duration_ms": self.duration_ms, "event_count": len(self.events)},
            "speakers": self.speakers,
            "initial_state": self.initial_state.to_dict(),
            "events": [e.to_dict() for e in self.events],
            "problems": [p.to_dict() for p in self.problems],
        }


def merge_timing(overrides: dict[str, Any] | None) -> dict[str, Any]:
    timing = copy.deepcopy(DEFAULT_TIMING)
    for key, value in (overrides or {}).items():
        if key == "think_ranges" and isinstance(value, dict):
            timing["think_ranges"].update(value)
        else:
            timing[key] = value
    return timing


def billing_class(registry: SpeakerRegistry, speaker_id: str | None) -> str:
    speaker = registry.get(speaker_id) if speaker_id else None
    if speaker is None or speaker.role in ("developer", "system", "narrator"):
        return BILLING_NONE
    if speaker.cost_per_1k >= 10:
        return BILLING_PREMIUM
    if speaker.cost_per_1k > 0:
        return BILLING_DELEGATE
    return BILLING_FREE


def compile_timeline(
    story_id: str,
    raw_events: list[RawEvent],
    registry: SpeakerRegistry,
    story_meta: dict[str, Any],
    sections_meta: dict[str, dict[str, Any]] | None = None,
    timing_overrides: dict[str, Any] | None = None,
    documents: dict[str, dict[str, Any]] | None = None,
) -> Timeline:
    timing = merge_timing(timing_overrides)
    sections_meta = {k.strip().lower(): v for k, v in (sections_meta or {}).items()}
    documents = documents or {}
    problems: list[Problem] = []

    _attach_directives(raw_events, registry, timing, problems)
    _track_cadence(raw_events, registry)

    events: list[TimelineEvent] = []
    for index, raw in enumerate(raw_events):
        rng = random.Random(f"{story_id}:{index}:{raw.kind}:{raw.text[:32]}")
        events.append(_time_event(index, raw, registry, timing, rng, sections_meta, documents))

    previous: TimelineEvent | None = None
    for event, raw in zip(events, raw_events):
        speaker = registry.get(event.speaker) if event.speaker else None
        if event.kind == MESSAGE and speaker is not None and speaker.role == "developer" and "wait_ms" not in raw.extra.get("overrides", {}):
            # The developer needs time to read what was just produced before replying.
            previous_chars = previous.chars if previous is not None and previous.kind in (MESSAGE, PLANNING_LOG, REPORT, SYSTEM) else 0
            event.wait = max(timing["developer_min_wait_ms"], min(timing["developer_read_cap_ms"], int(previous_chars * timing["developer_read_ms_per_char"])))
        previous = event

    cursor = 0
    for event in events:
        event.start = cursor
        cursor = event.end

    deadline = StoryTime.parse(str(story_meta.get("deadline", ""))) if story_meta.get("deadline") else None
    initial = PlaybackState(
        deadline_minutes=deadline.minutes if deadline else None,
        credits_limit=float(story_meta.get("credits_limit", 8000)),
        acceptance_total=int(story_meta.get("acceptance_total", 6)),
        deliverables=[Deliverable(str(name)) for name in story_meta.get("deliverables", [])],
        cadence={s.id: {"tokens_per_sec": s.tokens_per_sec, "first_token_s": round(sum(s.first_token_ms) / 2000, 1), "cpu_only": False} for s in registry.all() if s.model},
    )
    if isinstance(story_meta.get("git"), dict):
        apply_ops(initial.git, [{"op": "init", **story_meta["git"]}])
    _assign_story_clock(events, raw_events, initial, timing, problems)
    _assign_economics(events, raw_events, registry, initial, problems)
    _assign_states(events, raw_events, registry, initial, sections_meta, problems)

    speakers = [s.to_dict() for s in registry.all()]
    return Timeline(story=dict(story_meta), speakers=speakers, events=events, initial_state=initial, problems=problems)


# ---------------------------------------------------------------------------
# Authored stage directions
# ---------------------------------------------------------------------------

_THINK_DIRECTION_RE = re.compile(r"thinking(?: indicator)?,?\s*(\d+)\s*-?\s*seconds?|(\d+)\s*-?\s*second thinking", re.IGNORECASE)
_STATUS_DIRECTION_RE = re.compile(r"status:\s*(.+?)\s*$", re.IGNORECASE)
_CURSOR_RE = re.compile(r"cursor blinks for (\w+) seconds?", re.IGNORECASE)
_DIAG_DOCS_RE = re.compile(r"documents claimed\s*(\d+)", re.IGNORECASE)
_DIAG_VERIFIED_RE = re.compile(r"verified features\s*(\d+)", re.IGNORECASE)
_WORD_NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}


def _leading_speaker(text: str, registry: SpeakerRegistry) -> str | None:
    """Resolve a speaker named at the start of a direction ("Primary Agent thinking, ...")."""
    words = re.findall(r"[A-Za-z][A-Za-z0-9.-]*", text)[:3]
    for length in (3, 2, 1):
        candidate = " ".join(words[:length])
        speaker = registry.resolve(candidate) if candidate else None
        if speaker is not None and speaker.role != "developer":
            return speaker.id
    return None


def _next_event(raw_events: list[RawEvent], start: int, kinds: set[str]) -> RawEvent | None:
    for candidate in raw_events[start + 1 :]:
        if candidate.kind in kinds:
            return candidate
        if candidate.kind == SECTION:
            return None
    return None


def _attach_directives(raw_events: list[RawEvent], registry: SpeakerRegistry, timing: dict[str, Any], problems: list[Problem]) -> None:
    """Resolve ``[PLAYBACK: ...]`` directions into overrides on the events they describe.

    Each direction is attached to the next relevant event; the proposal is recorded
    in ``extra["directive"]`` so the preparation report can show it for review.
    Explicit companion overrides always win.
    """
    for index, raw in enumerate(raw_events):
        if raw.kind != ANNOTATION:
            continue
        text = raw.text
        overrides = raw.extra.setdefault("overrides", {})
        if re.search(r"\b(leaves|left|remains|uncorrected|without correcting)\b", text, re.IGNORECASE) and re.match(r"^(the )?developer\b", text, re.IGNORECASE):
            previous = next((e for e in reversed(raw_events[:index]) if e.kind == MESSAGE), None)
            raw.extra["directive"] = {"applies_to": previous.eid if previous else None, "note": "Describes the preceding message; no playback change."}
            continue
        if re.match(r"^(the )?developer\b", text, re.IGNORECASE) or re.search(r"\bdeveloper (types|starts|begins)", text, re.IGNORECASE):
            target = _next_event(raw_events, index, {MESSAGE})
            speaker = registry.get(target.speaker) if target and target.speaker else None
            if target is None or speaker is None or speaker.role != "developer":
                problems.append(Problem("warning", "Developer composition direction is not followed by a developer message; ignored.", raw.line))
                continue
            target_overrides = target.extra.setdefault("overrides", {})
            cursor = _CURSOR_RE.search(text)
            if cursor:
                seconds = _WORD_NUMBERS.get(cursor.group(1).lower()) or (int(cursor.group(1)) if cursor.group(1).isdigit() else 3)
                target_overrides.setdefault("idle_ms", seconds * 1000)
                raw.extra["directive"] = {"applies_to": target.eid, "idle_ms": seconds * 1000}
                continue
            proposal = propose_compose(text, target.text)
            raw.extra["directive"] = {"applies_to": target.eid, "compose": proposal.to_dict()}
            if "compose" not in target_overrides:
                target_overrides["compose"] = {"steps": proposal.steps, "confidence": proposal.confidence, "source": "direction", "notes": proposal.notes}
                if proposal.cps and "cps" not in target_overrides:
                    target_overrides["cps"] = proposal.cps
                if proposal.confidence != "high":
                    problems.append(Problem("warning", f"Composition direction needs review ({proposal.confidence} confidence): {'; '.join(proposal.notes) or 'see preparation report'}", raw.line))
            continue
        think = _THINK_DIRECTION_RE.search(text)
        if think:
            seconds = int(think.group(1) or think.group(2))
            named = _leading_speaker(text, registry)
            if named is not None:
                target = next((e for e in raw_events[index + 1 :] if e.kind in (MESSAGE, MODEL_CARD, PLANNING_LOG, REPORT) and e.speaker == named), None)
                if target is not None and any(e.kind == SECTION for e in raw_events[index + 1 : raw_events.index(target)]):
                    target = None
            else:
                target = _next_event(raw_events, index, {MESSAGE, MODEL_CARD, PLANNING_LOG, REPORT})
                while target is not None and target.speaker and (registry.get(target.speaker) or registry.get(DEVELOPER)).role == "developer":
                    target = _next_event(raw_events, raw_events.index(target), {MESSAGE, MODEL_CARD, PLANNING_LOG, REPORT})
            if target is None:
                problems.append(Problem("warning", "Thinking direction has no following agent event; ignored.", raw.line))
                continue
            target_overrides = target.extra.setdefault("overrides", {})
            target_overrides.setdefault("narrative_think_s", seconds)
            status = _STATUS_DIRECTION_RE.search(text)
            if status:
                target_overrides.setdefault("thinking_label", status.group(1).rstrip("."))
                if not target_overrides["thinking_label"].endswith("..."):
                    target_overrides["thinking_label"] += "..."
            raw.extra["directive"] = {"applies_to": target.eid, "think_s": seconds, "status": status.group(1) if status else None}
            continue
        pause = re.match(r"^pause\s+(\d+)\s*seconds?", text, re.IGNORECASE)
        if pause and index > 0:
            raw_events[index - 1].extra.setdefault("overrides", {}).setdefault("hold_ms", int(pause.group(1)) * 1000)
            raw.extra["directive"] = {"applies_to": raw_events[index - 1].eid, "hold_ms": int(pause.group(1)) * 1000}
            continue
        docs = _DIAG_DOCS_RE.search(text)
        verified = _DIAG_VERIFIED_RE.search(text)
        if docs or verified:
            state = raw.extra.setdefault("state", {})
            if docs:
                state.setdefault("documents_generated", int(docs.group(1)))
            if verified:
                state.setdefault("acceptance_passed", int(verified.group(1)))
            raw.extra["directive"] = {"applies_to": raw.eid, "state": dict(state)}
            continue
        raw.extra["directive"] = {"applies_to": None, "note": "Informational direction; no playback effect."}


def _track_cadence(raw_events: list[RawEvent], registry: SpeakerRegistry) -> None:
    """Carry authored telemetry forward so each agent message knows its fictional cadence.

    Telemetry is scoped to its section: a new act or interlude returns every
    agent to its profile default unless the companion states otherwise.
    """
    current: dict[str, dict[str, Any]] = {}
    delegate_ids = [s.id for s in registry.all() if s.role == "delegate"]
    for raw in raw_events:
        if raw.kind == SECTION:
            if not raw.extra.get("overrides", {}).get("cadence_persist"):
                current = {}
            continue
        if raw.kind == TELEMETRY:
            payload = raw.extra.get("payload", {})
            target = payload.get("speaker") or (delegate_ids[0] if delegate_ids else None)
            if target is None:
                continue
            entry = current.setdefault(target, {})
            for key in ("tokens_per_sec", "first_token_s", "cpu_only"):
                if key in payload:
                    entry[key] = payload[key]
            payload["speaker"] = target
            raw.extra["cadence_update"] = {target: dict(entry)}
        elif raw.kind == MESSAGE and raw.speaker in current:
            raw.extra["cadence"] = dict(current[raw.speaker])
        explicit = raw.extra.get("overrides", {})
        if raw.kind == MESSAGE and raw.speaker and ("tokens_per_sec" in explicit or "first_token_ms" in explicit):
            entry = current.setdefault(raw.speaker, {})
            if "tokens_per_sec" in explicit:
                entry["tokens_per_sec"] = float(explicit["tokens_per_sec"])
            if "first_token_ms" in explicit:
                entry["first_token_s"] = float(explicit["first_token_ms"]) / 1000
            raw.extra["cadence"] = dict(entry)


# ---------------------------------------------------------------------------
# Timing
# ---------------------------------------------------------------------------


def _pick(rng: random.Random, span: Any) -> int:
    if isinstance(span, (int, float)):
        return int(span)
    lo, hi = float(span[0]), float(span[1])
    return int(rng.uniform(lo, hi))


def _complexity_for(raw: RawEvent, chars: int) -> str:
    if "shout" in raw.flags:
        return "simple"
    if "table" in raw.flags or chars > 700:
        return "investigation"
    if chars < 60:
        return "simple"
    if chars < 420:
        return "technical"
    return "architectural"


def _time_event(
    index: int,
    raw: RawEvent,
    registry: SpeakerRegistry,
    timing: dict[str, Any],
    rng: random.Random,
    sections_meta: dict[str, dict[str, Any]],
    documents: dict[str, dict[str, Any]],
) -> TimelineEvent:
    overrides: dict[str, Any] = raw.extra.get("overrides", {})
    payload: dict[str, Any] = dict(raw.extra.get("payload", {}))
    speaker = registry.get(raw.speaker) if raw.speaker else None
    chars = len(raw.text)
    section_meta = sections_meta.get((raw.section or "").strip().lower(), {})
    presentation = overrides.get("presentation")
    if isinstance(presentation, str):
        presentation = {"style": presentation}

    wait = think = prepare = type_ms = hold = 0
    activity: dict[str, Any] | None = None
    narrative: dict[str, Any] = {}

    if raw.kind == SECTION:
        hold = timing["section_hold_ms"]
    elif raw.kind == NARRATION:
        hold = timing["narration_hold_ms"]
        type_ms = min(int(chars / 400 * 1000), 1500)
    elif raw.kind == ANNOTATION:
        pass  # stage directions are resolved onto other events and take no time themselves
    elif raw.kind == VISUAL_CUE:
        pass  # contamination stage changes are instantaneous and invisible
    elif raw.kind == TELEMETRY:
        wait = 200
        hold = timing["telemetry_hold_ms"]
    elif raw.kind == GIT_EVENT:
        wait = 250
        hold = timing["git_hold_ms"]
    elif raw.kind == MODEL_CARD_CLOSE:
        hold = 900
    elif raw.kind == MODEL_CARD:
        narrative_think = float(overrides.get("narrative_think_s", 4))
        think = min(int(narrative_think * 1000), timing["think_cap_ms"])
        narrative["think_s"] = narrative_think
        prepare = 600
        fields = payload.get("fields", [])
        pauses = {p["group"]: int(p.get("ms") or 2000) for p in payload.get("pauses", [])}
        offset = 0
        last_group = 0
        for field_spec in fields:
            if field_spec["group"] != last_group:
                offset += pauses.get(field_spec["group"], 2000)
                last_group = field_spec["group"]
            field_spec["reveal_at"] = offset
            offset += timing["model_card_punchline_ms"] if field_spec["group"] > 0 else timing["model_card_field_ms"]
        type_ms = offset
        hold = 2500
        activity = {"kind": "provenance", "label": overrides.get("thinking_label") or "Primary Agent is retrieving model provenance...", "steps": []}
    elif raw.kind == ACTIVITY:
        think = int(overrides.get("think_ms", payload.get("duration_ms", timing["activity_default_ms"])))
        hold = 600
        activity = {"kind": payload.get("activity_kind", "generic"), "label": payload.get("label", "Working..."), "steps": payload.get("steps") or []}
    elif raw.kind in (DOCUMENT, FILE_CHANGE, MODEL_CHANGE):
        wait = 250
        hold = timing["card_hold_ms"]
        if raw.kind == DOCUMENT:
            filename = str(payload.get("filename"))
            real = documents.get(filename)
            payload["available"] = real is not None
            if real is not None:
                payload["url"] = real.get("url")
                payload.setdefault("doc_type", real.get("type"))
                payload.setdefault("revision", real.get("revision"))
                payload.setdefault("status", real.get("status"))
            payload.setdefault("count", 1)
    elif raw.kind == STATE:
        pass
    elif raw.kind == SYSTEM:
        wait = 300
        hold = timing["blocker_hold_ms"] if "blocker" in raw.flags else timing["notice_hold_ms"]
        type_ms = 0 if (speaker is None or speaker.instant) else _typing_duration(chars, speaker, raw, timing, rng)
    elif raw.kind == PLANNING_LOG:
        wait = 400
        prepare = _pick(rng, timing["prepare_ms"])
        type_ms = min(int(chars / timing["planning_log_cps"] * 1000), timing["type_cap_ms"])
        hold = 1200
    elif raw.kind == REPORT:
        think = _pick(rng, timing["think_ranges"]["technical"])
        prepare = _pick(rng, timing["prepare_ms"])
        type_ms = min(int(chars / timing["report_cps"] * 1000), timing["type_cap_long_ms"])
        hold = 2500
        activity = {"kind": "recovery", "label": "Recovering queued response...", "steps": []}
    elif raw.kind == MESSAGE:
        if speaker is not None and speaker.role == "developer":
            wait = timing["developer_min_wait_ms"]  # refined below using previous message length
            think = 0
            prepare = 0
            cps = float(overrides["cps"]) if "cps" in overrides else rng.uniform(speaker.cps_min, speaker.cps_max)
            compose_spec = overrides.get("compose")
            if isinstance(compose_spec, dict) and isinstance(compose_spec.get("steps"), list):
                steps = time_steps(compose_spec["steps"], cps, timing["backspace_ms"])
                type_ms = sum(int(s["ms"]) for s in steps)
                payload["compose"] = {**compose_spec, "steps": steps, "cps": round(cps, 1)}
            else:
                type_ms = _typing_duration(chars, speaker, raw, timing, rng)
                payload["compose"] = {"steps": time_steps([{"op": "type", "text": raw.text}], cps, timing["backspace_ms"]), "cps": round(cps, 1), "source": "plain"}
                if "shout" in raw.flags or chars > 600 or type_ms < payload["compose"]["steps"][0]["ms"]:
                    payload["compose"]["steps"][0]["ms"] = type_ms
            if "idle_ms" in overrides:
                wait += int(overrides["idle_ms"])
                payload["idle_ms"] = int(overrides["idle_ms"])
            hold = _pick(rng, timing["hold_ms"])
        elif speaker is not None and speaker.instant:
            wait = 300
            hold = timing["blocker_hold_ms"] if "blocker" in raw.flags else timing["notice_hold_ms"]
        else:
            complexity = overrides.get("complexity") or _complexity_for(raw, chars)
            scale = speaker.think_scale if speaker else 1.0
            think = int(_pick(rng, timing["think_ranges"][complexity]) * scale)
            if "narrative_think_s" in overrides:
                narrative["think_s"] = float(overrides["narrative_think_s"])
                think = min(int(narrative["think_s"] * 1000), timing["think_cap_ms"])
            cadence = raw.extra.get("cadence", {})
            tps = float(cadence.get("tokens_per_sec", speaker.tokens_per_sec if speaker else 30.0))
            output_tokens = max(1, math.ceil(chars / 4))
            first_token_ms = float(cadence["first_token_s"]) * 1000 if "first_token_s" in cadence else _pick(rng, speaker.first_token_ms if speaker else (300, 900))
            prepare = int(min(first_token_ms, timing["first_token_cap_ms"]))
            narrative_type_ms = output_tokens / max(tps, 0.1) * 1000
            if tps < timing["slow_tokens_per_sec"]:
                type_ms = int(min(narrative_type_ms, timing["slow_type_cap_ms"]))
            else:
                type_ms = _typing_duration(chars, speaker, raw, timing, rng) if speaker else 0
            narrative.update({
                "tokens_per_sec": tps,
                "first_token_s": round(first_token_ms / 1000, 1),
                "output_tokens": output_tokens,
                "generation_s": round(narrative_type_ms / 1000, 1),
                "cpu_only": bool(cadence.get("cpu_only", False)),
                "compressed": narrative_type_ms > type_ms + 50 or first_token_ms > prepare + 50 or ("think_s" in narrative and narrative["think_s"] * 1000 > think + 50),
            })
            hold = _pick(rng, timing["hold_ms"])
            if "shout" in raw.flags:
                hold = int(hold * 0.6)
            label = overrides.get("thinking_label") or _thinking_label(speaker, raw, registry, rng)
            activity = {"kind": "thinking", "label": label, "steps": []}

    activity_override = overrides.get("activity")
    if isinstance(activity_override, dict):
        activity = {"kind": "thinking", "label": "", "steps": [], **(activity or {}), **activity_override}
        if "duration_ms" in activity_override and raw.kind != ACTIVITY:
            think = int(activity_override["duration_ms"])
    elif isinstance(activity_override, str):
        activity = {**(activity or {"kind": "thinking", "steps": []}), "label": activity_override}

    wait = int(overrides.get("wait_ms", wait))
    think = int(overrides.get("think_ms", think))
    prepare = int(overrides.get("prepare_ms", prepare))
    type_ms = int(overrides.get("type_ms", type_ms))
    hold = int(overrides.get("hold_ms", hold))
    if "type_ms" in overrides and "compose" in payload and payload["compose"].get("steps"):
        # Keep the compose steps consistent with an explicit typing duration.
        steps = payload["compose"]["steps"]
        total = sum(int(s["ms"]) for s in steps) or 1
        for step in steps:
            step["ms"] = int(step["ms"] * type_ms / total)
        steps[-1]["ms"] += type_ms - sum(int(s["ms"]) for s in steps)

    if presentation is None and section_meta.get("presentation") and raw.kind == REPORT:
        presentation = {"style": section_meta["presentation"]}
    speaker_id = raw.speaker
    if raw.kind == REPORT and section_meta.get("speaker"):
        resolved = registry.resolve(str(section_meta["speaker"]))
        if resolved is not None:
            speaker_id = resolved.id

    return TimelineEvent(
        index=index,
        kind=raw.kind,
        speaker=speaker_id,
        target=raw.target,
        title=raw.title,
        text=raw.text,
        section=raw.section,
        flags=list(raw.flags),
        line=raw.line,
        wait=wait,
        think=think,
        prepare=prepare,
        type_ms=type_ms,
        hold=hold,
        activity=activity,
        presentation=presentation,
        payload=payload,
        story_time=raw.story_time,
        chars=chars,
        billing=billing_class(registry, speaker_id),
        eid=raw.eid,
        narrative=narrative,
    )


def _typing_duration(chars: int, speaker: Any, raw: RawEvent, timing: dict[str, Any], rng: random.Random) -> int:
    overrides = raw.extra.get("overrides", {})
    if "cps" in overrides:
        cps = float(overrides["cps"])
    else:
        cps = rng.uniform(speaker.cps_min, speaker.cps_max)
    if "shout" in raw.flags:
        cps *= 1.5
    if chars > 600:
        cps *= 1.3
    duration = int(chars / max(cps, 1) * 1000)
    cap = timing["type_cap_long_ms"] if chars > 900 else timing["type_cap_ms"]
    return min(duration, cap)


def _thinking_label(speaker: Any, raw: RawEvent, registry: SpeakerRegistry, rng: random.Random) -> str:
    if speaker is None:
        return "Working..."
    if raw.target:
        target = registry.get(raw.target)
        if target is not None:
            return f"{speaker.name} is briefing {target.name}..."
    if speaker.thinking_labels:
        return rng.choice(list(speaker.thinking_labels))
    return f"{speaker.name} is working..."


# ---------------------------------------------------------------------------
# Story clock
# ---------------------------------------------------------------------------


def _assign_story_clock(events: list[TimelineEvent], raw_events: list[RawEvent], initial: PlaybackState, timing: dict[str, Any], problems: list[Problem]) -> None:
    anchors: list[tuple[int, int]] = []
    last = -1
    for event in events:
        if event.story_time is None:
            continue
        if event.story_time.minutes < last:
            problems.append(Problem("warning", f"Story time '{event.story_time.label}' moves backwards and was ignored.", event.line))
            event.story_time = None
            continue
        last = event.story_time.minutes
        anchors.append((event.index, event.story_time.minutes))

    minutes: list[int] = [0] * len(events)
    if not anchors:
        per_event = timing["story_minutes_per_event"]
        for event in events:
            minutes[event.index] = event.index * per_event
        initial.story_minutes = 0
    else:
        first_index, first_minutes = anchors[0]
        initial.story_minutes = first_minutes
        for i in range(0, first_index + 1):
            minutes[i] = first_minutes
        for (a_idx, a_min), (b_idx, b_min) in zip(anchors, anchors[1:]):
            # Interpolate by elapsed playback time, but clamp the span so a long
            # off-screen gap is presented as a jump at the next anchor rather
            # than smeared over the preceding messages.
            span_ms = sum(events[i].duration for i in range(a_idx + 1, b_idx + 1)) or 1
            natural = (b_idx - a_idx) * timing["story_minutes_per_event"] * 3
            delta = b_min - a_min
            smooth = min(delta, natural)
            elapsed = 0
            for i in range(a_idx + 1, b_idx):
                elapsed += events[i].duration
                minutes[i] = a_min + int(smooth * elapsed / span_ms)
            minutes[b_idx] = b_min
        last_idx, last_min = anchors[-1]
        for i in range(last_idx + 1, len(events)):
            minutes[i] = last_min + (i - last_idx) * timing["story_minutes_per_event"]
    for event in events:
        event.payload["_story_minutes"] = minutes[event.index]


# ---------------------------------------------------------------------------
# Tokens and credits
# ---------------------------------------------------------------------------


def _interpolate_series(count: int, weights: list[float], anchors: list[tuple[int, float, bool]], problems: list[Problem], label: str) -> list[float]:
    """Per-event increments so that cumulative totals hit each anchor exactly.

    Deltas are spread across the events since the previous anchor in proportion
    to their natural weight, unless the anchor is flagged as a jump, in which
    case the whole delta lands on the anchor event itself.
    """
    increments = [0.0] * count
    prev_idx, prev_val = -1, 0.0
    for idx, value, jump in anchors:
        delta = value - prev_val
        span = list(range(prev_idx + 1, idx + 1))
        total_weight = sum(weights[i] for i in span)
        if delta < 0:
            problems.append(Problem("warning", f"{label} anchor at event {idx} ({value}) is lower than the previous total ({prev_val}); applied as a jump."))
            increments[idx] = delta
        elif jump or total_weight <= 0:
            increments[idx] = delta
        else:
            for i in span:
                increments[i] = delta * weights[i] / total_weight
        prev_idx, prev_val = idx, value
    for i in range(prev_idx + 1, count):
        increments[i] = weights[i]
    return increments


def _assign_economics(events: list[TimelineEvent], raw_events: list[RawEvent], registry: SpeakerRegistry, initial: PlaybackState, problems: list[Problem]) -> None:
    count = len(events)
    token_weights = {cls: [0.0] * count for cls in (BILLING_PREMIUM, BILLING_DELEGATE, BILLING_FREE)}
    credit_weights = [0.0] * count
    for event, raw in zip(events, raw_events):
        if event.kind not in (MESSAGE, PLANNING_LOG, REPORT) or event.billing == BILLING_NONE:
            continue
        speaker = registry.get(event.speaker) if event.speaker else None
        if speaker is None:
            continue
        visible = max(1, math.ceil(event.chars / 4))
        tokens = visible * max(speaker.token_multiplier, 1.0)
        token_weights[event.billing][event.index] = tokens
        credit_weights[event.index] = tokens * speaker.cost_per_1k / 1000.0

    anchors: dict[str, list[tuple[int, float, bool]]] = {"tokens_premium": [], "tokens_delegate": [], "tokens_free": [], "credits_used": []}
    for event, raw in zip(events, raw_events):
        state = raw.extra.get("state") or {}
        jump = bool(state.get("jump", False))
        for key in ("tokens_premium", "tokens_delegate", "tokens_free"):
            if key in state:
                anchors[key].append((event.index, float(state[key]), jump))
        if "credits_used" in state:
            anchors["credits_used"].append((event.index, float(state["credits_used"]), jump))
        elif "credits_remaining" in state:
            anchors["credits_used"].append((event.index, initial.credits_limit - float(state["credits_remaining"]), jump))

    series = {
        BILLING_PREMIUM: _interpolate_series(count, token_weights[BILLING_PREMIUM], anchors["tokens_premium"], problems, "tokens_premium"),
        BILLING_DELEGATE: _interpolate_series(count, token_weights[BILLING_DELEGATE], anchors["tokens_delegate"], problems, "tokens_delegate"),
        BILLING_FREE: _interpolate_series(count, token_weights[BILLING_FREE], anchors["tokens_free"], problems, "tokens_free"),
    }
    credits = _interpolate_series(count, credit_weights, anchors["credits_used"], problems, "credits_used")
    for event in events:
        event.payload["_tokens"] = {cls: series[cls][event.index] for cls in series}
        event.payload["_credits"] = credits[event.index]


def _assign_states(
    events: list[TimelineEvent],
    raw_events: list[RawEvent],
    registry: SpeakerRegistry,
    initial: PlaybackState,
    sections_meta: dict[str, dict[str, Any]],
    problems: list[Problem],
) -> None:
    state = copy.deepcopy(initial)
    state.session_status = "active"
    premium_acc = delegate_acc = free_acc = 0.0
    credits_acc = 0.0
    for event, raw in zip(events, raw_events):
        tokens = event.payload.pop("_tokens", {})
        premium_acc += tokens.get(BILLING_PREMIUM, 0.0)
        delegate_acc += tokens.get(BILLING_DELEGATE, 0.0)
        free_acc += tokens.get(BILLING_FREE, 0.0)
        credits_acc += event.payload.pop("_credits", 0.0)
        state.tokens_premium = int(round(premium_acc))
        state.tokens_delegate = int(round(delegate_acc))
        state.tokens_free = int(round(free_acc))
        state.credits_used = min(credits_acc, state.credits_limit)
        state.story_minutes = event.payload.pop("_story_minutes", state.story_minutes)

        if event.kind == SECTION:
            state.section = event.title
            meta = sections_meta.get((event.title or "").strip().lower(), {})
            if meta.get("task"):
                state.current_task = meta["task"]
            if meta.get("stage"):
                state.current_stage = meta["stage"]
        speaker = registry.get(event.speaker) if event.speaker else None
        if speaker is not None and speaker.role not in ("developer", "system", "narrator") and event.kind in (MESSAGE, PLANNING_LOG, ACTIVITY, REPORT):
            state.current_agent = speaker.id
            if speaker.model and event.kind == MESSAGE:
                state.active_model = speaker.model
        if event.kind == MESSAGE and speaker is not None and speaker.role == "developer":
            state.current_agent = None
        if "blocker" in event.flags:
            summary = re.sub(r"[*_`]", "", event.text.splitlines()[0]).strip()
            summary = re.sub(r"^BLOCKER:\s*", "", summary)[:90]
            state.blockers.append(summary)
            state.blockers_total += 1
        if event.kind == DOCUMENT:
            state.documents_generated += int(event.payload.get("count", 1) or 1)
        if event.kind == FILE_CHANGE:
            path = str(event.payload.get("path"))
            action = str(event.payload.get("action", "modified"))
            if action in ("restored", "reverted", "deleted"):
                state.files_modified = [p for p in state.files_modified if p != path]
            elif path not in state.files_modified:
                state.files_modified.append(path)
        if event.kind == MODEL_CHANGE:
            state.active_model = str(event.payload.get("model"))
            event.payload.setdefault("classification", "Coding Specialist")
        if event.kind == ACTIVITY and (event.activity or {}).get("kind") == "compression":
            state.context_compressions += 1
        if event.kind == SYSTEM and re.search(r"\bSESSION\b.*\bTERMINAT", event.title or "", re.IGNORECASE):
            state.session_status = "terminated"
        if (event.presentation or {}).get("style") == "deliverables" or (event.presentation or {}).get("deliverables_from_table"):
            _apply_table_deliverables(state, event)

        # CAD-01/02: fictional cadence per agent, updated by authored telemetry.
        if event.kind == TELEMETRY:
            for speaker_id, entry in (raw.extra.get("cadence_update") or {}).items():
                state.cadence.setdefault(speaker_id, {}).update(entry)
            state.last_telemetry = {k: v for k, v in event.payload.items() if k not in ("direction",)}
            if "tokens_per_sec" in event.payload and event.payload.get("speaker"):
                state.current_agent = event.payload["speaker"]
        if event.kind == MESSAGE and event.narrative.get("tokens_per_sec") and speaker is not None:
            state.cadence.setdefault(speaker.id, {}).update({"tokens_per_sec": event.narrative["tokens_per_sec"], "first_token_s": event.narrative["first_token_s"], "cpu_only": event.narrative.get("cpu_only", False)})

        # Contamination stages (deterministic, driven by authored cues or explicit state).
        if event.kind == VISUAL_CUE:
            stage = event.payload.get("stage")
            state.contamination = int(stage) if stage is not None else min(3, state.contamination + 1)
            event.payload["stage"] = state.contamination

        # CodeSquire model card reveal / dismissal.
        if event.kind == MODEL_CARD:
            state.model_card = {"model": event.payload.get("model"), "title": event.title, "fields": copy.deepcopy(event.payload.get("fields", [])), "open": True, "pinned": True, "event_index": event.index}
        if event.kind == MODEL_CARD_CLOSE and state.model_card is not None:
            state.model_card = {**state.model_card, "open": False}

        # Fictional Git state.
        if event.kind == GIT_EVENT:
            ops = event.payload.get("ops") or []
            git_problems = apply_ops(state.git, ops, event.payload.get("summary"))
            for message in git_problems:
                problems.append(Problem("error", f"git_event dependency problem: {message}", event.line))
            event.payload["git_after"] = state.git.to_dict()
            if event.payload.get("badge"):
                state.git.badge = event.payload["badge"]
                state.git.badge_level = event.payload.get("badge_level", state.git.badge_level)

        explicit = raw.extra.get("state") or {}
        _apply_explicit_state(state, explicit, registry)
        event.state = copy.deepcopy(state)


def _apply_table_deliverables(state: PlaybackState, event: TimelineEvent) -> None:
    for line in event.text.splitlines():
        match = _PERCENT_ROW_RE.match(line.strip())
        if not match:
            continue
        name, pct = match.group("name").strip(), float(match.group("pct"))
        _set_deliverable(state, name, pct)


def _set_deliverable(state: PlaybackState, name: str, pct: float) -> None:
    for d in state.deliverables:
        if d.name.lower() == name.lower():
            d.progress = pct
            return
    state.deliverables.append(Deliverable(name, pct))


def _apply_explicit_state(state: PlaybackState, explicit: dict[str, Any], registry: SpeakerRegistry) -> None:
    for key, value in explicit.items():
        if key in ("tokens_premium", "tokens_delegate", "tokens_free", "credits_used", "credits_remaining", "jump"):
            continue  # handled by anchored interpolation
        if key == "deliverables":
            items = value.items() if isinstance(value, dict) else [(d.get("name"), d.get("progress", 0)) if isinstance(d, dict) else (d, 0) for d in value]
            for name, pct in items:
                _set_deliverable(state, str(name), float(pct))
        elif key == "blockers":
            state.blockers = [str(b) for b in (value or [])]
        elif key == "files_modified":
            state.files_modified = [str(p) for p in (value or [])]
        elif key == "current_agent":
            speaker = registry.resolve(str(value)) if value else None
            state.current_agent = speaker.id if speaker else None
        elif key == "deliverables_completed":
            continue  # derived
        elif key == "contamination":
            state.contamination = max(0, min(3, int(value)))
        elif key == "cadence":
            for speaker_id, entry in (value or {}).items():
                resolved = registry.resolve(str(speaker_id))
                if resolved is not None and isinstance(entry, dict):
                    state.cadence.setdefault(resolved.id, {}).update(entry)
        elif key == "model_card":
            if value in (None, False):
                state.model_card = None
            elif isinstance(value, dict) and state.model_card is not None:
                state.model_card = {**state.model_card, **value}
        elif key == "git":
            if isinstance(value, dict):
                apply_ops(state.git, [{"op": "set", **value}])
        elif hasattr(state, key):
            setattr(state, key, value)

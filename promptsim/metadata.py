"""Companion playback metadata.

A story may ship a ``<name>.playback.yaml`` / ``.yml`` / ``.json`` file next to
its Markdown. The companion never changes the story text; it attaches playback
behaviour (timing, activity indicators, authoritative diagnostic totals,
document-generation events, file changes, model changes, presentation hints)
to parsed events, selected with small match expressions.

Schema overview::

    story:        title, subtitle, description, project, order, hidden,
                  credits_limit, deadline, acceptance_total, deliverables
    speakers:     {speaker_id: {field: value}}      # overrides / additions
    sections:     {"heading": {kind, task, stage, speaker, presentation}}
    timing:       global timing overrides (see timeline.DEFAULT_TIMING)
    documents:    [{filename, path, type, revision, status}]  # real files
    events:       [ {match: {...}, set: {...}, state: {...}},
                    {insert: before|after, match: {...}, event: {...}} ]
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .compose import validate_steps
from .config import COMPANION_SUFFIXES
from .gitsim import validate_ops
from .models import ALL_KINDS, Problem, RawEvent, StoryTime
from .speakers import NARRATOR, PLATFORM, SPEAKER_FIELDS, SpeakerRegistry

MATCH_KEYS = {"id", "speaker", "kind", "contains", "starts_with", "title", "line", "index", "occurrence", "section"}
SET_KEYS = {
    "wait_ms",
    "think_ms",
    "prepare_ms",
    "type_ms",
    "hold_ms",
    "complexity",
    "cps",
    "activity",
    "presentation",
    "story_time",
    "flags",
    "title",
    "speaker",
    "target",
    "thinking_label",
    # cadence (CAD-01..07)
    "compose",
    "tokens_per_sec",
    "first_token_ms",
    "narrative_think_s",
    "idle_ms",
    # git / model card payload adjustments
    "git",
    "badge",
    "badge_level",
    "kind",
}
STATE_KEYS = {
    "tokens_premium",
    "tokens_delegate",
    "tokens_free",
    "credits_used",
    "credits_remaining",
    "documents_generated",
    "acceptance_passed",
    "deliverables",
    "deliverables_completed",
    "blockers",
    "current_agent",
    "current_task",
    "current_stage",
    "estimated_completion",
    "active_model",
    "context_compressions",
    "session_status",
    "files_modified",
    "jump",
    "contamination",
    "cadence",
    "model_card",
    "git",
}
INSERT_EVENT_KEYS = {
    "kind",
    "speaker",
    "target",
    "title",
    "text",
    "label",
    "duration_ms",
    "steps",
    "activity_kind",
    "filename",
    "doc_type",
    "revision",
    "status",
    "count",
    "path",
    "action",
    "model",
    "classification",
    "cost_per_1k",
    "presentation",
    "flags",
    "story_time",
    "state",
    "wait_ms",
    "hold_ms",
    "think_ms",
    "type_ms",
    "prepare_ms",
    "complexity",
    "git",
    "badge",
    "badge_level",
    "summary",
    "fields",
    "tokens_per_sec",
    "first_token_s",
    "cpu_only",
    "eta_s",
    "percent_complete",
}


@dataclass
class CompanionData:
    path: Path | None
    story: dict[str, Any] = field(default_factory=dict)
    speakers: dict[str, dict[str, Any]] = field(default_factory=dict)
    sections: dict[str, dict[str, Any]] = field(default_factory=dict)
    timing: dict[str, Any] = field(default_factory=dict)
    documents: list[dict[str, Any]] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)

    @property
    def errors(self) -> list[Problem]:
        return [p for p in self.problems if p.level == "error"]


def find_companion(markdown_path: Path) -> Path | None:
    for suffix in COMPANION_SUFFIXES:
        candidate = markdown_path.with_name(markdown_path.stem + suffix)
        if candidate.is_file():
            return candidate
    return None


def load_companion(path: Path | None) -> CompanionData:
    """Load and structurally validate a companion file. Missing file -> empty data."""
    data = CompanionData(path=path)
    if path is None:
        return data
    source = path.name
    try:
        raw_text = path.read_text(encoding="utf-8")
        raw = json.loads(raw_text) if path.suffix == ".json" else yaml.safe_load(raw_text)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        data.problems.append(Problem("error", f"Companion file could not be parsed: {exc}", source=source))
        return data
    if raw is None:
        return data
    if not isinstance(raw, dict):
        data.problems.append(Problem("error", "Companion file must contain a mapping at the top level.", source=source))
        return data

    def section(name: str, expected: type) -> Any:
        value = raw.get(name)
        if value is None:
            return expected()
        if not isinstance(value, expected):
            data.problems.append(Problem("error", f"'{name}' must be a {expected.__name__}.", source=source))
            return expected()
        return value

    data.story = section("story", dict)
    data.speakers = section("speakers", dict)
    data.sections = section("sections", dict)
    data.timing = section("timing", dict)
    data.documents = section("documents", list)
    data.events = section("events", list)
    _validate_story(data, source)
    _validate_speakers(data, source)
    _validate_documents(data, source)
    _validate_event_rules(data, source)
    return data


def _validate_story(data: CompanionData, source: str) -> None:
    story = data.story
    for key in ("credits_limit", "acceptance_total", "order"):
        if key in story and not isinstance(story[key], (int, float)):
            data.problems.append(Problem("error", f"story.{key} must be numeric.", source=source))
    if "deadline" in story and StoryTime.parse(str(story["deadline"])) is None:
        data.problems.append(Problem("error", f"story.deadline '{story['deadline']}' is not a recognisable day and time.", source=source))
    if "deliverables" in story and not isinstance(story["deliverables"], list):
        data.problems.append(Problem("error", "story.deliverables must be a list of names.", source=source))


def _validate_speakers(data: CompanionData, source: str) -> None:
    for speaker_id, fields in data.speakers.items():
        if not isinstance(fields, dict):
            data.problems.append(Problem("error", f"speakers.{speaker_id} must be a mapping.", source=source))
            continue
        unknown = set(fields) - SPEAKER_FIELDS
        if unknown:
            data.problems.append(Problem("error", f"speakers.{speaker_id} has unknown fields: {sorted(unknown)}", source=source))


def _validate_documents(data: CompanionData, source: str) -> None:
    for i, doc in enumerate(data.documents):
        if not isinstance(doc, dict) or "filename" not in doc:
            data.problems.append(Problem("error", f"documents[{i}] must be a mapping with a 'filename'.", source=source))
            continue
        if "path" in doc and (".." in Path(str(doc["path"])).parts or Path(str(doc["path"])).is_absolute()):
            data.problems.append(Problem("error", f"documents[{i}].path must be a relative path inside the content directory.", source=source))


def _validate_event_rules(data: CompanionData, source: str) -> None:
    for i, rule in enumerate(data.events):
        where = f"events[{i}]"
        if not isinstance(rule, dict):
            data.problems.append(Problem("error", f"{where} must be a mapping.", source=source))
            continue
        match = rule.get("match")
        if not isinstance(match, dict) or not match:
            data.problems.append(Problem("error", f"{where}.match is required and must be a non-empty mapping.", source=source))
        else:
            unknown = set(match) - MATCH_KEYS
            if unknown:
                data.problems.append(Problem("error", f"{where}.match has unknown keys: {sorted(unknown)}", source=source))
        if "insert" in rule:
            if rule["insert"] not in ("before", "after"):
                data.problems.append(Problem("error", f"{where}.insert must be 'before' or 'after'.", source=source))
            event = rule.get("event")
            if not isinstance(event, dict):
                data.problems.append(Problem("error", f"{where}.event is required for inserts.", source=source))
            else:
                _validate_inserted_event(data, event, where, source)
        else:
            unknown = set(rule) - {"match", "set", "state", "note"}
            if unknown:
                data.problems.append(Problem("error", f"{where} has unknown keys: {sorted(unknown)}", source=source))
            if "set" in rule:
                if not isinstance(rule["set"], dict):
                    data.problems.append(Problem("error", f"{where}.set must be a mapping.", source=source))
                else:
                    unknown = set(rule["set"]) - SET_KEYS
                    if unknown:
                        data.problems.append(Problem("error", f"{where}.set has unknown keys: {sorted(unknown)}", source=source))
                    _validate_timing_values(data, rule["set"], where + ".set", source)
            if "state" in rule:
                _validate_state(data, rule["state"], where + ".state", source)


def _validate_inserted_event(data: CompanionData, event: dict[str, Any], where: str, source: str) -> None:
    kind = event.get("kind")
    if kind not in ALL_KINDS:
        data.problems.append(Problem("error", f"{where}.event.kind '{kind}' is not a supported event kind.", source=source))
    unknown = set(event) - INSERT_EVENT_KEYS
    if unknown:
        data.problems.append(Problem("error", f"{where}.event has unknown keys: {sorted(unknown)}", source=source))
    required = {
        "activity": ("label",),
        "document": ("filename",),
        "file_change": ("path",),
        "model_change": ("model",),
        "message": ("speaker", "text"),
        "planning_log": ("speaker", "text"),
        "system": ("text",),
        "narration": ("text",),
        "state": ("state",),
        "telemetry": ("text",),
        "git_event": ("text",),
        "model_card": ("model", "fields"),
    }.get(kind, ())
    for key in required:
        if key not in event:
            data.problems.append(Problem("error", f"{where}.event of kind '{kind}' requires '{key}'.", source=source))
    if "state" in event:
        _validate_state(data, event["state"], where + ".event.state", source)
    _validate_timing_values(data, event, where + ".event", source)


def _validate_timing_values(data: CompanionData, values: dict[str, Any], where: str, source: str) -> None:
    for key in ("wait_ms", "think_ms", "prepare_ms", "type_ms", "hold_ms", "duration_ms", "idle_ms", "first_token_ms"):
        if key in values:
            value = values[key]
            if not isinstance(value, (int, float)) or value < 0 or value > 120_000:
                data.problems.append(Problem("error", f"{where}.{key} must be between 0 and 120000 milliseconds.", source=source))
    if "story_time" in values and StoryTime.parse(str(values["story_time"])) is None:
        data.problems.append(Problem("error", f"{where}.story_time '{values['story_time']}' is not a recognisable day and time.", source=source))
    if "complexity" in values and values["complexity"] not in ("none", "simple", "technical", "architectural", "investigation", "absurd"):
        data.problems.append(Problem("error", f"{where}.complexity '{values['complexity']}' is not a known level.", source=source))
    if "tokens_per_sec" in values and (not isinstance(values["tokens_per_sec"], (int, float)) or not 0.1 <= values["tokens_per_sec"] <= 1000):
        data.problems.append(Problem("error", f"{where}.tokens_per_sec must be between 0.1 and 1000.", source=source))
    if "narrative_think_s" in values and (not isinstance(values["narrative_think_s"], (int, float)) or values["narrative_think_s"] < 0):
        data.problems.append(Problem("error", f"{where}.narrative_think_s must be a non-negative number.", source=source))
    if "compose" in values:
        compose = values["compose"]
        if not isinstance(compose, dict):
            data.problems.append(Problem("error", f"{where}.compose must be a mapping with 'steps'.", source=source))
        else:
            for message in validate_steps(compose.get("steps")):
                data.problems.append(Problem("error", f"{where}.{message}", source=source))
    if "git" in values:
        for message in validate_ops(values["git"]):
            data.problems.append(Problem("error", f"{where}.git.{message}", source=source))


def _validate_state(data: CompanionData, state: Any, where: str, source: str) -> None:
    if not isinstance(state, dict):
        data.problems.append(Problem("error", f"{where} must be a mapping.", source=source))
        return
    unknown = set(state) - STATE_KEYS
    if unknown:
        data.problems.append(Problem("error", f"{where} has unknown keys: {sorted(unknown)}", source=source))
    for key in ("tokens_premium", "tokens_delegate", "tokens_free", "credits_used", "credits_remaining", "documents_generated", "acceptance_passed", "context_compressions"):
        if key in state and (not isinstance(state[key], (int, float)) or state[key] < 0):
            data.problems.append(Problem("error", f"{where}.{key} must be a non-negative number.", source=source))
    if "deliverables" in state:
        deliverables = state["deliverables"]
        items = deliverables.values() if isinstance(deliverables, dict) else deliverables
        if not isinstance(deliverables, (dict, list)):
            data.problems.append(Problem("error", f"{where}.deliverables must be a mapping of name -> percent or a list.", source=source))
        else:
            for value in items:
                pct = value.get("progress") if isinstance(value, dict) else value
                if not isinstance(pct, (int, float)) or pct < 0 or pct > 100:
                    data.problems.append(Problem("error", f"{where}.deliverables contains a progress value outside 0-100.", source=source))


# ---------------------------------------------------------------------------
# Applying rules to parsed events
# ---------------------------------------------------------------------------


def _event_matches(event: RawEvent, position: int, match: dict[str, Any], registry: SpeakerRegistry) -> bool:
    if "id" in match and event.eid != str(match["id"]):
        return False
    if "speaker" in match:
        wanted = registry.resolve(str(match["speaker"]))
        if wanted is None or event.speaker != wanted.id:
            return False
    if "kind" in match and event.kind != match["kind"]:
        return False
    if "contains" in match and str(match["contains"]) not in (event.text or ""):
        return False
    if "starts_with" in match and not (event.text or "").startswith(str(match["starts_with"])):
        return False
    if "title" in match and (event.title or "").strip().lower() != str(match["title"]).strip().lower():
        return False
    if "section" in match and (event.section or "").strip().lower() != str(match["section"]).strip().lower():
        return False
    if "line" in match and event.line != match["line"]:
        return False
    if "index" in match and position != match["index"]:
        return False
    return True


def _describe_match(match: dict[str, Any]) -> str:
    return ", ".join(f"{k}={v!r}" for k, v in match.items() if k != "occurrence")


def apply_companion(events: list[RawEvent], companion: CompanionData, registry: SpeakerRegistry) -> tuple[list[RawEvent], list[Problem]]:
    """Return a new event list with companion rules applied, plus any problems."""
    problems: list[Problem] = []
    source = companion.path.name if companion.path else "companion"
    # Work on a copy so the parsed events can be reused.
    working: list[RawEvent] = [_clone(e) for e in events]
    parsed_identity = list(working)  # positions refer to parsed events only

    pending_inserts: list[tuple[RawEvent, str, RawEvent]] = []  # (anchor, where, new_event)
    for i, rule in enumerate(companion.events):
        if not isinstance(rule, dict) or not isinstance(rule.get("match"), dict):
            continue
        match = dict(rule["match"])
        occurrence = match.pop("occurrence", None)
        candidates = [(pos, e) for pos, e in enumerate(parsed_identity) if _event_matches(e, pos, match, registry)]
        if not candidates:
            problems.append(Problem("error", f"events[{i}] matched no event ({_describe_match(match)}).", source=source))
            continue
        if occurrence is not None:
            if not isinstance(occurrence, int) or occurrence < 1 or occurrence > len(candidates):
                problems.append(Problem("error", f"events[{i}] occurrence {occurrence} is out of range (1-{len(candidates)}).", source=source))
                continue
            target = candidates[occurrence - 1][1]
        elif len(candidates) > 1:
            lines = ", ".join(str(e.line) for _, e in candidates[:6])
            problems.append(
                Problem("error", f"events[{i}] is ambiguous: {len(candidates)} events match ({_describe_match(match)}); add 'occurrence'. Lines: {lines}", source=source)
            )
            continue
        else:
            target = candidates[0][1]

        if "insert" in rule:
            spec = rule.get("event")
            if isinstance(spec, dict):
                new_event = _build_inserted_event(spec, target, registry, problems, f"events[{i}]", source)
                if new_event is not None:
                    pending_inserts.append((target, rule["insert"], new_event))
            continue
        _apply_set(target, rule.get("set") or {}, registry, problems, f"events[{i}]", source)
        if isinstance(rule.get("state"), dict):
            target.extra.setdefault("state", {}).update(rule["state"])

    after_counts: dict[int, int] = {}
    for anchor, where, new_event in pending_inserts:
        position = working.index(anchor)
        if where == "before":
            working.insert(position, new_event)
        else:
            offset = after_counts.get(id(anchor), 0) + 1
            working.insert(position + offset, new_event)
            after_counts[id(anchor)] = offset
    return working, problems


def _clone(event: RawEvent) -> RawEvent:
    return RawEvent(
        kind=event.kind,
        text=event.text,
        speaker=event.speaker,
        target=event.target,
        title=event.title,
        label=event.label,
        section=event.section,
        story_time=event.story_time,
        line=event.line,
        eid=event.eid,
        flags=list(event.flags),
        extra={**copy.deepcopy(event.extra)},
    )


def _apply_set(event: RawEvent, values: dict[str, Any], registry: SpeakerRegistry, problems: list[Problem], where: str, source: str) -> None:
    overrides = event.extra.setdefault("overrides", {})
    for key, value in values.items():
        if key == "story_time":
            parsed = StoryTime.parse(str(value))
            if parsed is not None:
                event.story_time = parsed
        elif key == "flags":
            event.flags = sorted(set(event.flags) | set(value))
        elif key in ("speaker", "target"):
            speaker = registry.resolve(str(value))
            if speaker is None:
                problems.append(Problem("error", f"{where}.set.{key} '{value}' is not a known speaker.", source=source))
            else:
                setattr(event, key, speaker.id)
        elif key == "title":
            event.title = str(value)
        elif key == "kind":
            if value in ALL_KINDS:
                event.kind = str(value)
            else:
                problems.append(Problem("error", f"{where}.set.kind '{value}' is not a supported event kind.", source=source))
        elif key in ("git", "badge", "badge_level"):
            payload = event.extra.setdefault("payload", {})
            payload["ops" if key == "git" else key] = value
        else:
            overrides[key] = value


def _build_inserted_event(spec: dict[str, Any], anchor: RawEvent, registry: SpeakerRegistry, problems: list[Problem], where: str, source: str) -> RawEvent | None:
    kind = spec.get("kind")
    if kind not in ALL_KINDS:
        return None
    speaker_id = None
    if spec.get("speaker"):
        speaker = registry.resolve(str(spec["speaker"]))
        if speaker is None:
            problems.append(Problem("error", f"{where}.event.speaker '{spec['speaker']}' is not a known speaker.", source=source))
            return None
        speaker_id = speaker.id
    elif kind == "system":
        speaker_id = PLATFORM
    elif kind == "narration":
        speaker_id = NARRATOR
    target_id = None
    if spec.get("target"):
        target = registry.resolve(str(spec["target"]))
        if target is None:
            problems.append(Problem("error", f"{where}.event.target '{spec['target']}' is not a known speaker.", source=source))
        else:
            target_id = target.id
    event = RawEvent(
        kind=kind,
        text=str(spec.get("text") or ""),
        speaker=speaker_id,
        target=target_id,
        title=spec.get("title") or spec.get("label"),
        label=spec.get("label"),
        section=anchor.section,
        story_time=StoryTime.parse(str(spec["story_time"])) if spec.get("story_time") else None,
        line=anchor.line,
        flags=sorted(set(spec.get("flags") or [])),
        extra={"inserted": True, "overrides": {}},
    )
    payload_keys = {"label", "duration_ms", "steps", "activity_kind", "filename", "doc_type", "revision", "status", "count", "path", "action", "model", "classification", "cost_per_1k", "badge", "badge_level", "summary", "fields", "tokens_per_sec", "first_token_s", "cpu_only", "eta_s", "percent_complete"}
    event.extra["payload"] = {k: spec[k] for k in payload_keys if k in spec}
    if kind == "git_event":
        event.extra["payload"]["ops"] = list(spec.get("git") or [])
        event.extra["payload"].setdefault("summary", str(spec.get("text") or spec.get("summary") or ""))
    if kind == "telemetry":
        event.extra["payload"].setdefault("fields", [part.strip() for part in str(spec.get("text") or "").split("|") if part.strip()])
        if spec.get("speaker"):
            event.extra["payload"]["speaker"] = speaker_id
    if kind == "model_card":
        fields = []
        for i, item in enumerate(spec.get("fields") or []):
            if isinstance(item, dict) and "key" in item:
                fields.append({"key": str(item["key"]), "value": str(item.get("value", "")), "group": int(item.get("group", 0)), "struck": "~~" in str(item.get("value", "")), "line": anchor.line})
        event.extra["payload"]["fields"] = fields
        event.extra["payload"]["model"] = spec.get("model") or spec.get("title")
        event.title = spec.get("title") or f"{spec.get('model', 'Model')}: Model Card"
    for key in ("wait_ms", "hold_ms", "think_ms", "type_ms", "prepare_ms", "complexity", "presentation"):
        if key in spec:
            event.extra["overrides"][key] = spec[key]
    if isinstance(spec.get("state"), dict):
        event.extra["state"] = dict(spec["state"])
    if kind == "activity" and "duration_ms" in spec:
        event.extra["overrides"]["think_ms"] = spec["duration_ms"]
    return event


_SLUG_RE = re.compile(r"[^a-z0-9]+")


def slugify(text: str) -> str:
    return _SLUG_RE.sub("-", text.lower()).strip("-")

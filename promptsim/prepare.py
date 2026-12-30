"""Story preparation workflow: import -> prepare -> review -> validate -> publish.

A *staged package* lives in ``<content_dir>/_staging/<story_id>/`` and holds:

    <name>.md                 untouched copy of the source
    <name>.playback.yaml      generated companion (editable)
    preparation-report.json   what was recognised, what needs review
    documents/                optional supporting files

Publishing copies the package into the content directory where the library
discovers it. Story ids stay stable across re-preparation because companion
rules are keyed by content-derived event ids (see parser.assign_event_ids).
"""

from __future__ import annotations

import copy
import json
import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from .config import COMPANION_SUFFIXES
from .library import STORY_ID_RE, StoryLibrary, discover_story_files, load_story_package
from .metadata import _event_matches, load_companion
from .models import ANNOTATION, GIT_EVENT, MESSAGE, MODEL_CARD, NARRATION, PLANNING_LOG, REPORT, SECTION, SYSTEM, TELEMETRY, VISUAL_CUE, Problem, RawEvent
from .parser import parse_story
from .speakers import DEFAULT_SPEAKERS, SpeakerRegistry
from .timeline import DEFAULT_TIMING

STAGING_DIRNAME = "_staging"

PRESETS: dict[str, dict[str, Any]] = {
    "natural": {},
    "fast_preview": {
        "think_ranges": {"simple": [150, 500], "technical": [500, 1500], "architectural": [1000, 2500], "investigation": [1500, 3500], "absurd": [2000, 5000]},
        "prepare_ms": [100, 300],
        "hold_ms": [250, 500],
        "type_cap_ms": 3000,
        "type_cap_long_ms": 5000,
        "slow_type_cap_ms": 3500,
        "first_token_cap_ms": 1200,
        "think_cap_ms": 4000,
        "section_hold_ms": 1200,
        "narration_hold_ms": 1000,
        "activity_default_ms": 1500,
        "notice_hold_ms": 1200,
        "blocker_hold_ms": 2000,
        "card_hold_ms": 700,
        "telemetry_hold_ms": 1000,
        "git_hold_ms": 1200,
        "developer_read_cap_ms": 1500,
        "model_card_field_ms": 350,
        "model_card_punchline_ms": 600,
    },
    "dramatic": {
        "think_ranges": {"simple": [800, 3000], "technical": [3000, 9000], "architectural": [6000, 14000], "investigation": [9000, 20000], "absurd": [12000, 28000]},
        "prepare_ms": [500, 1400],
        "hold_ms": [1200, 2600],
        "slow_type_cap_ms": 14000,
        "first_token_cap_ms": 6000,
        "think_cap_ms": 18000,
        "section_hold_ms": 3800,
        "blocker_hold_ms": 6000,
        "notice_hold_ms": 3500,
        "telemetry_hold_ms": 3200,
        "git_hold_ms": 3400,
        "model_card_field_ms": 1300,
        "model_card_punchline_ms": 2200,
    },
}

_PERCENT_ROW_RE = re.compile(r"^\|\s*([^|]+?)\s*\|\s*\d{1,3}(?:\.\d+)?\s*%\s*\|\s*$")


@dataclass
class PreparationReport:
    story_id: str
    source: str
    title: str | None
    revision: str | None
    preset: str
    counts: dict[str, int] = field(default_factory=dict)
    sections: list[dict[str, Any]] = field(default_factory=list)
    speakers: dict[str, dict[str, Any]] = field(default_factory=dict)
    unknown_speakers: list[dict[str, Any]] = field(default_factory=list)
    uncertain: list[dict[str, Any]] = field(default_factory=list)
    directives: list[dict[str, Any]] = field(default_factory=list)
    problems: list[dict[str, Any]] = field(default_factory=list)
    missing_assets: list[str] = field(default_factory=list)
    orphaned_overrides: list[dict[str, Any]] = field(default_factory=list)
    preserved_overrides: int = 0
    valid: bool = False
    generated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


@dataclass
class PreparedStory:
    story_id: str
    staging_dir: Path
    markdown_path: Path
    companion_path: Path
    companion: dict[str, Any]
    report: PreparationReport
    events: list[RawEvent]
    problems: list[Problem]

    @property
    def valid(self) -> bool:
        return not any(p.level == "error" for p in self.problems)


def staging_root(content_dir: Path) -> Path:
    return Path(content_dir) / STAGING_DIRNAME


def _speaker_overrides_from_corrections(corrections: dict[str, Any] | None, registry: SpeakerRegistry) -> dict[str, dict[str, Any]]:
    """Translate ``{"label": "speaker_id" | {...new speaker...}}`` into companion speaker overrides."""
    overrides: dict[str, dict[str, Any]] = {}
    for label, target in ((corrections or {}).get("speakers") or {}).items():
        if isinstance(target, str):
            speaker = registry.get(target) or registry.resolve(target)
            if speaker is None:
                continue
            entry = overrides.setdefault(speaker.id, {})
            aliases = list(entry.get("aliases") or speaker.aliases)
            if label not in aliases:
                aliases.append(label)
            entry["aliases"] = aliases
        elif isinstance(target, dict) and target.get("id"):
            entry = overrides.setdefault(str(target["id"]), {})
            entry.update({k: v for k, v in target.items() if k != "id"})
            aliases = list(entry.get("aliases") or [])
            if label not in aliases:
                aliases.append(label)
            entry["aliases"] = aliases
            entry.setdefault("name", label)
            entry.setdefault("role", "specialist")
    return overrides


def _rule_resolves(rule: dict[str, Any], events: list[RawEvent], registry: SpeakerRegistry) -> list[RawEvent]:
    match = dict(rule.get("match") or {})
    occurrence = match.pop("occurrence", None)
    candidates = [e for i, e in enumerate(events) if _event_matches(e, i, match, registry)]
    if occurrence is not None:
        return [candidates[occurrence - 1]] if isinstance(occurrence, int) and 0 < occurrence <= len(candidates) else []
    return candidates


def _normalise_rule_match(rule: dict[str, Any], event: RawEvent) -> dict[str, Any]:
    """Re-key a rule on the stable event id while remembering the original match."""
    new_rule = copy.deepcopy(rule)
    original = new_rule.get("match") or {}
    if "id" not in original and event.eid:
        new_rule["match"] = {"id": event.eid}
        new_rule["note"] = new_rule.get("note") or f"was: {json.dumps(original, ensure_ascii=False)}"
    return new_rule


def generate_companion(
    parsed_events: list[RawEvent],
    header: Any,
    registry: SpeakerRegistry,
    *,
    preset: str = "natural",
    custom_timing: dict[str, Any] | None = None,
    corrections: dict[str, Any] | None = None,
    existing: dict[str, Any] | None = None,
    report: PreparationReport | None = None,
) -> dict[str, Any]:
    corrections = corrections or {}
    existing = existing or {}
    story_defaults = {
        "title": header.subtitle or header.title,
        "subtitle": f"{header.title} · revision {header.revision}" if header.revision and header.subtitle else None,
        "description": header.description,
        "project": "Project Atlas",
        "revision": header.revision,
        "credits_limit": 8000,
        "deadline": "Friday 17:00",
        "acceptance_total": 6,
        "deliverables": _deliverables_from_events(parsed_events),
        "preset": preset,
    }
    story = {k: v for k, v in {**story_defaults, **(existing.get("story") or {}), **(corrections.get("story") or {})}.items() if v is not None}
    story["preset"] = corrections.get("preset") or preset

    sections: dict[str, dict[str, Any]] = {}
    for event in parsed_events:
        if event.kind == SECTION and event.title:
            stage = event.title.split(":", 1)[1].strip().title() if ":" in event.title else event.title.title()
            kind = event.extra.get("section_kind")
            spec: dict[str, Any] = {"stage": stage}
            if kind == "report":
                spec["kind"] = "report"
            sections[event.title] = spec
    for title, spec in (existing.get("sections") or {}).items():
        sections[title] = {**sections.get(title, {}), **(spec or {})}
    for title, spec in (corrections.get("sections") or {}).items():
        sections[title] = {**sections.get(title, {}), **(spec or {})}

    speakers = copy.deepcopy(existing.get("speakers") or {})
    for speaker_id, spec in _speaker_overrides_from_corrections(corrections, registry).items():
        speakers[speaker_id] = {**speakers.get(speaker_id, {}), **spec}

    timing_preset = story["preset"]
    timing = copy.deepcopy(PRESETS.get(timing_preset, {}))
    if timing_preset == "custom" or custom_timing:
        timing.update(custom_timing or existing.get("timing") or {})

    rules: list[dict[str, Any]] = []
    by_id = {e.eid: e for e in parsed_events if e.eid}

    # 1. Preserve existing rules whose anchors still resolve; report the rest.
    for rule in existing.get("events") or []:
        if not isinstance(rule, dict):
            continue
        resolved = _rule_resolves(rule, parsed_events, registry)
        if len(resolved) == 1:
            rules.append(_normalise_rule_match(rule, resolved[0]))
            if report is not None:
                report.preserved_overrides += 1
        elif report is not None:
            report.orphaned_overrides.append({"rule": rule, "reason": "no matching event" if not resolved else f"{len(resolved)} matching events"})

    # 2. Make directive proposals explicit so authors can edit them.
    existing_targets = {json.dumps(r.get("match"), sort_keys=True) for r in rules}
    for event in parsed_events:
        directive = event.extra.get("directive")
        if event.kind != ANNOTATION or not directive or not directive.get("applies_to"):
            continue
        target = by_id.get(directive["applies_to"])
        if target is None:
            continue
        key = json.dumps({"id": target.eid}, sort_keys=True)
        if key in existing_targets:
            continue
        if "compose" in directive:
            proposal = directive["compose"]
            rules.append({"match": {"id": target.eid}, "set": {"compose": {"steps": proposal["steps"], "confidence": proposal["confidence"], "source": "direction"}}, "note": f"from line {event.line}: {event.text[:80]}"})
        elif "think_s" in directive:
            set_spec: dict[str, Any] = {"narrative_think_s": directive["think_s"]}
            if directive.get("status"):
                set_spec["thinking_label"] = directive["status"]
            rules.append({"match": {"id": target.eid}, "set": set_spec, "note": f"from line {event.line}"})

    # 3. Per-event corrections from the review UI / CLI.
    for eid, change in (corrections.get("events") or {}).items():
        if eid not in by_id or not isinstance(change, dict):
            continue
        rule = next((r for r in rules if r.get("match") == {"id": eid} and "insert" not in r), None)
        if rule is None:
            rule = {"match": {"id": eid}}
            rules.append(rule)
        set_spec = rule.setdefault("set", {})
        for key in ("kind", "speaker", "target", "title", "compose", "think_ms", "hold_ms", "wait_ms", "type_ms", "presentation", "thinking_label", "tokens_per_sec", "first_token_ms", "git"):
            if key in change:
                set_spec[key] = change[key]
        if isinstance(change.get("state"), dict):
            rule["state"] = {**(rule.get("state") or {}), **change["state"]}
        rule["note"] = "manual correction"

    companion: dict[str, Any] = {"story": story, "sections": sections}
    if speakers:
        companion["speakers"] = speakers
    if timing:
        companion["timing"] = timing
    documents = existing.get("documents")
    if documents:
        companion["documents"] = documents
    companion["events"] = rules
    return companion


def _deliverables_from_events(events: list[RawEvent]) -> list[str]:
    for event in events:
        if "table" in event.flags:
            names = [m.group(1) for line in event.text.splitlines() if (m := _PERCENT_ROW_RE.match(line.strip()))]
            if names:
                return names
    return []


def build_report(story_id: str, source: Path, parsed: Any, events: list[RawEvent], registry: SpeakerRegistry, preset: str) -> PreparationReport:
    report = PreparationReport(story_id=story_id, source=source.name, title=parsed.header.title, revision=parsed.header.revision, preset=preset, generated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    counts: dict[str, int] = {}
    for event in events:
        counts[event.kind] = counts.get(event.kind, 0) + 1
    report.counts = counts
    report.sections = [{"title": e.title, "line": e.line, "kind": e.extra.get("section_kind"), "story_time": e.story_time.label if e.story_time else None} for e in events if e.kind == SECTION]
    for event in events:
        if event.kind in (MESSAGE, PLANNING_LOG) and event.speaker:
            speaker = registry.get(event.speaker)
            entry = report.speakers.setdefault(event.speaker, {"name": speaker.name if speaker else event.speaker, "role": speaker.role if speaker else None, "messages": 0, "labels": []})
            entry["messages"] += 1
            if event.label and event.label not in entry["labels"]:
                entry["labels"].append(event.label)
        if event.kind == NARRATION and event.label:
            report.unknown_speakers.append({"label": event.label, "line": event.line, "eid": event.eid, "text": event.text[:120]})
        if event.kind == ANNOTATION:
            report.directives.append({"line": event.line, "eid": event.eid, "text": event.text, **(event.extra.get("directive") or {})})
            compose = (event.extra.get("directive") or {}).get("compose")
            if compose and compose.get("confidence") != "high":
                report.uncertain.append({"line": event.line, "eid": event.eid, "kind": "compose", "confidence": compose.get("confidence"), "reason": "; ".join(compose.get("notes") or []) or "heuristic composition", "applies_to": event.extra["directive"].get("applies_to")})
        if event.kind == GIT_EVENT and not event.extra.get("payload", {}).get("ops"):
            report.uncertain.append({"line": event.line, "eid": event.eid, "kind": "git_event", "reason": "No structured git ops; the sidebar will only log the summary text. Add `set: {git: [...]}` to model branch changes."})
        if event.kind == VISUAL_CUE:
            report.uncertain.append({"line": event.line, "eid": event.eid, "kind": "visual_cue", "reason": "Contamination stage inferred from the cue text; override with `state: {contamination: N}` if needed.", "proposal": event.extra.get("payload", {}).get("stage")})
        if event.kind == TELEMETRY:
            parsed_fields = {k: v for k, v in event.extra.get("payload", {}).items() if k not in ("direction", "fields")}
            if "tokens_per_sec" not in parsed_fields and "first_token_s" not in parsed_fields:
                report.uncertain.append({"line": event.line, "eid": event.eid, "kind": "telemetry", "reason": "No tokens/sec or first-token figure recognised in this telemetry line."})
        if event.kind == MODEL_CARD:
            fields = event.extra.get("payload", {}).get("fields", [])
            if not any(f.get("struck") for f in fields):
                report.uncertain.append({"line": event.line, "eid": event.eid, "kind": "model_card", "reason": "Model card has no struck-through field; the incomplete-repurposing punchline will not render."})
    report.problems = [p.to_dict() for p in parsed.problems]
    return report


def prepare_story(
    markdown_path: Path,
    content_dir: Path,
    *,
    story_id: str | None = None,
    preset: str | None = None,
    custom_timing: dict[str, Any] | None = None,
    corrections: dict[str, Any] | None = None,
    existing_companion: Path | None = None,
    documents: list[Path] | None = None,
) -> PreparedStory:
    """Read a Markdown dialogue (never modifying it) and write a staged package.

    ``preset`` defaults to the preset of an existing companion (staged or
    published), falling back to ``natural``.
    """
    markdown_path = Path(markdown_path)
    story_id = story_id or markdown_path.stem
    if not STORY_ID_RE.match(story_id):
        raise ValueError(f"Story id '{story_id}' must match {STORY_ID_RE.pattern}")
    if preset is not None and preset not in PRESETS and preset != "custom":
        raise ValueError(f"Unknown preset '{preset}'. Choose from {sorted(PRESETS)} or 'custom'.")
    text = markdown_path.read_text(encoding="utf-8")

    stage_dir = staging_root(content_dir) / story_id
    existing: dict[str, Any] = {}
    existing_path = existing_companion
    if existing_path is None:
        for candidate in [stage_dir / f"{story_id}{suffix}" for suffix in COMPANION_SUFFIXES] + [Path(content_dir) / f"{story_id}{suffix}" for suffix in COMPANION_SUFFIXES]:
            if candidate.is_file():
                existing_path = candidate
                break
    if existing_path is not None and existing_path.is_file():
        loaded = load_companion(existing_path)
        existing = {"story": loaded.story, "speakers": loaded.speakers, "sections": loaded.sections, "timing": loaded.timing, "documents": loaded.documents, "events": loaded.events}
        if preset is None:
            candidate_preset = str((loaded.story or {}).get("preset") or "natural")
            preset = candidate_preset if candidate_preset in PRESETS or candidate_preset == "custom" else "natural"
    preset = preset or "natural"

    base_registry = SpeakerRegistry(DEFAULT_SPEAKERS).with_overrides(existing.get("speakers"))
    registry = base_registry.with_overrides(_speaker_overrides_from_corrections(corrections, base_registry))
    section_kinds = {name: (spec or {}).get("kind") for name, spec in {**(existing.get("sections") or {}), **((corrections or {}).get("sections") or {})}.items() if (spec or {}).get("kind")}
    parsed = parse_story(text, registry, section_kinds)

    # Resolve directives once so the report and the generated rules agree.
    from .timeline import _attach_directives, merge_timing  # local import avoids a cycle at module load

    directive_problems: list[Problem] = []
    _attach_directives(parsed.events, registry, merge_timing(None), directive_problems)

    report = build_report(story_id, markdown_path, parsed, parsed.events, registry, preset)
    companion = generate_companion(parsed.events, parsed.header, registry, preset=preset, custom_timing=custom_timing, corrections=corrections, existing=existing, report=report)

    stage_dir.mkdir(parents=True, exist_ok=True)
    staged_markdown = stage_dir / f"{story_id}.md"
    if staged_markdown.resolve() != markdown_path.resolve():
        shutil.copyfile(markdown_path, staged_markdown)
    companion_path = stage_dir / f"{story_id}.playback.yaml"
    for suffix in COMPANION_SUFFIXES:
        stale = stage_dir / f"{story_id}{suffix}"
        if stale != companion_path and stale.exists():
            stale.unlink()
    (stage_dir / "documents").mkdir(exist_ok=True)
    for document in documents or []:
        shutil.copyfile(document, stage_dir / "documents" / Path(document).name)
    companion_path.write_text(yaml.safe_dump(companion, sort_keys=False, allow_unicode=True, width=120), encoding="utf-8")

    package = load_story_package(staged_markdown, stage_dir, stage_dir / "documents")
    problems = list(package.problems) + directive_problems
    for spec in companion.get("documents") or []:
        filename = str(spec.get("filename"))
        if not (stage_dir / str(spec.get("path") or f"documents/{filename}")).is_file():
            report.missing_assets.append(filename)
    report.problems = [p.to_dict() for p in problems]
    report.valid = not any(p.level == "error" for p in problems)
    (stage_dir / "preparation-report.json").write_text(json.dumps(report.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
    return PreparedStory(story_id, stage_dir, staged_markdown, companion_path, companion, report, package.events, problems)


def diff_companions(existing: dict[str, Any], regenerated: dict[str, Any]) -> dict[str, Any]:
    """Dry-run comparison of two companions, keyed by rule match."""

    def key(rule: dict[str, Any]) -> str:
        return json.dumps({"match": rule.get("match"), "insert": rule.get("insert")}, sort_keys=True, ensure_ascii=False)

    old_rules = {key(r): r for r in existing.get("events") or [] if isinstance(r, dict)}
    new_rules = {key(r): r for r in regenerated.get("events") or [] if isinstance(r, dict)}
    added = [new_rules[k] for k in new_rules if k not in old_rules]
    removed = [old_rules[k] for k in old_rules if k not in new_rules]
    changed = [{"match": new_rules[k].get("match"), "before": old_rules[k], "after": new_rules[k]} for k in new_rules if k in old_rules and _strip_note(old_rules[k]) != _strip_note(new_rules[k])]
    top_level = {}
    for section in ("story", "sections", "speakers", "timing", "documents"):
        if (existing.get(section) or {}) != (regenerated.get(section) or {}):
            top_level[section] = {"before": existing.get(section), "after": regenerated.get(section)}
    return {"added": added, "removed": removed, "changed": changed, "top_level": top_level, "unchanged": len([k for k in new_rules if k in old_rules]) - len(changed)}


def _strip_note(rule: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in rule.items() if k != "note"}


def list_staged(content_dir: Path) -> list[dict[str, Any]]:
    root = staging_root(content_dir)
    items: list[dict[str, Any]] = []
    if not root.is_dir():
        return items
    for directory in sorted(p for p in root.iterdir() if p.is_dir()):
        report_path = directory / "preparation-report.json"
        report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.is_file() else {}
        items.append({"id": directory.name, "title": report.get("title"), "revision": report.get("revision"), "valid": report.get("valid", False), "preset": report.get("preset"), "generated_at": report.get("generated_at"), "uncertain": len(report.get("uncertain", [])), "errors": len([p for p in report.get("problems", []) if p.get("level") == "error"])})
    return items


def load_staged(content_dir: Path, story_id: str):
    if not STORY_ID_RE.match(story_id or ""):
        return None
    stage_dir = staging_root(content_dir) / story_id
    markdown = stage_dir / f"{story_id}.md"
    if not markdown.is_file():
        return None
    return load_story_package(markdown, stage_dir, stage_dir / "documents")


def find_duplicate(content_dir: Path, document: str | None, revision: str | None, story_id: str) -> list[str]:
    """Return ids of published stories carrying the same document id and revision."""
    duplicates: list[str] = []
    for path in discover_story_files(Path(content_dir)):
        if path.stem == story_id:
            duplicates.append(path.stem)
            continue
        if not document:
            continue
        package = load_story_package(path, Path(content_dir), Path(content_dir) / "documents")
        if (package.header.document or "") == document and str(package.header.revision or "") == str(revision or ""):
            duplicates.append(package.story_id)
    return duplicates


def publish_story(content_dir: Path, story_id: str, *, replace: bool = False, keep_staging: bool = True) -> dict[str, Any]:
    """Copy a valid staged package into the content directory."""
    content_dir = Path(content_dir)
    package = load_staged(content_dir, story_id)
    if package is None:
        raise FileNotFoundError(f"No staged story '{story_id}'. Run prepare first.")
    if not package.valid:
        raise ValueError("Staged story has validation errors: " + "; ".join(str(p) for p in package.errors))
    duplicates = find_duplicate(content_dir, package.header.document, package.header.revision, story_id)
    if duplicates and not replace:
        raise FileExistsError(f"Already published as {', '.join(duplicates)} (document {package.header.document} revision {package.header.revision}). Bump the revision or publish with replace=True.")
    stage_dir = staging_root(content_dir) / story_id
    copied: list[str] = []
    for suffix in COMPANION_SUFFIXES:
        stale = content_dir / f"{story_id}{suffix}"
        if stale.exists():
            stale.unlink()
    for name in (f"{story_id}.md", f"{story_id}.playback.yaml"):
        source = stage_dir / name
        if source.is_file():
            shutil.copyfile(source, content_dir / name)
            copied.append(name)
    documents_dir = stage_dir / "documents"
    if documents_dir.is_dir():
        (content_dir / "documents").mkdir(exist_ok=True)
        for document in documents_dir.iterdir():
            if document.is_file():
                shutil.copyfile(document, content_dir / "documents" / document.name)
                copied.append(f"documents/{document.name}")
    report_path = stage_dir / "preparation-report.json"
    if report_path.is_file():
        shutil.copyfile(report_path, content_dir / f"{story_id}.preparation-report.json")
    if not keep_staging:
        shutil.rmtree(stage_dir, ignore_errors=True)
    library = StoryLibrary(content_dir)
    library.refresh(force=True)
    published = library.get(story_id)
    return {"id": story_id, "copied": copied, "replaced": bool(duplicates), "valid": bool(published and published.valid)}


def discard_staged(content_dir: Path, story_id: str) -> bool:
    if not STORY_ID_RE.match(story_id or ""):
        return False
    stage_dir = staging_root(content_dir) / story_id
    if not stage_dir.is_dir():
        return False
    shutil.rmtree(stage_dir)
    return True

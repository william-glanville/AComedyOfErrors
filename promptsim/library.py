"""Story discovery, loading, packaging and validation.

A *story package* is a Markdown file in the content directory plus an optional
companion playback file and optional supporting documents. Stories are
discovered by scanning the top level of the content directory; one invalid
story never prevents the others from loading.

Story ids are derived from filenames and validated against a strict pattern.
Lookups only ever go through the discovered map, so a request can never be
turned into an arbitrary filesystem path.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .metadata import CompanionData, apply_companion, find_companion, load_companion
from .models import DOCUMENT, Problem, RawEvent, StoryHeader
from .parser import parse_story
from .speakers import SpeakerRegistry
from .timeline import Timeline, compile_timeline

STORY_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
DOCUMENT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,199}$")


@dataclass
class SupportingDocument:
    filename: str
    path: Path
    doc_type: str | None = None
    revision: str | None = None
    status: str | None = None

    def to_dict(self, story_id: str) -> dict[str, Any]:
        return {
            "filename": self.filename,
            "type": self.doc_type,
            "revision": self.revision,
            "status": self.status,
            "url": f"/api/stories/{story_id}/documents/{self.filename}",
            "exists": self.path.is_file(),
        }


@dataclass
class StoryPackage:
    story_id: str
    path: Path
    header: StoryHeader
    companion: CompanionData
    registry: SpeakerRegistry
    events: list[RawEvent]
    documents: dict[str, SupportingDocument]
    problems: list[Problem]
    timeline: Timeline | None = None

    @property
    def errors(self) -> list[Problem]:
        return [p for p in self.problems if p.level == "error"]

    @property
    def valid(self) -> bool:
        return not self.errors

    @property
    def meta(self) -> dict[str, Any]:
        story = self.companion.story
        title = story.get("title") or self.header.title or self.path.stem
        subtitle = story.get("subtitle") or self.header.subtitle
        return {
            "id": self.story_id,
            "title": title,
            "subtitle": subtitle,
            "description": story.get("description") or self.header.description,
            "project": story.get("project") or "Project Atlas",
            "revision": str(story.get("revision") or self.header.revision or ""),
            "document": self.header.document,
            "status": self.header.status,
            "order": story.get("order"),
            "hidden": bool(story.get("hidden", False)),
            "deadline": story.get("deadline"),
            "credits_limit": story.get("credits_limit", 8000),
            "acceptance_total": story.get("acceptance_total", 6),
            "deliverables": list(story.get("deliverables", [])),
            "source": self.path.name,
            "companion": self.companion.path.name if self.companion.path else None,
            "documents": [d.to_dict(self.story_id) for d in self.documents.values()],
        }

    def summary(self) -> dict[str, Any]:
        meta = self.meta
        return {
            **{k: meta[k] for k in ("id", "title", "subtitle", "description", "project", "revision", "order", "hidden", "source", "companion")},
            "valid": self.valid,
            "duration_ms": self.timeline.duration_ms if self.timeline else 0,
            "event_count": len(self.timeline.events) if self.timeline else 0,
            "problems": [p.to_dict() for p in self.problems],
        }


def discover_story_files(content_dir: Path) -> list[Path]:
    if not content_dir.is_dir():
        return []
    return sorted(p for p in content_dir.iterdir() if p.is_file() and p.suffix.lower() == ".md")


def story_id_for(path: Path) -> str | None:
    stem = path.stem
    return stem if STORY_ID_RE.match(stem) else None


def load_story_package(path: Path, content_dir: Path, documents_dir: Path) -> StoryPackage:
    story_id = story_id_for(path) or path.stem
    problems: list[Problem] = []
    if story_id_for(path) is None:
        problems.append(Problem("error", f"Story filename '{path.name}' contains unsupported characters.", source=path.name))

    companion = load_companion(find_companion(path))
    problems.extend(companion.problems)

    registry = SpeakerRegistry().with_overrides(companion.speakers) if not companion.errors else SpeakerRegistry()

    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        problems.append(Problem("error", f"Story file could not be read: {exc}", source=path.name))
        return StoryPackage(story_id, path, StoryHeader(), companion, registry, [], {}, problems)

    section_kinds = {name: (spec or {}).get("kind") for name, spec in companion.sections.items() if (spec or {}).get("kind")}
    parsed = parse_story(text, registry, section_kinds)
    for problem in parsed.problems:
        problem.source = problem.source or path.name
    problems.extend(parsed.problems)

    documents = _resolve_documents(companion, content_dir, documents_dir, problems)

    events, companion_problems = apply_companion(parsed.events, companion, registry)
    problems.extend(companion_problems)

    package = StoryPackage(story_id, path, parsed.header, companion, registry, events, documents, problems)
    if not package.errors:
        document_specs = {name: doc.to_dict(story_id) for name, doc in documents.items() if doc.path.is_file()}
        package.timeline = compile_timeline(
            story_id,
            events,
            registry,
            package.meta,
            companion.sections,
            companion.timing,
            document_specs,
        )
        problems.extend(package.timeline.problems)
        problems.extend(_validate_timeline(package))
    return package


def _resolve_documents(companion: CompanionData, content_dir: Path, documents_dir: Path, problems: list[Problem]) -> dict[str, SupportingDocument]:
    documents: dict[str, SupportingDocument] = {}
    source = companion.path.name if companion.path else None
    for spec in companion.documents:
        if not isinstance(spec, dict) or "filename" not in spec:
            continue
        filename = str(spec["filename"])
        if not DOCUMENT_NAME_RE.match(filename):
            problems.append(Problem("error", f"Document filename '{filename}' contains unsupported characters.", source=source))
            continue
        relative = Path(str(spec.get("path") or f"{documents_dir.name}/{filename}"))
        resolved = (content_dir / relative).resolve()
        if not _is_within(resolved, content_dir.resolve()):
            problems.append(Problem("error", f"Document path '{relative}' escapes the content directory.", source=source))
            continue
        if not resolved.is_file():
            problems.append(Problem("error", f"Referenced document '{filename}' does not exist at {relative}.", source=source))
        documents[filename] = SupportingDocument(filename, resolved, spec.get("type"), str(spec["revision"]) if spec.get("revision") is not None else None, spec.get("status"))
    return documents


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _validate_timeline(package: StoryPackage) -> list[Problem]:
    problems: list[Problem] = []
    timeline = package.timeline
    if timeline is None:
        return problems
    previous_end = 0
    previous_minutes = -1
    for event in timeline.events:
        if event.start != previous_end:
            problems.append(Problem("error", f"Event {event.index} starts at {event.start}ms but the previous event ended at {previous_end}ms.", event.line))
        previous_end = event.end
        if event.duration < 0 or event.duration > 180_000:
            problems.append(Problem("error", f"Event {event.index} has an implausible duration of {event.duration}ms.", event.line))
        minutes = event.state.story_minutes if event.state else 0
        if minutes < previous_minutes:
            problems.append(Problem("error", f"Story clock moves backwards at event {event.index}.", event.line))
        previous_minutes = minutes
        if event.kind == DOCUMENT and event.payload.get("available") and not event.payload.get("url"):
            problems.append(Problem("error", f"Document event {event.index} is marked available without a URL.", event.line))
        if event.speaker and event.speaker not in package.registry:
            problems.append(Problem("error", f"Event {event.index} references unknown speaker '{event.speaker}'.", event.line))
    if timeline.events and timeline.events[-1].state and timeline.events[-1].state.credits_used > timeline.events[-1].state.credits_limit:
        problems.append(Problem("warning", "Credits used exceed the credit limit at the end of the story."))
    return problems


class StoryLibrary:
    """Discovers and caches story packages from a content directory."""

    def __init__(self, content_dir: Path, documents_subdir: str = "documents"):
        self.content_dir = Path(content_dir)
        self.documents_dir = self.content_dir / documents_subdir
        self._packages: dict[str, StoryPackage] = {}
        self._signature: tuple | None = None

    def _current_signature(self) -> tuple:
        if not self.content_dir.is_dir():
            return ()
        entries = []
        for p in sorted(self.content_dir.iterdir()):
            if p.is_file():
                stat = p.stat()
                entries.append((p.name, stat.st_mtime_ns, stat.st_size))
        return tuple(entries)

    def refresh(self, force: bool = False) -> None:
        signature = self._current_signature()
        if not force and signature == self._signature:
            return
        packages: dict[str, StoryPackage] = {}
        for path in discover_story_files(self.content_dir):
            package = load_story_package(path, self.content_dir, self.documents_dir)
            packages[package.story_id] = package
        self._packages = packages
        self._signature = signature

    def list(self, include_hidden: bool = False) -> list[StoryPackage]:
        self.refresh()
        packages = [p for p in self._packages.values() if include_hidden or not p.meta["hidden"]]

        def sort_key(p: StoryPackage) -> tuple:
            order = p.meta.get("order")
            return (0 if order is not None else 1, order if order is not None else 0, p.story_id.lower())

        return sorted(packages, key=sort_key)

    def get(self, story_id: str) -> StoryPackage | None:
        if not STORY_ID_RE.match(story_id or ""):
            return None
        self.refresh()
        return self._packages.get(story_id)

    def document_path(self, story_id: str, filename: str) -> Path | None:
        """Return the on-disk path for a declared supporting document, or None."""
        package = self.get(story_id)
        if package is None or not DOCUMENT_NAME_RE.match(filename or ""):
            return None
        document = package.documents.get(filename)
        if document is None or not document.path.is_file():
            return None
        if not _is_within(document.path.resolve(), self.content_dir.resolve()):
            return None
        return document.path

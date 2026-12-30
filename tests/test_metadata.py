from __future__ import annotations

import json
from pathlib import Path

import yaml

from promptsim.metadata import apply_companion, find_companion, load_companion
from promptsim.parser import parse_story
from promptsim.speakers import SpeakerRegistry


def write_companion(directory: Path, name: str, data: dict, fmt: str = "yaml") -> Path:
    if fmt == "json":
        path = directory / f"{name}.playback.json"
        path.write_text(json.dumps(data), encoding="utf-8")
    else:
        path = directory / f"{name}.playback.yaml"
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def test_find_companion_prefers_yaml_then_json(content_dir):
    story = content_dir / "sample.md"
    assert find_companion(story) is None
    json_path = write_companion(content_dir, "sample", {"story": {"title": "J"}}, "json")
    assert find_companion(story) == json_path
    yaml_path = write_companion(content_dir, "sample", {"story": {"title": "Y"}}, "yaml")
    assert find_companion(story) == yaml_path


def test_structural_validation_reports_clear_errors(content_dir):
    bad = {
        "story": {"deadline": "Blursday 25:99", "credits_limit": "lots"},
        "speakers": {"primary": {"nonsense": 1}},
        "documents": [{"path": "x.md"}, {"filename": "a.md", "path": "../escape.md"}],
        "events": [
            {"match": {}},
            {"match": {"speaker": "Me"}, "set": {"think_ms": -5, "complexity": "wild"}, "state": {"tokens_premium": -1, "unknown": 2}},
            {"insert": "sideways", "match": {"speaker": "Me"}, "event": {"kind": "document"}},
            {"insert": "after", "match": {"speaker": "Me"}, "event": {"kind": "mystery"}},
        ],
    }
    companion = load_companion(write_companion(content_dir, "sample", bad))
    messages = "\n".join(p.message for p in companion.errors)
    for fragment in (
        "story.deadline",
        "story.credits_limit",
        "speakers.primary has unknown fields",
        "documents[0]",
        "documents[1].path",
        "events[0].match is required",
        "events[1].set.think_ms",
        "events[1].set.complexity",
        "events[1].state.tokens_premium",
        "events[1].state has unknown keys",
        "events[2].insert must be",
        "events[2].event of kind 'document' requires 'filename'",
        "events[3].event.kind 'mystery'",
    ):
        assert fragment in messages, fragment


def test_unparseable_companion_is_an_error(content_dir):
    path = content_dir / "sample.playback.yaml"
    path.write_text("story: [unclosed", encoding="utf-8")
    companion = load_companion(path)
    assert companion.errors and "could not be parsed" in companion.errors[0].message


def test_matching_ambiguity_and_misses_are_reported(sample_text, content_dir):
    registry = SpeakerRegistry()
    parsed = parse_story(sample_text, registry)
    companion = load_companion(
        write_companion(
            content_dir,
            "sample",
            {
                "events": [
                    {"match": {"speaker": "Primary Agent"}, "set": {"think_ms": 10}},
                    {"match": {"speaker": "Architecture Agent"}, "set": {"think_ms": 10}},
                    {"match": {"speaker": "Primary Agent", "occurrence": 9}, "set": {"think_ms": 10}},
                    {"match": {"speaker": "Primary Agent", "occurrence": 2}, "set": {"think_ms": 1234}},
                ]
            },
        )
    )
    assert not companion.errors
    events, problems = apply_companion(parsed.events, companion, registry)
    messages = [p.message for p in problems]
    assert any("ambiguous" in m and "events[0]" in m for m in messages)
    assert any("matched no event" in m and "events[1]" in m for m in messages)
    assert any("out of range" in m and "events[2]" in m for m in messages)
    primary_messages = [e for e in events if e.speaker == "primary" and e.kind == "message"]
    assert primary_messages[1].extra["overrides"]["think_ms"] == 1234
    assert "overrides" not in primary_messages[0].extra or "think_ms" not in primary_messages[0].extra.get("overrides", {})


def test_inserts_preserve_authoring_order_and_do_not_mutate_source(sample_text, content_dir):
    registry = SpeakerRegistry()
    parsed = parse_story(sample_text, registry)
    original_count = len(parsed.events)
    companion = load_companion(
        write_companion(
            content_dir,
            "sample",
            {
                "events": [
                    {"insert": "after", "match": {"speaker": "EconomyCoder", "starts_with": "Certainly"}, "event": {"kind": "document", "filename": "A.md"}},
                    {"insert": "after", "match": {"speaker": "EconomyCoder", "starts_with": "Certainly"}, "event": {"kind": "document", "filename": "B.md"}},
                    {"insert": "before", "match": {"speaker": "EconomyCoder", "starts_with": "Certainly"}, "event": {"kind": "activity", "label": "Thinking", "duration_ms": 1500, "activity_kind": "analysis"}},
                    {"insert": "before", "match": {"speaker": "EconomyCoder", "starts_with": "Certainly"}, "event": {"kind": "model_change", "model": "X"}},
                    {"match": {"speaker": "Me", "starts_with": "Goodbye"}, "set": {"story_time": "Friday 17:01", "flags": ["farewell"], "speaker": "Primary Agent"}, "state": {"session_status": "terminated"}},
                ]
            },
        )
    )
    events, problems = apply_companion(parsed.events, companion, registry)
    assert not problems
    assert len(parsed.events) == original_count  # source events untouched
    anchor = next(i for i, e in enumerate(events) if e.kind == "message" and e.text.startswith("Certainly"))
    assert [events[anchor - 2].kind, events[anchor - 1].kind] == ["activity", "model_change"]
    assert [events[anchor + 1].extra["payload"]["filename"], events[anchor + 2].extra["payload"]["filename"]] == ["A.md", "B.md"]
    assert events[anchor - 2].extra["overrides"]["think_ms"] == 1500
    goodbye = next(e for e in events if e.text == "Goodbye.")
    assert goodbye.story_time.label == "Friday 17:01"
    assert "farewell" in goodbye.flags
    assert goodbye.speaker == "primary"
    assert goodbye.extra["state"] == {"session_status": "terminated"}
    assert next(e for e in parsed.events if e.text == "Goodbye.").speaker == "developer"


def test_inserted_system_events_default_to_platform_speaker(sample_text, content_dir):
    registry = SpeakerRegistry()
    parsed = parse_story(sample_text, registry)
    companion = load_companion(write_companion(content_dir, "sample", {"events": [{"insert": "after", "match": {"speaker": "Me", "starts_with": "Goodbye"}, "event": {"kind": "system", "text": "Bye."}}]}))
    events, problems = apply_companion(parsed.events, companion, registry)
    assert not problems
    inserted = next(e for e in events if e.text == "Bye.")
    assert inserted.speaker == "platform"

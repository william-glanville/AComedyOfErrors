from __future__ import annotations

from pathlib import Path

import yaml

from promptsim.gitsim import GitState, apply_ops, validate_ops
from promptsim.library import load_story_package
from promptsim.metadata import apply_companion, load_companion
from promptsim.parser import parse_story
from promptsim.playback import DEFAULT_DIRECTOR, PlaybackSession, scale_events
from promptsim.speakers import SpeakerRegistry
from promptsim.timeline import DEFAULT_TIMING, compile_timeline


def compile_text(text, tmp_path: Path | None = None, companion_data=None, story_meta=None):
    registry = SpeakerRegistry()
    parsed = parse_story(text, registry)
    events = parsed.events
    if companion_data is not None:
        path = tmp_path / "c.playback.yaml"
        path.write_text(yaml.safe_dump(companion_data), encoding="utf-8")
        companion = load_companion(path)
        assert not companion.errors, [str(p) for p in companion.errors]
        events, problems = apply_companion(parsed.events, companion, registry)
        assert not problems, [str(p) for p in problems]
    meta = {"deadline": "Friday 17:00", "credits_limit": 8000, **(story_meta or {})}
    return compile_timeline("t", events, registry, meta)


# ---------------------------------------------------------------------------
# CAD-01/02/03/09/10: cadence telemetry, first-token latency, compression
# ---------------------------------------------------------------------------


def test_cpu_telemetry_drives_delegate_cadence_and_is_compressed(directive_text):
    timeline = compile_text(directive_text)
    slow = next(e for e in timeline.events if e.kind == "message" and e.text.startswith("Before implementing it"))
    assert slow.narrative["tokens_per_sec"] == 1.8
    assert slow.narrative["first_token_s"] == 14.2
    assert slow.narrative["cpu_only"] is True
    assert slow.prepare == DEFAULT_TIMING["first_token_cap_ms"]  # 14.2 s shown, 4 s presented
    assert slow.type_ms <= DEFAULT_TIMING["slow_type_cap_ms"]
    assert slow.narrative["compressed"] is True
    assert slow.state.cadence["delegate"] == {"tokens_per_sec": 1.8, "first_token_s": 14.2, "cpu_only": True}
    fast = next(e for e in timeline.events if e.kind == "message" and e.speaker == "primary")
    assert fast.narrative["tokens_per_sec"] > 10 * slow.narrative["tokens_per_sec"]  # visible contrast
    assert fast.prepare < 1000


def test_telemetry_resets_at_the_next_section(directive_text):
    timeline = compile_text(directive_text)
    later = next(e for e in timeline.events if e.kind == "message" and e.text.startswith("Hail, Steward!"))
    assert later.narrative["tokens_per_sec"] == 11.0  # profile default again
    assert later.narrative["cpu_only"] is False


def test_thinking_direction_attaches_to_named_speaker(directive_text):
    timeline = compile_text(directive_text)
    target = next(e for e in timeline.events if e.kind == "message" and e.text == "There is.")
    assert target.narrative["think_s"] == 6.0 and target.think == 6000
    assert target.activity["label"] == "Retrieving model provenance..."
    developer = next(e for e in timeline.events if e.kind == "message" and e.text.startswith("Please tell me"))
    assert developer.think == 0  # the direction skipped the developer line


def test_developer_compose_defines_typing_time(directive_text):
    timeline = compile_text(directive_text)
    message = next(e for e in timeline.events if e.kind == "message" and e.text == "What is the blocker?")
    compose = message.payload["compose"]
    assert compose["source"] == "direction" and compose["confidence"] == "high"
    assert sum(s["ms"] for s in compose["steps"]) == message.type_ms
    assert [s["op"] for s in compose["steps"]][:3] == ["type", "pause", "backspace"]
    plain = next(e for e in timeline.events if e.kind == "message" and e.text == "Begin the work.")
    assert plain.payload["compose"]["source"] == "plain" and plain.payload["compose"]["steps"][0]["ms"] == plain.type_ms


def test_explicit_cadence_overrides_in_companion(sample_text, tmp_path):
    timeline = compile_text(sample_text, tmp_path, {"events": [{"match": {"speaker": "EconomyCoder", "starts_with": "Certainly"}, "set": {"tokens_per_sec": 1.6, "first_token_ms": 9000}}]})
    message = next(e for e in timeline.events if e.text.startswith("Certainly"))
    assert message.narrative["tokens_per_sec"] == 1.6 and message.narrative["first_token_s"] == 9.0
    assert message.prepare == DEFAULT_TIMING["first_token_cap_ms"]
    assert message.narrative["generation_s"] == round(message.narrative["output_tokens"] / 1.6, 1)


# ---------------------------------------------------------------------------
# CAD-12 Director's Mode and speed: presentation scales, telemetry does not
# ---------------------------------------------------------------------------


def test_director_scales_presentation_but_not_telemetry(rev20_timeline_dict):
    speakers = {s["id"]: s for s in rev20_timeline_dict["speakers"]}
    scaled = scale_events(rev20_timeline_dict["events"], speakers, {**DEFAULT_DIRECTOR, "ai": 0.5, "thinking": 0.5})
    original = rev20_timeline_dict["events"]
    assert scaled[-1]["timing"]["end"] < original[-1]["timing"]["end"]
    agent = next(i for i, e in enumerate(original) if e["kind"] == "message" and e["speaker"] == "delegate" and e["narrative"].get("tokens_per_sec"))
    assert scaled[agent]["timing"]["type"] == original[agent]["timing"]["type"] * 0.5
    assert scaled[agent]["narrative"] == original[agent]["narrative"]
    developer = next(i for i, e in enumerate(original) if e["kind"] == "message" and e["speaker"] == "developer")
    assert scaled[developer]["timing"]["type"] == original[developer]["timing"]["type"]  # human clock untouched
    cursor = 0
    for event in scaled:
        assert event["timing"]["start"] == cursor
        cursor = event["timing"]["end"]


def test_set_director_keeps_event_and_phase(rev20_timeline_dict):
    session = PlaybackSession(rev20_timeline_dict)
    session.play()
    slow = next(e for e in session.events if e["kind"] == "message" and e["narrative"].get("cpu_only"))
    session.seek_ms(slow["timing"]["type_start"] + slow["timing"]["type"] * 0.5)
    before = session.project()
    session.set_director(ai=0.25, human=2.0)
    after = session.project()
    assert after.event_index == before.event_index and after.phase == before.phase
    assert abs(after.type_progress - before.type_progress) < 1e-6
    assert session.events[slow["index"]]["narrative"]["tokens_per_sec"] == slow["narrative"]["tokens_per_sec"]
    assert session.duration < PlaybackSession(rev20_timeline_dict).duration


def test_speed_change_preserves_fictional_values(rev20_timeline_dict):
    session = PlaybackSession(rev20_timeline_dict, speed=4)
    session.play()
    session.advance(1000)
    assert session.position == 4000
    telemetry = next(e for e in session.events if e["kind"] == "telemetry")
    assert telemetry["payload"]["tokens_per_sec"] == 2.1  # authored value is untouched by speed


def test_seek_mid_draft_and_mid_stream(rev20_timeline_dict):
    session = PlaybackSession(rev20_timeline_dict)
    session.play()
    message = next(e for e in session.events if e["kind"] == "message" and e["text"] == "What is the blocker?")
    t = message["timing"]
    session.seek_ms(t["type_start"] + 1)
    assert session.project().phase == "typing"
    session.pause()
    session.advance(10_000)
    assert session.position == t["type_start"] + 1  # frozen mid-draft
    session.resume()
    session.seek_ms(t["complete_at"])
    assert session.project().completed_count == message["index"] + 1
    stream = next(e for e in session.events if e["kind"] == "message" and e["narrative"].get("cpu_only"))
    session.seek_ms(stream["timing"]["type_start"] + stream["timing"]["type"] / 2)
    projection = session.project()
    assert projection.phase == "typing" and 0.45 < projection.type_progress < 0.55
    assert projection.state["cadence"]["delegate"]["cpu_only"] is True


# ---------------------------------------------------------------------------
# Git simulation
# ---------------------------------------------------------------------------


def test_git_ops_model_and_dependency_validation():
    state = GitState()
    problems = apply_ops(state, [
        {"op": "init", "default_branch": "main", "branches": {"main": {"protected": True}}, "tags": {"v1": {"target": "abc"}}},
        {"op": "branch", "name": "feature/x", "from": "main", "ahead": 3},
        {"op": "rename_branch", "from": "main", "to": "main-old"},
        {"op": "branch", "name": "master", "from": "main-old"},
        {"op": "rename_tag", "from": "v1", "to": "v1-ROYAL"},
        {"op": "merge", "into": "master", "from": ["feature/x"], "files_changed": 17, "verified": False},
        {"op": "set", "badge": "MERGE COMPLETE", "badge_level": "ok", "release_status": "BLOCKED"},
    ])
    assert problems == []
    assert set(state.branches) == {"main-old", "feature/x", "master"}
    assert state.branches["main-old"]["protected"] is True and state.branches["main-old"]["renamed_from"] == "main"
    assert state.tags == {"v1-ROYAL": {"target": "abc", "status": "moved", "renamed_from": "v1"}}
    assert state.branches["master"]["merged"] == ["feature/x"] and state.branches["master"]["verified"] is False
    assert state.branches["feature/x"]["status"] == "merged"
    assert state.refs_changed == 2 and state.badge == "MERGE COMPLETE" and state.release_status == "BLOCKED"
    broken = apply_ops(GitState(), [{"op": "rename_branch", "from": "ghost", "to": "x"}, {"op": "merge", "into": "y", "from": "nope"}])
    assert len(broken) == 3
    assert validate_ops([{"op": "merge", "into": "a"}, {"op": "dance"}]) == ["ops[0] 'merge' requires 'from'", "ops[1] must be a mapping with a known 'op' (" + str(sorted(__import__("promptsim.gitsim", fromlist=["OPS"]).OPS)) + ")"]


def test_git_event_dependency_problems_invalidate_the_story(directive_text, tmp_path):
    (tmp_path / "s.md").write_text(directive_text, encoding="utf-8")
    (tmp_path / "s.playback.yaml").write_text(yaml.safe_dump({"events": [{"match": {"kind": "git_event", "starts_with": "`master` created"}, "set": {"git": [{"op": "rename_branch", "from": "main", "to": "main-old"}]}}]}), encoding="utf-8")
    package = load_story_package(tmp_path / "s.md", tmp_path, tmp_path / "documents")
    assert not package.valid
    assert any("git_event dependency problem: rename of unknown branch 'main'" in p.message for p in package.errors)


def test_git_state_snapshots_follow_companion_ops(directive_text, tmp_path):
    timeline = compile_text(directive_text, tmp_path, {"events": [
        {"match": {"kind": "git_event", "starts_with": "`main` protected"}, "set": {"git": [{"op": "init", "default_branch": "main", "branches": {"main": {"protected": True}}}, {"op": "branch", "name": "feature/x", "from": "main", "ahead": 2}]}},
        {"match": {"kind": "git_event", "starts_with": "`master` created"}, "set": {"git": [{"op": "rename_branch", "from": "main", "to": "main-old"}, {"op": "branch", "name": "master", "from": "main-old"}]}},
    ]})
    first, second = [e for e in timeline.events if e.kind == "git_event"]
    assert first.state.git.initialised and set(first.state.git.branches) == {"main", "feature/x"}
    assert set(second.state.git.branches) == {"main-old", "feature/x", "master"} and second.state.git.head == "master"
    before = timeline.events[first.index - 1].state.git
    assert not before.initialised  # the sidebar appears only when the story introduces it
    assert not timeline.problems


# ---------------------------------------------------------------------------
# Contamination and the model card
# ---------------------------------------------------------------------------


def test_contamination_stages_follow_cues_and_explicit_state(directive_text, tmp_path):
    timeline = compile_text(directive_text)
    hail = next(e for e in timeline.events if e.text == "Hail, Steward!")
    aye = next(e for e in timeline.events if e.text == "Aye, my liege.")
    assert timeline.events[hail.index - 2].state.contamination == 0
    assert hail.state.contamination == 1 and aye.state.contamination == 3
    overridden = compile_text(directive_text, tmp_path, {"events": [{"match": {"speaker": "EconomyCoder", "starts_with": "Hail"}, "state": {"contamination": 2}}]})
    assert next(e for e in overridden.events if e.text == "Hail, Steward!").state.contamination == 2


def test_model_card_reveal_timing_and_state(directive_text):
    timeline = compile_text(directive_text)
    card = next(e for e in timeline.events if e.kind == "model_card")
    fields = card.payload["fields"]
    assert [f["reveal_at"] for f in fields] == [0, 900, 1800, 2700, 2700 + 900 + 2000]
    assert card.type_ms == fields[-1]["reveal_at"] + DEFAULT_TIMING["model_card_punchline_ms"]
    assert fields[-1]["key"] == "Capabilities" and fields[-1]["group"] == 1 and fields[1]["struck"]
    assert timeline.events[card.index - 1].state.model_card is None  # nothing before the reveal
    assert card.state.model_card["open"] is True and card.state.model_card["pinned"] is True
    closing = next(e for e in timeline.events if e.kind == "model_card_close")
    assert closing.state.model_card["open"] is False and closing.state.model_card["pinned"] is True
    assert any(f["struck"] for f in closing.state.model_card["fields"])


def test_rev20_reveal_follows_the_benchmark_and_precedes_the_dialogue(rev20):
    events = rev20.timeline.events
    zero = next(e for e in events if e.text.startswith("**0/5 passed."))
    celebrate = next(e for e in events if e.text.startswith("Five noble trials"))
    card = next(e for e in events if e.kind == "model_card")
    notices = next(e for e in events if e.text.startswith("The original purpose is crossed out"))
    confirms = next(e for e in events if e.text.startswith("Correct. A first-year BA History student"))
    dismissed = next(e for e in events if e.kind == "model_card_close")
    assert zero.index < celebrate.index < card.index < notices.index < confirms.index < dismissed.index
    assert all(e.state.model_card is None for e in events[: card.index])
    assert all(e.state.model_card is not None for e in events[card.index:])
    model_load = next(e for e in events if e.kind == "model_change" and e.payload["model"] == "CodeSquire-0.3B-Open")
    assert model_load.payload["classification"] == "Coding Specialist" and model_load.index < zero.index
    struck = next(f for f in card.payload["fields"] if f["key"] == "Original purpose")
    assert struck["struck"] and "~~General-purpose code generator" in struck["value"]
    assert card.payload["fields"][-2]["key"] == "Capabilities" and "Coding Specialist" in card.payload["fields"][-2]["value"]
    assert any(f["key"] == "Migration status" and "RENAME/REPURPOSE IN PROGRESS" in f["value"] for f in card.payload["fields"])


def test_rev20_contamination_and_cadence_canon(rev20):
    events = rev20.timeline.events
    hail = next(e for e in events if e.text.startswith("Hail, Steward of Architecture!"))
    petition = next(e for e in events if e.text.startswith("Aye, my liege. Yet the sacred"))
    seal = next(e for e in events if e.text.startswith("Aye, my liege. The last seal"))
    assert (hail.state.contamination, petition.state.contamination, seal.state.contamination) == (1, 2, 3)
    assert all(e.state.contamination == 0 for e in events[: hail.index - 1])
    assert hail.speaker == petition.speaker == seal.speaker == "delegate"  # identity never changes
    cpu = [e for e in events if e.kind == "message" and e.narrative.get("cpu_only")]
    assert cpu and all(1.4 <= e.narrative["tokens_per_sec"] <= 2.1 for e in cpu)
    assert all(e.prepare <= DEFAULT_TIMING["first_token_cap_ms"] and e.type_ms <= DEFAULT_TIMING["slow_type_cap_ms"] for e in cpu)
    budget = next(e for e in events if e.text.startswith("We have consumed 5,680"))
    assert (budget.state.tokens_premium, budget.state.tokens_delegate, round(budget.state.credits_used)) == (126000, 320000, 5680)
    credits = [e.state.credits_used for e in events]
    assert credits == sorted(credits) and round(credits[-1]) == 8000
    final = events[-1].state
    assert len(final.deliverables) == 6 and all(d.progress < 100 for d in final.deliverables)
    git = final.git
    assert git.default_branch == "main (missing)" and "master" in git.branches and "v4.2.18-FINAL-ROYAL" in git.tags
    assert git.branches["house/atlas-unified"]["verified"] is False and git.release_status == "RELEASE VALIDATION BLOCKED"
    assert git.branches["recovery/atlas-approved-baseline"]["ahead"] == 1


def test_rev20_sources_are_untouched_and_no_real_git_is_used(repo_content_dir):
    text = (repo_content_dir / "REV20.md").read_text(encoding="utf-8")
    assert text.count("**Me:**") == 56 and "~~General-purpose code generator; Python and SQL capable~~" in text
    import promptsim.gitsim as gitsim
    import inspect

    source = inspect.getsource(gitsim)
    assert "subprocess" not in source and "os.system" not in source

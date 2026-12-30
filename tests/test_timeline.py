from __future__ import annotations

from pathlib import Path

from promptsim.library import StoryLibrary, load_story_package
from promptsim.metadata import apply_companion, load_companion
from promptsim.parser import parse_story
from promptsim.speakers import SpeakerRegistry
from promptsim.timeline import compile_timeline

import yaml


def compile_sample(sample_text, companion_data=None, tmp_path: Path | None = None, story_meta=None):
    registry = SpeakerRegistry()
    parsed = parse_story(sample_text, registry)
    events = parsed.events
    if companion_data is not None:
        path = tmp_path / "sample.playback.yaml"
        path.write_text(yaml.safe_dump(companion_data), encoding="utf-8")
        companion = load_companion(path)
        assert not companion.errors, [str(p) for p in companion.errors]
        events, problems = apply_companion(parsed.events, companion, registry)
        assert not problems, [str(p) for p in problems]
    meta = {"deadline": "Friday 17:00", "credits_limit": 8000, "deliverables": ["CSV export", "Release archive"], **(story_meta or {})}
    return compile_timeline("sample", events, registry, meta)


def test_timeline_is_deterministic_and_contiguous(sample_text):
    a = compile_sample(sample_text).to_dict()
    b = compile_sample(sample_text).to_dict()
    assert a == b
    cursor = 0
    for event in a["events"]:
        t = event["timing"]
        assert t["start"] == cursor
        assert t["start"] <= t["think_start"] <= t["prepare_start"] <= t["type_start"] <= t["complete_at"] <= t["end"]
        cursor = t["end"]
    assert a["story"]["duration_ms"] == cursor > 0


def test_phase_defaults_by_participant(sample_text):
    timeline = compile_sample(sample_text)
    by_text = {e.text: e for e in timeline.events}
    developer = by_text["Please implement the CSV export. Keep it small."]
    assert developer.think == 0 and developer.type_ms > 0 and developer.wait >= 500
    agent = next(e for e in timeline.events if e.speaker == "primary" and e.kind == "message")
    assert agent.think > 0 and agent.activity["kind"] == "thinking" and agent.activity["label"]
    delegated = next(e for e in timeline.events if e.target == "delegate")
    assert delegated.activity["label"] == "Primary Agent is briefing EconomyCoder..."
    platform = next(e for e in timeline.events if e.speaker == "platform" and e.kind == "message")
    assert platform.type_ms == 0 and platform.think == 0  # near-instantaneous notices
    assert all(e.type_ms <= 16000 for e in timeline.events)  # duration caps


def test_natural_token_accounting_without_anchors(sample_text):
    timeline = compile_sample(sample_text)
    states = [e.state for e in timeline.events]
    assert states[0].tokens_total == 0 and states[0].credits_used == 0
    totals = [s.tokens_total for s in states]
    assert totals == sorted(totals)
    final = states[-1]
    assert final.tokens_premium > 0 and final.tokens_delegate > 0
    assert round(final.credits_used) == round(final.tokens_premium * 0.04 + final.tokens_delegate * 0.002)


def test_explicit_anchors_are_exact_and_not_double_counted(sample_text, tmp_path):
    companion = {
        "events": [
            {"match": {"speaker": "Primary Agent", "starts_with": "Understood"}, "state": {"tokens_premium": 10000, "tokens_delegate": 0, "credits_used": 400}},
            {"match": {"speaker": "EconomyCoder", "starts_with": "BLOCKER"}, "state": {"tokens_premium": 126000, "tokens_delegate": 320000, "credits_used": 5680}},
            {"match": {"speaker": "Platform Notice", "starts_with": "**BLOCKER"}, "state": {"jump": True, "credits_remaining": 0}},
        ]
    }
    timeline = compile_sample(sample_text, companion, tmp_path)
    by_text = {e.text.split("\n")[0]: e for e in timeline.events}
    first = next(e for e in timeline.events if e.text.startswith("Understood"))
    assert (first.state.tokens_premium, first.state.credits_used) == (10000, 400)
    blocker = next(e for e in timeline.events if e.text.startswith("BLOCKER: The prompt"))
    assert (blocker.state.tokens_premium, blocker.state.tokens_delegate, round(blocker.state.credits_used)) == (126000, 320000, 5680)
    # Between anchors the series rises monotonically and never overshoots the anchor.
    between = [e.state.credits_used for e in timeline.events if first.index < e.index <= blocker.index]
    assert between == sorted(between) and max(between) <= 5680
    platform = next(e for e in timeline.events if e.speaker == "platform" and e.kind == "message")
    assert round(platform.state.credits_used) == 8000 and platform.state.credits_remaining == 0
    before_platform = timeline.events[platform.index - 1].state.credits_used
    assert before_platform < 8000  # the jump lands on the anchor event itself
    assert platform.state.to_dict()["credits_pct"] == 100.0


def test_non_monotonic_anchor_is_reported(sample_text, tmp_path):
    companion = {
        "events": [
            {"match": {"speaker": "Primary Agent", "starts_with": "Understood"}, "state": {"credits_used": 5000}},
            {"match": {"speaker": "EconomyCoder", "starts_with": "BLOCKER"}, "state": {"credits_used": 100}},
        ]
    }
    timeline = compile_sample(sample_text, companion, tmp_path)
    assert any("lower than the previous total" in p.message for p in timeline.problems)


def test_story_clock_interpolates_and_deadline_progresses(sample_text, tmp_path):
    companion = {"events": [{"match": {"kind": "system", "title": "SESSION TERMINATED"}, "set": {"story_time": "Friday 17:05"}}]}
    timeline = compile_sample(sample_text, companion, tmp_path)
    minutes = [e.state.story_minutes for e in timeline.events]
    assert minutes == sorted(minutes)
    assert timeline.initial_state.story_minutes == 9 * 60  # Monday 09:00
    log = next(e for e in timeline.events if e.kind == "planning_log")
    assert log.state.story_minutes == 9 * 60 + 12
    remaining = [e.state.to_dict()["deadline_remaining_minutes"] for e in timeline.events]
    assert remaining[0] == 4 * 1440 + 8 * 60
    terminated = next(e for e in timeline.events if e.kind == "system")
    assert terminated.state.to_dict()["deadline_remaining_minutes"] == -5
    assert terminated.state.session_status == "terminated"


def test_backwards_story_time_is_ignored_with_warning(sample_text, tmp_path):
    companion = {"events": [{"match": {"speaker": "Primary Agent", "starts_with": "Understood"}, "set": {"story_time": "Monday 08:00"}}]}
    timeline = compile_sample(sample_text, companion, tmp_path)
    assert any("moves backwards" in p.message for p in timeline.problems)
    minutes = [e.state.story_minutes for e in timeline.events]
    assert minutes == sorted(minutes)


def test_documents_blockers_files_and_deliverables(sample_text, tmp_path):
    companion = {
        "events": [
            {"insert": "after", "match": {"speaker": "EconomyCoder", "starts_with": "Certainly"}, "event": {"kind": "document", "filename": "PRJ-X.md", "count": 3}},
            {"insert": "after", "match": {"speaker": "Primary Agent", "starts_with": "STOP."}, "event": {"kind": "file_change", "path": "AGENTS.md", "action": "modified"}},
            {"insert": "after", "match": {"speaker": "Me", "starts_with": "Goodbye"}, "event": {"kind": "file_change", "path": "AGENTS.md", "action": "restored"}},
            {"insert": "before", "match": {"speaker": "Primary Agent", "starts_with": "STOP."}, "event": {"kind": "activity", "label": "Compressing", "activity_kind": "compression", "duration_ms": 1000}},
            {"match": {"speaker": "EconomyCoder", "starts_with": "BLOCKER"}, "set": {"presentation": "deliverables"}},
            {"match": {"speaker": "Me", "starts_with": "Goodbye"}, "state": {"blockers": []}},
        ]
    }
    timeline = compile_sample(sample_text, companion, tmp_path)
    final = timeline.events[-1].state
    assert final.documents_generated == 3
    document = next(e for e in timeline.events if e.kind == "document")
    assert document.payload["available"] is False and "url" not in document.payload
    modified = next(e for e in timeline.events if e.kind == "file_change" and e.payload["action"] == "modified")
    assert modified.state.files_modified == ["AGENTS.md"]
    assert final.files_modified == []
    assert final.context_compressions == 1
    blocker = next(e for e in timeline.events if e.text.startswith("BLOCKER: The prompt"))
    assert blocker.state.blockers_total == 1 and len(blocker.state.blockers) == 1
    assert {d.name: d.progress for d in blocker.state.deliverables} == {"CSV export": 99.2, "Release archive": 98.4}
    platform = next(e for e in timeline.events if e.speaker == "platform" and e.kind == "message")
    assert len(platform.state.blockers) == 2  # the account notice adds a second blocker
    assert final.blockers == []  # explicit reset
    assert final.deliverables_completed == 0


# ---------------------------------------------------------------------------
# The real Project Atlas story
# ---------------------------------------------------------------------------


def test_rev14_budget_report_matches_story_values(rev14):
    event = next(e for e in rev14.timeline.events if e.text.startswith("We have consumed 5,680"))
    state = event.state.to_dict()
    assert (state["tokens_premium"], state["tokens_delegate"], state["credits_used"]) == (126000, 320000, 5680)
    assert state["credits_pct"] == 71.0
    assert state["acceptance_passed"] == 0
    credits = [e.state.credits_used for e in rev14.timeline.events]
    assert credits == sorted(credits)
    assert round(rev14.timeline.events[-1].state.credits_used) == 8000


def test_rev14_final_progress_indicators_stay_below_100(rev14):
    final = rev14.timeline.events[-1].state
    assert len(final.deliverables) == 6
    assert all(98 <= d.progress < 100 for d in final.deliverables)
    assert final.deliverables_completed == 0
    ledger = next(e for e in rev14.timeline.events if e.presentation and e.presentation.get("style") == "deliverables")
    assert [d.progress for d in ledger.state.deliverables] == [99.7, 99.2, 99.6, 99.1, 98.9, 98.4]


def test_rev14_upgrade_notice_appears_at_its_narrative_position(rev14):
    events = rev14.timeline.events
    notice = next(e for e in events if e.speaker == "platform" and "Account usage limit reached" in e.text)
    seal = next(e for e in events if e.text.startswith("Aye, my liege. The last seal"))
    confidence = next(e for e in events if e.text.startswith("Confidence remaineth"))
    reply = next(e for e in events if e.text == "The file. Just the path.")
    assert confidence.index < seal.index < notice.index < reply.index
    assert confidence.presentation["badges"] == ["Confidence: HIGH", "Convergence: STRONG", "Implementation blockers: NONE"]
    assert notice.presentation["style"] == "deadpan"
    assert notice.state.credits_remaining == 0 and notice.state.session_status == "blocked"
    assert events[notice.index - 1].kind == "activity"  # the final seal is still "being pressed"
    assert events[seal.index].state.credits_remaining > 0  # credits only run out at the notice
    assert sum(1 for e in events if "Account usage limit reached" in e.text) == 1


def test_rev14_deadline_and_closing_sequence(rev14):
    events = rev14.timeline.events
    remaining = [e.state.to_dict()["deadline_remaining_minutes"] for e in events]
    assert remaining[0] == 4 * 1440 + 9 * 60
    terminated = next(e for e in events if e.kind == "system" and e.title == "SESSION TERMINATED")
    assert remaining[terminated.index] < 0
    assert all(r >= 0 for r in remaining[: terminated.index - 3])
    ledger = next(e for e in events if e.kind == "report" and e.title == "FINAL MEDIEVAL STATUS REPORT")
    assert ledger.speaker == "delegate" and ledger.presentation["style"] == "ledger"
    assert "THE KINGDOM MUST UPGRADE ITS SUBSCRIPTION" in ledger.text
    resolution = next(e for e in events if e.kind == "report" and e.title == "AUTOMATED RESOLUTION RECORD")
    assert "Subscription recommendation successfully generated" in resolution.text
    assert events[-1].kind == "system" and events[-1].text == "Your previous task is ready to resume. Upgrade to continue."
    assert events[-1].presentation["style"] == "quiet"


def test_rev14_medieval_transition_and_file_changes(rev14):
    events = rev14.timeline.events
    model_loads = [e for e in events if e.kind == "model_change" and e.payload["model"] == "CodeSquire-0.3B-Open"]
    assert model_loads and model_loads[0].payload["classification"] == "Coding Specialist"
    benchmark = next(e for e in events if e.kind == "activity" and e.activity["kind"] == "test" and "qualification" in e.activity["label"])
    assert [s["result"] for s in benchmark.activity["steps"]] == ["fail"] * 5
    modified = [e for e in events if e.kind == "file_change" and e.payload["action"] == "modified"]
    assert [e.payload["path"] for e in modified] == ["AGENTS.md", "skills/software-development/SKILL.md"]
    assert modified[-1].state.files_modified == ["AGENTS.md", "skills/software-development/SKILL.md"]
    restored = [e for e in events if e.kind == "file_change" and e.payload["action"] == "restored"]
    assert restored[-1].state.files_modified == []
    hail = next(e for e in events if e.text.startswith("Hail, Steward of Architecture!"))
    assert hail.speaker == "delegate" and hail.index > modified[-1].index
    real_document = next(e for e in events if e.kind == "document" and e.payload["filename"] == "PRJ-ATL-QA-BMK-0071-REV00.md")
    assert real_document.payload["available"] is True and real_document.payload["url"].endswith("/documents/PRJ-ATL-QA-BMK-0071-REV00.md")
    assert sum(1 for e in events if e.kind == "document" and not e.payload["available"]) >= 5
    assert events[-1].state.documents_generated >= 30


def test_rev14_source_file_is_never_modified(repo_content_dir, rev14):
    text = (repo_content_dir / "REV14.md").read_text(encoding="utf-8")
    assert text.startswith("# THE PROMPT THAT ATE THE PROJECT")
    assert "**[SESSION TERMINATED]**" in text
    assert text.count("**Me:**") == 27

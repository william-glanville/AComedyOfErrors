from __future__ import annotations

from promptsim.models import MESSAGE, NARRATION, PLANNING_LOG, REPORT, SECTION, SYSTEM, StoryTime
from promptsim.parser import parse_story
from promptsim.speakers import SpeakerRegistry


def kinds(parsed):
    return [e.kind for e in parsed.events]


def test_header_metadata_is_extracted(sample_text):
    parsed = parse_story(sample_text)
    assert parsed.header.title == "SAMPLE STORY"
    assert parsed.header.subtitle == "Part I: A Test"
    assert parsed.header.revision == "3"
    assert parsed.header.document == "PRJ-TST-0001"
    assert parsed.header.status == "DRAFT"
    assert "short fictional session" in parsed.header.description


def test_speakers_targets_and_continuations(sample_text):
    parsed = parse_story(sample_text)
    messages = [e for e in parsed.events if e.kind == MESSAGE]
    assert messages[0].speaker == "developer"
    assert messages[1].speaker == "primary" and messages[1].target is None
    assert messages[2].speaker == "primary" and messages[2].target == "delegate"
    blocker = next(e for e in messages if e.text.startswith("BLOCKER: The prompt"))
    assert "blocker" in blocker.flags and "table" in blocker.flags
    assert "| CSV export | 99.2% |" in blocker.text  # table attached to the preceding message
    platform = next(e for e in messages if e.speaker == "platform")
    assert "The current subscription" in platform.text  # plain continuation paragraph attached
    assert "blocker" in platform.flags
    shout = next(e for e in messages if e.text == "STOP.")
    assert "shout" not in shout.flags  # too short to count as shouting
    assert not parsed.errors


def test_sections_scene_times_and_planning_logs(sample_text):
    parsed = parse_story(sample_text)
    section = next(e for e in parsed.events if e.kind == SECTION)
    assert section.title == "ACT I: THE START"
    assert section.story_time == StoryTime.from_parts("Monday", 9, 0)
    assert section.extra["section_kind"] == "dialogue"
    log = next(e for e in parsed.events if e.kind == PLANNING_LOG)
    assert log.speaker == "primary"
    assert log.title == "PLANNING LOG"
    assert log.story_time == StoryTime.from_parts("Monday", 9, 12)
    assert log.text.startswith("Delegation should reduce cost")


def test_report_sections_capture_field_lines_without_warnings(sample_text):
    parsed = parse_story(sample_text)
    reports = [e for e in parsed.events if e.kind == REPORT]
    assert len(reports) == 1
    report = reports[0]
    assert report.title == "FINAL REPORT"
    assert "**To:** The Keeper of the Deadline" in report.text
    assert "**Confidence of the Court:** HIGH" in report.text
    assert "Thus declareth the council." in report.text
    assert not any("Unrecognised speaker" in p.message for p in parsed.problems)
    system = next(e for e in parsed.events if e.kind == SYSTEM)
    assert system.title == "SESSION TERMINATED"


def test_unknown_speaker_in_dialogue_is_reported_not_dropped():
    text = "### ACT I\n\n**Me:** Hello.\n\n**Mystery Guest:** I should not be here.\n"
    parsed = parse_story(text)
    assert any(p.level == "warning" and "Mystery Guest" in p.message for p in parsed.problems)
    narration = [e for e in parsed.events if e.kind == NARRATION]
    assert narration and "I should not be here" in narration[0].text


def test_file_without_dialogue_is_an_error():
    parsed = parse_story("# Just a title\n\nSome prose without any speakers.\n")
    assert any(p.level == "error" for p in parsed.problems)


def test_custom_speaker_aliases_and_section_kinds():
    registry = SpeakerRegistry().with_overrides({"oracle": {"name": "Oracle", "aliases": ["The Oracle"], "role": "specialist"}})
    text = "### CHRONICLE\n\n**The Oracle:** Behold.\n\n### APPENDIX\n\n**Me:** This is dialogue despite the heading.\n"
    parsed = parse_story(text, registry, section_kinds={"APPENDIX": "dialogue"})
    assert parsed.events[1].speaker == "oracle"
    assert [e.kind for e in parsed.events] == [SECTION, MESSAGE, SECTION, MESSAGE]


def test_real_story_parses_cleanly(repo_content_dir):
    text = (repo_content_dir / "REV14.md").read_text(encoding="utf-8")
    parsed = parse_story(text)
    assert not parsed.problems, [str(p) for p in parsed.problems]
    assert sum(1 for e in parsed.events if e.kind == MESSAGE) == 96
    assert sum(1 for e in parsed.events if e.kind == PLANNING_LOG) == 14
    assert [e.title for e in parsed.events if e.kind == SECTION][0] == "ACT I: THE ECONOMICS OF OPTIMISM"
    assert parsed.header.revision == "14"


def test_story_time_parsing():
    assert StoryTime.parse("Friday, 16:58.").label == "Friday 16:58"
    assert StoryTime.parse("WEDNESDAY 15:21").minutes == 2 * 1440 + 15 * 60 + 21
    assert StoryTime.parse("Someday 10:00") is None
    assert StoryTime.parse("Monday 25:00") is None

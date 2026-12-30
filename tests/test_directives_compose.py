from __future__ import annotations

from promptsim.compose import propose_compose, simulate_final_text, time_steps, validate_steps
from promptsim.models import ANNOTATION, GIT_EVENT, MESSAGE, MODEL_CARD, MODEL_CARD_CLOSE, SECTION, TELEMETRY, VISUAL_CUE
from promptsim.parser import parse_story, parse_telemetry
from promptsim.playback import draft_at


# ---------------------------------------------------------------------------
# Parsing of stage directions
# ---------------------------------------------------------------------------


def test_directive_brackets_become_typed_events(directive_text):
    parsed = parse_story(directive_text)
    kinds = [e.kind for e in parsed.events]
    assert kinds.count(ANNOTATION) == 2  # the pause inside the card is folded into the card itself
    assert kinds.count(TELEMETRY) == 1
    assert kinds.count(GIT_EVENT) == 2
    assert kinds.count(VISUAL_CUE) == 2
    assert kinds.count(MODEL_CARD) == 1 and kinds.count(MODEL_CARD_CLOSE) == 1
    assert not parsed.errors
    # INTERLUDE headings are dialogue, not reports.
    interlude = next(e for e in parsed.events if e.kind == SECTION and e.title.startswith("INTERLUDE"))
    assert interlude.extra["section_kind"] == "dialogue"
    # The model-card heading does not open a new section: dialogue after it still belongs to the interlude.
    after_card = next(e for e in parsed.events if e.kind == MESSAGE and e.text.startswith("The capabilities still say"))
    assert after_card.section == "INTERLUDE: THE SLOW PART"


def test_model_card_fields_groups_and_strikethrough(directive_text):
    parsed = parse_story(directive_text)
    card = next(e for e in parsed.events if e.kind == MODEL_CARD)
    payload = card.extra["payload"]
    assert payload["model"] == "CodeSquire-0.3B-Open"
    keys = [f["key"] for f in payload["fields"]]
    assert keys == ["Origin", "Original purpose", "Revised purpose", "Migration status", "Capabilities"]
    struck = next(f for f in payload["fields"] if f["key"] == "Original purpose")
    assert struck["struck"] is True and struck["value"] == "~~General-purpose code generator~~"
    assert [f["group"] for f in payload["fields"]] == [0, 0, 0, 0, 1]
    assert payload["pauses"] == [{"group": 1, "text": "Pause 2 seconds. Final field appears without correction.", "ms": 2000.0}]
    closing = next(e for e in parsed.events if e.kind == MODEL_CARD_CLOSE)
    assert closing.extra["payload"]["dismissed"] is True


def test_telemetry_line_parsing():
    data = parse_telemetry("CPU inference | 1.8 output tokens/sec | first-token latency 14.2s | 0 accepted changes")
    assert data["tokens_per_sec"] == 1.8 and data["first_token_s"] == 14.2 and data["accepted_changes"] == 0 and data["cpu_only"] is True
    assert "output_tokens" not in data  # "1.8 output tokens/sec" is a rate, not a count
    data = parse_telemetry("1.6 tokens/sec | response 22% complete | estimated time remaining 4m 11s")
    assert data["percent_complete"] == 22 and data["eta_s"] == 251
    data = parse_telemetry("1.5 tokens/sec | 0 accepted changes | 1,204 output tokens generated")
    assert data["output_tokens"] == 1204
    data = parse_telemetry("CPU inference 1.4 tokens/sec | Next response ETA 6m 08s")
    assert data["eta_s"] == 368


def test_visual_cue_stage_inference(directive_text):
    parsed = parse_story(directive_text)
    cues = [e for e in parsed.events if e.kind == VISUAL_CUE]
    assert cues[0].extra["payload"]["stage"] is None  # increments from the previous stage
    assert cues[1].extra["payload"]["stage"] == 3  # "throughout" means full styling


def test_event_ids_are_stable_against_unrelated_edits(sample_text):
    original = parse_story(sample_text)
    edited = parse_story(sample_text.replace("Keep it small.", "Keep it small, please."))
    ids_a = {e.eid for e in original.events}
    ids_b = {e.eid for e in edited.events}
    changed = next(e for e in original.events if "Keep it small." in e.text)
    assert changed.eid not in ids_b  # the edited event gets a new id
    assert len(ids_a & ids_b) == len(ids_a) - 1  # every other id survives
    assert all(e.eid for e in original.events)
    assert len(ids_a) == len(original.events)  # unique even for repeated text


def test_repeated_identical_messages_get_occurrence_suffix():
    parsed = parse_story("### ACT I\n\n**Me:** NO.\n\n**Primary Agent:** NO.\n\n**Me:** NO.\n")
    ids = [e.eid for e in parsed.events if e.kind == MESSAGE]
    assert ids[0] != ids[2] and ids[2].endswith("-2")


# ---------------------------------------------------------------------------
# Human composition (CAD-06/07)
# ---------------------------------------------------------------------------


def test_compose_backspace_typo_and_correction():
    result = propose_compose(
        "Developer starts “What the hell is taking so long”, backspaces to “What is the blocker?”, mistypes “blcoker”, corrects it, then sends.",
        "What is the blocker?",
    )
    ops = [s["op"] for s in result.steps]
    assert result.confidence == "high"
    assert ops == ["type", "pause", "backspace", "type", "pause", "backspace", "type"]
    assert result.steps[0]["text"] == "What the hell is taking so long"
    assert result.steps[2]["count"] == len("What the hell is taking so long") - len("What ")
    assert "blcoker" in result.steps[3]["text"] and result.steps[5]["count"] == 7
    assert simulate_final_text(result.steps) == "What is the blocker?"


def test_compose_erase_and_retype_and_word_correction():
    result = propose_compose(
        "Developer types “This is ridiculus”, backspaces to correct “ridiculous”, deletes the entire sentence, types “Please use the approved test”, and sends.",
        "Please use the approved test. The result should be compared.",
    )
    assert simulate_final_text(result.steps) == "Please use the approved test. The result should be compared."
    assert result.confidence == "high"
    assert {"op": "backspace", "count": 9} in result.steps  # only the misspelled word is backspaced
    assert any(s["op"] == "erase" for s in result.steps)
    pause = propose_compose("Developer begins typing “OH FOR GODS SAKE”, deletes it, pauses 4 seconds, sends a shorter instruction.", "Compare the test output.")
    assert {"op": "pause", "ms": 4000} in pause.steps and simulate_final_text(pause.steps) == "Compare the test output."
    cps = propose_compose("Developer types at 54 characters/sec, pauses, deletes “just fix it,” and replaces it with “Please fix.”", "Please fix. Thanks.")
    assert cps.cps == 54.0 and simulate_final_text(cps.steps) == "Please fix. Thanks."


def test_compose_without_quotes_is_flagged_for_review():
    result = propose_compose("Developer types a long request smoothly, pauses once to correct a filename, then sends.", "Please provide a brief checkpoint against the plan.")
    assert result.confidence == "low"
    assert simulate_final_text(result.steps) == "Please provide a brief checkpoint against the plan."
    plain = propose_compose("The developer leaves the lowercase message uncorrected.", "no")
    assert plain.confidence == "high" and plain.steps == [{"op": "type", "text": "no"}]


def test_compose_validation_and_timing():
    assert validate_steps([{"op": "type", "text": "x"}, {"op": "pause", "ms": 100}, {"op": "backspace", "count": 1}, {"op": "erase"}]) == []
    problems = validate_steps([{"op": "type"}, {"op": "pause", "ms": -1}, {"op": "backspace", "count": 0}, {"op": "fly"}])
    assert len(problems) == 4
    timed = time_steps([{"op": "type", "text": "abcdefghij"}, {"op": "pause", "ms": 300}, {"op": "backspace", "count": 4}], cps=50)
    assert [s["ms"] for s in timed] == [200, 300, 180]


def test_draft_projection_mid_sequence():
    compose = {"steps": [{"op": "type", "text": "hello", "ms": 500}, {"op": "pause", "ms": 200}, {"op": "backspace", "count": 2, "ms": 100}, {"op": "type", "text": "p me", "ms": 400}]}
    assert draft_at(compose, 0)["draft"] == ""
    assert draft_at(compose, 300)["draft"] == "hel"
    assert draft_at(compose, 600) == {"draft": "hello", "step": 1, "erasing": False, "done": False}
    assert draft_at(compose, 750)["draft"] == "hell"  # halfway through a 2-char backspace
    assert draft_at(compose, 750)["erasing"] is True
    assert draft_at(compose, 1000)["draft"] == "help "  # halfway through typing "p me"
    assert draft_at(compose, 5000) == {"draft": "help me", "step": 4, "erasing": False, "done": True}

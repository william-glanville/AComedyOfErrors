from __future__ import annotations

import pytest

from promptsim.playback import COMPLETE, HOLD, IDLE, PAUSED, PLAYING, PREPARE, THINK, TYPING, WAIT, PlaybackSession


def first_agent_message(timeline):
    return next(e for e in timeline["events"] if e["kind"] == "message" and e["speaker"] == "primary")


def test_initial_state_and_transitions(rev14_timeline):
    session = PlaybackSession(rev14_timeline)
    assert session.status == IDLE and session.position == 0
    projection = session.project()
    assert projection.completed_count == 0
    assert projection.state == rev14_timeline["initial_state"]
    session.play()
    assert session.status == PLAYING
    session.pause()
    assert session.status == PAUSED
    session.resume()
    assert session.status == PLAYING
    session.toggle()
    assert session.status == PAUSED
    session.toggle()
    assert session.status == PLAYING


def test_pause_freezes_the_clock_and_resume_continues(rev14_timeline):
    session = PlaybackSession(rev14_timeline)
    session.play()
    session.advance(5000)
    assert session.position == 5000
    session.pause()
    session.advance(10_000)
    assert session.position == 5000
    frozen = session.project()
    session.resume()
    assert session.project().completed_count == frozen.completed_count
    session.advance(1000)
    assert session.position == 6000


def test_speed_scales_waiting_and_typing(rev14_timeline):
    event = first_agent_message(rev14_timeline)
    timing = event["timing"]
    slow = PlaybackSession(rev14_timeline, speed=0.5)
    fast = PlaybackSession(rev14_timeline, speed=4)
    slow.play()
    fast.play()
    slow.advance(1000)
    fast.advance(1000)
    assert slow.position == 500 and fast.position == 4000
    fast.set_speed(2)
    fast.advance(1000)
    assert fast.position == 6000
    with pytest.raises(ValueError):
        fast.set_speed(0)
    # Reaching the typing phase of the first agent message takes half the real time at 2x.
    at_1x = PlaybackSession(rev14_timeline, speed=1)
    at_2x = PlaybackSession(rev14_timeline, speed=2)
    at_1x.play()
    at_2x.play()
    at_1x.advance(timing["type_start"] + 1)
    at_2x.advance((timing["type_start"] + 1) / 2)
    assert at_1x.project().phase == TYPING and at_2x.project().phase == TYPING
    assert at_1x.project().event_index == at_2x.project().event_index == event["index"]


def test_phases_are_projected_from_the_clock(rev14_timeline):
    event = first_agent_message(rev14_timeline)
    t = event["timing"]
    session = PlaybackSession(rev14_timeline)
    session.play()
    expectations = [
        (t["start"], WAIT if t["wait"] else THINK),
        (t["think_start"] + 1, THINK),
        (t["prepare_start"] + 1, PREPARE),
        (t["type_start"] + t["type"] // 2, TYPING),
        (t["complete_at"] + 1, HOLD),
    ]
    for position, phase in expectations:
        session.seek_ms(position)
        projection = session.project()
        assert projection.event_index == event["index"]
        assert projection.phase == phase, (position, phase, projection.phase)
    typing = PlaybackSession(rev14_timeline)
    typing.seek_ms(t["type_start"] + t["type"] // 2)
    assert 0.4 < typing.project().type_progress < 0.6
    assert typing.project().completed_count == event["index"]  # current event is not yet complete
    typing.seek_ms(t["complete_at"])
    assert typing.project().completed_count == event["index"] + 1
    assert typing.project().state == event["state"]


def test_seeking_forward_and_backward_reconstructs_state(rev14_timeline):
    events = rev14_timeline["events"]
    session = PlaybackSession(rev14_timeline)
    session.play()
    budget = next(e for e in events if e["text"].startswith("We have consumed 5,680"))
    session.seek_ms(budget["timing"]["end"])
    forward = session.project()
    assert forward.state["credits_used"] == 5680
    assert forward.completed_count == budget["index"] + 1
    session.seek_event(3)
    back = session.project()
    assert back.completed_count == 3
    assert back.state == events[2]["state"]
    assert back.state["credits_used"] == 0 and back.state["documents_generated"] == 0
    assert back.state["story_time"]["label"] == "Monday 08:00"
    session.seek_ms(budget["timing"]["end"])
    assert session.project().state == forward.state  # deterministic round trip


def test_next_previous_and_skip_delay(rev14_timeline):
    events = rev14_timeline["events"]
    session = PlaybackSession(rev14_timeline)
    session.play()
    session.next_event()
    assert session.position == events[1]["timing"]["start"]
    session.next_event()
    session.next_event()
    assert session.project().event_index == 3
    session.previous_event()
    assert session.position == events[2]["timing"]["start"]
    # From the middle of a message, previous returns to the start of that message first.
    developer = events[3]
    session.seek_ms(developer["timing"]["type_start"] + 10)
    session.previous_event()
    assert session.position == developer["timing"]["start"]
    session.previous_event()
    assert session.position == events[2]["timing"]["start"]
    # Skip delay jumps past thinking straight into typing, then to completion, then to the next event.
    agent = first_agent_message(rev14_timeline)
    session.seek_ms(agent["timing"]["think_start"] + 1)
    session.skip_delay()
    assert session.position == agent["timing"]["type_start"] and session.project().phase == TYPING
    session.skip_delay()
    assert session.position == agent["timing"]["complete_at"] and session.project().phase == HOLD
    session.skip_delay()
    assert session.position == agent["timing"]["end"]
    assert session.project().event_index == agent["index"] + 1


def test_completion_and_restart_reset_counters(rev14_timeline):
    session = PlaybackSession(rev14_timeline)
    session.play()
    session.advance(session.duration + 10_000)
    assert session.status == COMPLETE
    final = session.project()
    assert final.completed_count == len(rev14_timeline["events"])
    assert final.state["credits_remaining"] == 0
    assert final.state["deadline_remaining_minutes"] < 0
    # Nothing restarts on its own.
    session.advance(60_000)
    assert session.status == COMPLETE and session.position == session.duration
    session.restart()
    assert session.status == PLAYING and session.position == 0
    fresh = session.project()
    assert fresh.completed_count == 0
    assert fresh.state["credits_used"] == 0
    assert fresh.state["tokens_total"] == 0
    assert fresh.state["documents_generated"] == 0
    assert fresh.state["blockers"] == []
    assert fresh.state["story_time"]["label"] == "Monday 08:00"
    assert fresh.state["deadline_remaining_minutes"] == 4 * 1440 + 9 * 60


def test_next_at_the_end_completes_and_play_after_complete_restarts(rev14_timeline):
    session = PlaybackSession(rev14_timeline)
    session.play()
    session.seek_event(len(rev14_timeline["events"]) - 1)
    session.next_event()
    assert session.status == COMPLETE
    session.play()
    assert session.status == PLAYING and session.position == 0


def test_switching_stories_discards_the_previous_session(rev14_timeline, repo_library):
    first = PlaybackSession(rev14_timeline)
    first.play()
    first.advance(90_000)
    assert first.project().completed_count > 0
    first.stop()
    assert first.status == IDLE and first.position == 0
    other = repo_library.get("REV13")
    second = PlaybackSession(other.timeline.to_dict())
    assert second.status == IDLE and second.position == 0
    assert second.project().completed_count == 0
    second.advance(10_000)  # not playing: the clock must not move
    assert second.position == 0

"""Reference playback model.

Playback is a pure projection of a single virtual clock onto the compiled
timeline. The clock advances by ``real_elapsed * speed`` while playing and is
frozen while paused. Every control (skip, next, previous, seek, restart) is a
clock movement, so there are no timers to orphan and no counters to drift:
rendering any position yields the same conversation and diagnostics.

The browser engine (static/js/engine.js) implements exactly this model; this
module exists so the behaviour can be tested deterministically in Python.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from typing import Any

IDLE, PLAYING, PAUSED, COMPLETE = "idle", "playing", "paused", "complete"
WAIT, THINK, PREPARE, TYPING, HOLD = "wait", "think", "prepare", "typing", "hold"
SPEEDS = (0.5, 1.0, 1.5, 2.0, 4.0)

# Director's Mode (CAD-12): independent multipliers for the three clocks.
DEFAULT_DIRECTOR = {"human": 1.0, "ai": 1.0, "first_token": 1.0, "thinking": 1.0, "dramatic": 1.0}


def scale_events(events: list[dict[str, Any]], speakers: dict[str, dict[str, Any]], director: dict[str, float] | None) -> list[dict[str, Any]]:
    """Return events with timing rescaled per Director's Mode multipliers.

    Only presentation timing changes; authored fictional telemetry (tokens/sec,
    first-token seconds, narrative think time) is left untouched.
    """
    d = {**DEFAULT_DIRECTOR, **(director or {})}
    if all(abs(v - 1.0) < 1e-9 for v in d.values()):
        return events
    scaled: list[dict[str, Any]] = []
    cursor = 0
    for event in events:
        t = event["timing"]
        role = (speakers.get(event.get("speaker") or "") or {}).get("role")
        human = role == "developer"
        wait = t["wait"] * (d["human"] if human else d["dramatic"])
        think = t["think"] * d["thinking"]
        prepare = t["prepare"] * d["first_token"]
        type_ms = t["type"] * (d["human"] if human else d["ai"])
        hold = t["hold"] * d["dramatic"]
        start = cursor
        think_start = start + wait
        prepare_start = think_start + think
        type_start = prepare_start + prepare
        complete_at = type_start + type_ms
        end = complete_at + hold
        cursor = end
        scaled.append({**event, "timing": {**t, "wait": wait, "think": think, "prepare": prepare, "type": type_ms, "hold": hold, "start": start, "think_start": think_start, "prepare_start": prepare_start, "type_start": type_start, "complete_at": complete_at, "end": end, "duration": end - start}})
    return scaled


@dataclass(frozen=True)
class Projection:
    status: str
    position: float
    speed: float
    event_index: int | None
    phase: str | None
    phase_progress: float
    type_progress: float
    completed_count: int  # events fully presented
    state: dict[str, Any]


class PlaybackSession:
    def __init__(self, timeline: dict[str, Any], speed: float = 1.0, director: dict[str, float] | None = None):
        self._source_events: list[dict[str, Any]] = timeline["events"]
        self._speakers = {s["id"]: s for s in timeline.get("speakers", [])}
        self.initial_state: dict[str, Any] = timeline.get("initial_state", {})
        self.director = {**DEFAULT_DIRECTOR, **(director or {})}
        self.position = 0.0
        self.speed = float(speed)
        self.status = IDLE
        self._rebuild()

    def _rebuild(self) -> None:
        self.events = scale_events(self._source_events, self._speakers, self.director)
        self._starts = [e["timing"]["start"] for e in self.events]
        self.duration = self.events[-1]["timing"]["end"] if self.events else 0

    def set_director(self, **multipliers: float) -> None:
        """Change Director's Mode multipliers, keeping the same event and phase fraction."""
        projection = self.project()
        self.director.update({k: float(v) for k, v in multipliers.items() if k in DEFAULT_DIRECTOR and v > 0})
        self._rebuild()
        if projection.event_index is None:
            return
        t = self.events[projection.event_index]["timing"]
        bounds = {WAIT: (t["start"], t["think_start"]), THINK: (t["think_start"], t["prepare_start"]), PREPARE: (t["prepare_start"], t["type_start"]), TYPING: (t["type_start"], t["complete_at"]), HOLD: (t["complete_at"], t["end"])}
        lo, hi = bounds[projection.phase or HOLD]
        self.position = lo + (hi - lo) * projection.phase_progress
        if self.status == COMPLETE and self.position < self.duration:
            self.status = PAUSED

    # -- controls -----------------------------------------------------------

    def play(self) -> None:
        if self.status == COMPLETE:
            self.position = 0.0
        self.status = PLAYING

    def pause(self) -> None:
        if self.status == PLAYING:
            self.status = PAUSED

    def resume(self) -> None:
        if self.status == PAUSED:
            self.status = PLAYING

    def toggle(self) -> None:
        self.pause() if self.status == PLAYING else self.play()

    def restart(self) -> None:
        self.position = 0.0
        self.status = PLAYING

    def stop(self) -> None:
        self.position = 0.0
        self.status = IDLE

    def set_speed(self, speed: float) -> None:
        if speed <= 0:
            raise ValueError("speed must be positive")
        self.speed = float(speed)

    def advance(self, real_ms: float) -> None:
        """Advance the clock by real elapsed milliseconds (only while playing)."""
        if self.status != PLAYING or real_ms <= 0:
            return
        self.seek_ms(self.position + real_ms * self.speed)

    def seek_ms(self, position: float) -> None:
        self.position = max(0.0, min(float(position), float(self.duration)))
        if self.position >= self.duration and self.events:
            self.status = COMPLETE
        elif self.status == COMPLETE:
            self.status = PAUSED

    def seek_event(self, index: int) -> None:
        index = max(0, min(index, len(self.events) - 1))
        self.seek_ms(self.events[index]["timing"]["start"])

    def skip_delay(self) -> None:
        """Jump past the current waiting/thinking/typing phase."""
        projection = self.project()
        if projection.event_index is None:
            return
        timing = self.events[projection.event_index]["timing"]
        if projection.phase in (WAIT, THINK, PREPARE):
            self.seek_ms(timing["type_start"])
        elif projection.phase == TYPING:
            self.seek_ms(timing["complete_at"])
        else:
            self.seek_ms(timing["end"])

    def next_event(self) -> None:
        projection = self.project()
        if projection.event_index is None:
            return
        if projection.event_index + 1 < len(self.events):
            self.seek_ms(self.events[projection.event_index + 1]["timing"]["start"])
        else:
            self.seek_ms(self.duration)

    def previous_event(self) -> None:
        projection = self.project()
        if projection.event_index is None:
            return
        index = projection.event_index
        timing = self.events[index]["timing"]
        # Going back from the middle of a message returns to its start; from its start to the previous event.
        if self.position > timing["start"] and self.position < timing["complete_at"] and index > 0:
            self.seek_ms(timing["start"])
        else:
            self.seek_ms(self.events[max(0, index - 1)]["timing"]["start"])

    # -- projection ---------------------------------------------------------

    def event_index_at(self, position: float) -> int | None:
        if not self.events:
            return None
        if position >= self.duration:
            return len(self.events) - 1
        return max(0, bisect_right(self._starts, position) - 1)

    def project(self) -> Projection:
        index = self.event_index_at(self.position)
        if index is None:
            return Projection(self.status, self.position, self.speed, None, None, 0.0, 0.0, 0, dict(self.initial_state))
        timing = self.events[index]["timing"]
        p = self.position
        if p >= self.duration:
            phase, progress, type_progress = HOLD, 1.0, 1.0
        elif p < timing["think_start"]:
            phase, progress, type_progress = WAIT, _fraction(p, timing["start"], timing["think_start"]), 0.0
        elif p < timing["prepare_start"]:
            phase, progress, type_progress = THINK, _fraction(p, timing["think_start"], timing["prepare_start"]), 0.0
        elif p < timing["type_start"]:
            phase, progress, type_progress = PREPARE, _fraction(p, timing["prepare_start"], timing["type_start"]), 0.0
        elif p < timing["complete_at"]:
            type_progress = _fraction(p, timing["type_start"], timing["complete_at"])
            phase, progress = TYPING, type_progress
        else:
            phase, progress, type_progress = HOLD, _fraction(p, timing["complete_at"], timing["end"]), 1.0
        completed = index + 1 if phase == HOLD else index
        state = self.events[completed - 1]["state"] if completed > 0 else self.initial_state
        return Projection(self.status, p, self.speed, index, phase, progress, type_progress, completed, dict(state))


def _fraction(p: float, start: float, end: float) -> float:
    if end <= start:
        return 1.0
    return max(0.0, min(1.0, (p - start) / (end - start)))


def draft_at(compose: dict[str, Any], elapsed_ms: float) -> dict[str, Any]:
    """Project a composition sequence onto an elapsed typing time.

    Returns the visible draft text, the active step index and whether the draft
    is currently being erased. Mirrors ``composeDraftAt`` in static/js/typing.js.
    """
    draft = ""
    cursor = 0.0
    steps = compose.get("steps") or []
    for index, step in enumerate(steps):
        ms = float(step.get("ms", 0))
        op = step.get("op")
        if elapsed_ms >= cursor + ms:
            if op == "type":
                draft += str(step.get("text", ""))
            elif op == "backspace":
                draft = draft[: max(0, len(draft) - int(step.get("count", 0)))]
            elif op == "erase":
                draft = ""
            cursor += ms
            continue
        fraction = _fraction(elapsed_ms, cursor, cursor + ms)
        if op == "type":
            text = str(step.get("text", ""))
            draft += text[: int(len(text) * fraction)]
        elif op == "backspace":
            draft = draft[: max(0, len(draft) - int(int(step.get("count", 0)) * fraction))]
        elif op == "erase":
            draft = "" if fraction >= 0.5 else draft
        return {"draft": draft, "step": index, "erasing": op in ("backspace", "erase"), "done": False}
    return {"draft": draft, "step": len(steps), "erasing": False, "done": True}

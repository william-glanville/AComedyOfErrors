"""Default parser for dialogue-style Markdown stories.

The parser is deliberately tolerant: it recognises the established conventions
(``**Speaker:** text``, ``**Speaker to Target:** text``, ``**[AGENT: LOG TITLE]**``
planning logs, ``### ACT`` headings, ``*Monday, 08:00.*`` scene markers,
tables, lists and continuation paragraphs) and reports anything ambiguous as a
:class:`Problem` instead of silently discarding it.

Source files are never modified.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

from .models import (
    ANNOTATION,
    GIT_EVENT,
    MESSAGE,
    MODEL_CARD,
    MODEL_CARD_CLOSE,
    NARRATION,
    PLANNING_LOG,
    REPORT,
    SECTION,
    SYSTEM,
    TELEMETRY,
    VISUAL_CUE,
    ParsedStory,
    Problem,
    RawEvent,
    StoryHeader,
    StoryTime,
)
from .speakers import NARRATOR, PLATFORM, SpeakerRegistry

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_BRACKET_RE = re.compile(r"^\*\*\[(?P<label>[^\]]+)\]\*\*\s*(?P<rest>.*)$")
_SPEAKER_RE = re.compile(r"^\*\*(?P<label>[^*\[\]]+?):\*\*\s*(?P<text>.*)$")
_META_LINE_RE = re.compile(r"^\*\*[^*]+:\*\*[^|]*\|\s*\*\*[^*]+:\*\*")
_META_FIELD_RE = re.compile(r"\*\*(?P<key>[^*]+?):\*\*\s*(?P<value>[^|]*)")
_ITALIC_BLOCK_RE = re.compile(r"^\*(?!\*)(?P<text>.+?)\*$", re.DOTALL)
_DIALOGUE_HEADING_RE = re.compile(r"^(ACT|PART|SCENE|CHAPTER|EPISODE|DAY|INTERLUDE|PROLOGUE|EPILOGUE)\b", re.IGNORECASE)
_MODEL_CARD_HEADING_RE = re.compile(r"model card", re.IGNORECASE)
_TABLE_LINE_RE = re.compile(r"^\s*\|")
_LIST_LINE_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_UPPER_RE = re.compile(r"[A-Z]")
_LOWER_RE = re.compile(r"[a-z]")

# Bracketed stage directions. Keys are upper-cased label prefixes.
DIRECTIVE_KINDS = {
    "PLAYBACK": ANNOTATION,
    "DIAGNOSTICS": ANNOTATION,
    "DELEGATE TELEMETRY": TELEMETRY,
    "TELEMETRY": TELEMETRY,
    "GIT": GIT_EVENT,
    "VISUAL CUE": VISUAL_CUE,
    "MODEL CARD REVEAL": MODEL_CARD,
    "MODEL CARD": MODEL_CARD_CLOSE,
}


@dataclass
class _Block:
    lines: list[str]
    start: int

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    @property
    def first(self) -> str:
        return self.lines[0]


@dataclass
class _ParseState:
    registry: SpeakerRegistry
    section_kinds: dict[str, str]
    events: list[RawEvent] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)
    header: StoryHeader = field(default_factory=StoryHeader)
    section_title: str | None = None
    section_kind: str = "preamble"
    open_event: RawEvent | None = None  # event that may still receive continuation blocks
    last_event: RawEvent | None = None
    model_card: RawEvent | None = None  # model card currently collecting fields
    model_card_group: int = 0

    def emit(self, event: RawEvent, open_for_continuation: bool = True) -> RawEvent:
        event.section = self.section_title
        self.events.append(event)
        self.last_event = event
        self.open_event = event if open_for_continuation else None
        if event.kind in (MESSAGE, PLANNING_LOG, SECTION, SYSTEM) and self.model_card is not None and event is not self.model_card:
            self.model_card = None
        return event

    def warn(self, message: str, line: int | None) -> None:
        self.problems.append(Problem("warning", message, line))

    def error(self, message: str, line: int | None) -> None:
        self.problems.append(Problem("error", message, line))


def split_blocks(text: str) -> list[_Block]:
    """Split Markdown into blank-line separated blocks, keeping line numbers."""
    blocks: list[_Block] = []
    current: list[str] = []
    start = 0
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.rstrip()
        if not line.strip():
            if current:
                blocks.append(_Block(current, start))
                current = []
            continue
        if not current:
            start = number
        # Headings and speaker lines always begin a new block even without a blank line.
        if current and (_HEADING_RE.match(line) or _SPEAKER_RE.match(line) or _BRACKET_RE.match(line)):
            blocks.append(_Block(current, start))
            current, start = [], number
        current.append(line)
    if current:
        blocks.append(_Block(current, start))
    return blocks


def parse_story(text: str, registry: SpeakerRegistry | None = None, section_kinds: dict[str, str] | None = None) -> ParsedStory:
    """Parse Markdown dialogue into ordered raw events."""
    state = _ParseState(registry or SpeakerRegistry(), {k.strip().lower(): v for k, v in (section_kinds or {}).items()})
    for block in split_blocks(text):
        _consume(state, block)
    _finalize_header(state)
    if not any(e.kind == MESSAGE for e in state.events):
        state.error("No dialogue messages were recognised in this file.", None)
    assign_event_ids(state.events)
    return ParsedStory(header=state.header, events=state.events, problems=state.problems)


def assign_event_ids(events: list[RawEvent]) -> None:
    """Assign stable ids: a content hash plus an occurrence counter.

    The id survives metadata regeneration and unrelated edits elsewhere in the
    file; it only changes when the event's own kind, speaker or text changes.
    """
    seen: dict[str, int] = {}
    for event in events:
        basis = f"{event.kind}|{event.speaker or ''}|{event.title or ''}|{_normalise(event.text)}"
        digest = hashlib.sha1(basis.encode("utf-8")).hexdigest()[:8]
        occurrence = seen.get(digest, 0) + 1
        seen[digest] = occurrence
        prefix = {MESSAGE: "msg", PLANNING_LOG: "log", SECTION: "sec", SYSTEM: "sys", REPORT: "rep", NARRATION: "nar"}.get(event.kind, event.kind[:3])
        event.eid = f"{prefix}-{digest}" + (f"-{occurrence}" if occurrence > 1 else "")


def _normalise(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip().lower()


def _consume(state: _ParseState, block: _Block) -> None:
    first = block.first
    heading = _HEADING_RE.match(first)
    if heading:
        _consume_heading(state, block, len(heading.group(1)), heading.group(2))
        return
    if state.section_kind == "preamble" and _META_LINE_RE.match(first):
        _consume_meta_line(state, first)
        return
    bracket = _BRACKET_RE.match(first)
    if bracket:
        _consume_bracket(state, block, bracket.group("label").strip(), bracket.group("rest"))
        return
    speaker_match = _SPEAKER_RE.match(first)
    if speaker_match:
        _consume_speaker_line(state, block, speaker_match.group("label").strip(), speaker_match.group("text"))
        return
    italic = _ITALIC_BLOCK_RE.match(block.text) if not _TABLE_LINE_RE.match(first) else None
    if italic:
        _consume_italic(state, block, italic.group("text").strip())
        return
    _consume_continuation(state, block)


def _consume_heading(state: _ParseState, block: _Block, level: int, title: str) -> None:
    if level == 1 and state.header.title is None and state.section_kind == "preamble":
        state.header.title = title
        return
    if level == 2 and state.header.subtitle is None and state.section_kind == "preamble":
        state.header.subtitle = title
        return
    if state.model_card is not None and _MODEL_CARD_HEADING_RE.search(title):
        # "### CodeSquire-0.3B-Open: Model Card" names the card announced by the reveal bracket.
        state.model_card.title = title
        state.model_card.extra["payload"]["model"] = title.split(":")[0].strip()
        if len(block.lines) > 1:
            _consume(state, _Block(block.lines[1:], block.start + 1))
        return
    kind = state.section_kinds.get(title.strip().lower())
    if kind is None:
        kind = "dialogue" if _DIALOGUE_HEADING_RE.match(title) else "report"
    state.section_title = title
    state.section_kind = kind
    event = RawEvent(kind=SECTION, title=title, line=block.start, extra={"section_kind": kind, "level": level})
    state.emit(event, open_for_continuation=False)
    if len(block.lines) > 1:
        _consume(state, _Block(block.lines[1:], block.start + 1))


def _consume_meta_line(state: _ParseState, line: str) -> None:
    for match in _META_FIELD_RE.finditer(line):
        key, value = match.group("key").strip().lower(), match.group("value").strip()
        if key == "document":
            state.header.document = value
        elif key == "revision":
            state.header.revision = value
        elif key == "status":
            state.header.status = value


def _consume_bracket(state: _ParseState, block: _Block, label: str, rest: str) -> None:
    body_lines = ([rest] if rest.strip() else []) + block.lines[1:]
    directive_kind, directive_text = _parse_directive(label)
    if directive_kind is not None:
        _consume_directive(state, block, directive_kind, directive_text, body_lines)
        return
    speaker_id, title, when = _parse_log_label(state.registry, label)
    if speaker_id and title:
        event = RawEvent(
            kind=PLANNING_LOG,
            speaker=speaker_id,
            title=title,
            label=label,
            text="\n".join(body_lines).strip(),
            story_time=when,
            line=block.start,
        )
        state.emit(event)
        return
    if state.section_kind == "report":
        event = RawEvent(kind=REPORT, speaker=PLATFORM, title=label, label=label, text="\n".join(body_lines).strip(), line=block.start)
        state.emit(event)
        return
    event = RawEvent(kind=SYSTEM, speaker=PLATFORM, title=label, label=label, text="\n".join(body_lines).strip(), line=block.start)
    state.emit(event)


def _parse_directive(label: str) -> tuple[str | None, str]:
    head, sep, tail = label.partition(":")
    key = head.strip().upper()
    if not sep or key not in DIRECTIVE_KINDS:
        return None, ""
    return DIRECTIVE_KINDS[key], tail.strip()


def _consume_directive(state: _ParseState, block: _Block, kind: str, text: str, body_lines: list[str]) -> None:
    full_text = "\n".join([text] + body_lines).strip() if body_lines else text
    if kind == MODEL_CARD:
        model = text.split(".")[0].strip()
        event = RawEvent(kind=MODEL_CARD, title=model or "Model Card", label=text, text="", line=block.start, extra={"payload": {"model": model, "fields": [], "direction": text}})
        state.emit(event, open_for_continuation=False)
        state.model_card = event
        state.model_card_group = 0
        return
    if kind == ANNOTATION and state.model_card is not None and re.match(r"^pause\b", text, re.IGNORECASE):
        # A pause inside a model card separates field groups (the punchline comes last).
        state.model_card_group += 1
        state.model_card.extra["payload"].setdefault("pauses", []).append({"group": state.model_card_group, "text": text, "ms": _seconds_in(text) * 1000})
        return
    payload: dict[str, object] = {"direction": full_text}
    if kind == TELEMETRY:
        payload.update(parse_telemetry(full_text))
    elif kind == GIT_EVENT:
        payload["summary"] = full_text
        payload["ops"] = []
    elif kind == VISUAL_CUE:
        payload["stage"] = 3 if re.search(r"\b(throughout|full|entire|complete)\b", full_text, re.IGNORECASE) else None
    elif kind == MODEL_CARD_CLOSE:
        payload["dismissed"] = bool(re.search(r"dismiss|close", full_text, re.IGNORECASE))
    event = RawEvent(kind=kind, speaker=None, label=full_text, text=full_text, line=block.start, extra={"payload": payload})
    state.emit(event, open_for_continuation=False)


_SECONDS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*-?\s*(?:seconds?|secs?|s)\b", re.IGNORECASE)
_WORD_SECONDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}


def _seconds_in(text: str) -> float:
    match = _SECONDS_RE.search(text)
    if match:
        return float(match.group(1))
    words = re.search(r"\b(" + "|".join(_WORD_SECONDS) + r")\s+seconds?\b", text, re.IGNORECASE)
    return float(_WORD_SECONDS[words.group(1).lower()]) if words else 0.0


_TPS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:output\s+)?tokens?\s*/\s*sec|(\d+(?:\.\d+)?)\s*(?:output\s+)?tokens?\s+per\s+sec", re.IGNORECASE)
_FIRST_TOKEN_RE = re.compile(r"first-?token latency\s*(\d+(?:\.\d+)?)\s*s", re.IGNORECASE)
_PERCENT_RE = re.compile(r"(\d{1,3})%\s*complete", re.IGNORECASE)
_ETA_RE = re.compile(r"(?:estimated time remaining|eta)\s*(?:(\d+)m\s*)?(\d+)s", re.IGNORECASE)
_THINKING_RE = re.compile(r"thinking\s*(\d+)\s*s\b", re.IGNORECASE)
_OUTPUT_TOKENS_RE = re.compile(r"([\d,]+)\s*output tokens(?!\s*(?:/|per\b))", re.IGNORECASE)
_ACCEPTED_RE = re.compile(r"(\d+)\s*accepted changes", re.IGNORECASE)


def parse_telemetry(text: str) -> dict[str, object]:
    """Extract structured figures from an authored telemetry line (best effort)."""
    data: dict[str, object] = {"fields": [part.strip() for part in text.split("|") if part.strip()]}
    tps = _TPS_RE.search(text)
    if tps:
        data["tokens_per_sec"] = float(tps.group(1) or tps.group(2))
    first = _FIRST_TOKEN_RE.search(text)
    if first:
        data["first_token_s"] = float(first.group(1))
    pct = _PERCENT_RE.search(text)
    if pct:
        data["percent_complete"] = int(pct.group(1))
    eta = _ETA_RE.search(text)
    if eta:
        data["eta_s"] = int(eta.group(1) or 0) * 60 + int(eta.group(2))
    thinking = _THINKING_RE.search(text)
    if thinking:
        data["thinking_s"] = int(thinking.group(1))
    tokens = _OUTPUT_TOKENS_RE.search(text)
    if tokens:
        data["output_tokens"] = int(tokens.group(1).replace(",", ""))
    accepted = _ACCEPTED_RE.search(text)
    if accepted:
        data["accepted_changes"] = int(accepted.group(1))
    if re.search(r"\bcpu\b", text, re.IGNORECASE):
        data["cpu_only"] = True
    return data


def _parse_log_label(registry: SpeakerRegistry, label: str) -> tuple[str | None, str | None, StoryTime | None]:
    if ":" not in label:
        return None, None, None
    speaker_label, _, remainder = label.partition(":")
    speaker = registry.resolve(speaker_label)
    if speaker is None:
        return None, None, None
    title = remainder.strip()
    when = None
    head, sep, tail = title.rpartition(",")
    if sep and StoryTime.parse(tail):
        when = StoryTime.parse(tail)
        title = head.strip()
    return speaker.id, title or "Planning Log", when


def _consume_speaker_line(state: _ParseState, block: _Block, label: str, text: str) -> None:
    speaker_label, target_label = label, None
    if " to " in label:
        head, _, tail = label.partition(" to ")
        if state.registry.resolve(head):
            speaker_label, target_label = head.strip(), tail.strip()
    speaker = state.registry.resolve(speaker_label)
    if speaker is None:
        if state.model_card is not None:
            _add_model_card_field(state, block, label)
            return
        if state.section_kind == "report" and state.open_event is not None:
            # Field lines inside a formal report, e.g. "**Root cause:** ...".
            _append(state.open_event, block.text)
            return
        if state.section_kind == "preamble":
            # Header metadata written on separate lines.
            _consume_meta_line(state, block.first)
            return
        state.warn(f"Unrecognised speaker label '{label}'; shown as narration.", block.start)
        state.emit(RawEvent(kind=NARRATION, speaker=NARRATOR, text=block.text, label=label, line=block.start))
        return
    target_id = None
    if target_label:
        target = state.registry.resolve(target_label)
        if target is None:
            state.warn(f"Unrecognised delegation target '{target_label}' for '{speaker.name}'.", block.start)
        else:
            target_id = target.id
    body = "\n".join([text] + block.lines[1:]).strip()
    event = RawEvent(kind=MESSAGE, speaker=speaker.id, target=target_id, label=label, text=body, line=block.start)
    if target_label and target_id is None:
        event.extra["target_label"] = target_label
    _apply_text_flags(event)
    state.emit(event)


def _add_model_card_field(state: _ParseState, block: _Block, first_label: str) -> None:
    """Attach ``**Key:** value`` lines (one or more per block) to the open model card."""
    card = state.model_card
    assert card is not None
    for offset, line in enumerate(block.lines):
        match = _SPEAKER_RE.match(line.rstrip())
        if not match:
            # Continuation of the previous field value.
            fields = card.extra["payload"]["fields"]
            if fields:
                fields[-1]["value"] = f"{fields[-1]['value']} {line.strip()}".strip()
            continue
        key, value = match.group("label").strip(), match.group("text").strip()
        card.extra["payload"]["fields"].append(
            {
                "key": key,
                "value": value,
                "group": state.model_card_group,
                "struck": bool(re.search(r"~~.+~~", value)),
                "line": block.start + offset,
            }
        )
    card.text = "\n".join(f"**{f['key']}:** {f['value']}" for f in card.extra["payload"]["fields"])


def _consume_italic(state: _ParseState, block: _Block, text: str) -> None:
    when = StoryTime.parse(text) if re.match(r"^(mon|tues|wednes|thurs|fri|satur|sun)day", text, re.IGNORECASE) else None
    if when:
        note = re.sub(r"^[A-Za-z]+,?\s*\d{1,2}:\d{2}\.?\s*", "", text).strip()
        last = state.last_event
        if last is not None and last.kind == SECTION and last.story_time is None:
            last.story_time = when
            last.extra["note"] = note
            return
        state.emit(RawEvent(kind=NARRATION, speaker=NARRATOR, text=note, story_time=when, line=block.start), open_for_continuation=False)
        return
    last = state.last_event
    if last is not None and last.kind == PLANNING_LOG and not last.text and state.open_event is last:
        last.text = text
        return
    if state.section_kind == "report" and state.open_event is not None:
        _append(state.open_event, block.text)
        return
    if state.section_kind == "report" and last is not None and last.kind == SECTION:
        last.extra["note"] = text
        return
    if state.section_kind == "preamble":
        header = state.header
        header.description = f"{header.description}\n\n{text}".strip() if header.description else text
        state.emit(RawEvent(kind=NARRATION, speaker=NARRATOR, text=text, line=block.start), open_for_continuation=False)
        return
    state.emit(RawEvent(kind=NARRATION, speaker=NARRATOR, text=text, line=block.start), open_for_continuation=False)


def _consume_continuation(state: _ParseState, block: _Block) -> None:
    if state.section_kind == "report":
        if state.open_event is None or state.open_event.kind != REPORT:
            title = state.section_title or "Report"
            state.emit(RawEvent(kind=REPORT, speaker=PLATFORM, title=title, text=block.text, line=block.start))
        else:
            _append(state.open_event, block.text)
        return
    if state.open_event is not None:
        _append(state.open_event, block.text)
        if state.open_event.kind == MESSAGE:
            _apply_text_flags(state.open_event)
        return
    if state.section_kind == "preamble":
        state.warn("Unattached text before the first section; shown as narration.", block.start)
    else:
        state.warn("Text could not be attributed to a speaker; shown as narration.", block.start)
    state.emit(RawEvent(kind=NARRATION, speaker=NARRATOR, text=block.text, line=block.start), open_for_continuation=False)


def _append(event: RawEvent, text: str) -> None:
    event.text = f"{event.text}\n\n{text}".strip() if event.text else text


def _apply_text_flags(event: RawEvent) -> None:
    flags = set(event.flags)
    plain = re.sub(r"[*_`]", "", event.text).strip()
    if re.match(r"^BLOCKER\b", plain):
        flags.add("blocker")
    if any(_TABLE_LINE_RE.match(line) for line in event.text.splitlines()):
        flags.add("table")
    uppers, lowers = len(_UPPER_RE.findall(plain)), len(_LOWER_RE.findall(plain))
    if uppers >= 8 and uppers / max(1, uppers + lowers) > 0.8:
        flags.add("shout")
    event.flags = sorted(flags)


def _finalize_header(state: _ParseState) -> None:
    if state.header.title is None:
        state.warn("No top-level heading found; the filename will be used as the story title.", None)

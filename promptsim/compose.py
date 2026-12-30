"""Human composition sequences (CAD-06/07).

An authored ``[PLAYBACK: Developer types "...", deletes it, ...]`` direction is
turned into an explicit, reviewable sequence of steps:

    {"op": "type", "text": "..."}
    {"op": "pause", "ms": 900}
    {"op": "backspace", "count": 7}
    {"op": "erase"}

Only the final sent message ever becomes a chat entry; the steps describe the
transient draft. The heuristic reports a confidence level so the preparation
report can flag sequences that need human review, and authors can always write
the steps explicitly in the companion file.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from typing import Any

_QUOTE_RE = re.compile(r"[“\"]([^”\"]+)[”\"]")
_PAUSE_RE = re.compile(r"pauses?\s*(?:for\s*)?(\d+(?:\.\d+)?)\s*(?:seconds?|secs?|s)\b", re.IGNORECASE)
_CPS_RE = re.compile(r"(\d+)\s*(?:characters|chars)\s*(?:/|per)\s*sec", re.IGNORECASE)
_WORD_RE = re.compile(r"[A-Za-z']+")

DEFAULT_PAUSE_MS = 900
TYPO_PAUSE_MS = 350


@dataclass
class ComposeResult:
    steps: list[dict[str, Any]]
    confidence: str  # high | medium | low
    notes: list[str] = field(default_factory=list)
    cps: float | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"steps": self.steps, "confidence": self.confidence, "notes": self.notes}
        if self.cps:
            data["cps"] = self.cps
        return data


def _simulate(steps: list[dict[str, Any]]) -> str:
    draft = ""
    for step in steps:
        op = step.get("op")
        if op == "type":
            draft += str(step.get("text", ""))
        elif op == "backspace":
            draft = draft[: max(0, len(draft) - int(step.get("count", 0)))]
        elif op == "erase":
            draft = ""
    return draft


def simulate_final_text(steps: list[dict[str, Any]]) -> str:
    return _simulate(steps)


def _common_prefix(a: str, b: str) -> int:
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


def _closest_word(final_text: str, typo: str) -> tuple[str, int] | None:
    """Find the word in the final message most similar to the typo and its offset."""
    best: tuple[float, str, int] | None = None
    for match in _WORD_RE.finditer(final_text):
        word = match.group(0)
        ratio = difflib.SequenceMatcher(None, word.lower(), typo.lower()).ratio()
        if best is None or ratio > best[0]:
            best = (ratio, word, match.start())
    if best is None or best[0] < 0.6:
        return None
    return best[1], best[2]


def _type_with_typo(final_text: str, typo: str, correct: str, offset: int, steps: list[dict[str, Any]]) -> None:
    """Type ``final_text`` but mistype ``correct`` (at ``offset``) as ``typo`` first."""
    before = final_text[:offset]
    after = final_text[offset + len(correct):]
    if before:
        steps.append({"op": "type", "text": before})
    steps.append({"op": "type", "text": typo})
    steps.append({"op": "pause", "ms": TYPO_PAUSE_MS})
    steps.append({"op": "backspace", "count": len(typo)})
    steps.append({"op": "type", "text": correct})
    if after:
        steps.append({"op": "type", "text": after})


def propose_compose(direction: str, final_text: str) -> ComposeResult:
    """Build a composition sequence from an authored direction and the sent text."""
    notes: list[str] = []
    steps: list[dict[str, Any]] = []
    cps_match = _CPS_RE.search(direction)
    cps = float(cps_match.group(1)) if cps_match else None

    quotes = [(m.start(), m.group(1)) for m in _QUOTE_RE.finditer(direction)]
    if not quotes:
        # No explicit drafts: type the final message, with a hesitation if the direction mentions pausing.
        if re.search(r"\bpause", direction, re.IGNORECASE):
            half = max(1, len(final_text) // 2)
            cut = final_text.rfind(" ", 0, half)
            cut = cut if cut > 0 else half
            pause = _PAUSE_RE.search(direction)
            steps = [
                {"op": "type", "text": final_text[:cut]},
                {"op": "pause", "ms": int(float(pause.group(1)) * 1000) if pause else DEFAULT_PAUSE_MS},
                {"op": "type", "text": final_text[cut:]},
            ]
        else:
            steps = [{"op": "type", "text": final_text}]
        confidence = "high" if not re.search(r"\b(delet|backspac|correct|mistyp|erase)", direction, re.IGNORECASE) else "low"
        if confidence == "low":
            notes.append("Direction describes edits but quotes no draft text; a plain typing sequence was proposed.")
        return ComposeResult(steps, confidence, notes, cps)

    draft = ""
    pending_typo: str | None = None
    previous_end = 0
    for position, quote in quotes:
        verb = direction[previous_end:position].lower()
        previous_end = position + len(quote) + 2
        pause = _PAUSE_RE.search(verb)
        if pause:
            steps.append({"op": "pause", "ms": int(float(pause.group(1)) * 1000)})
        elif re.search(r"\bpauses?\b", verb) and steps:
            steps.append({"op": "pause", "ms": DEFAULT_PAUSE_MS})
        if re.search(r"\bmistyp|\btypo\b", verb):
            pending_typo = quote
            continue
        if re.search(r"deletes?\b|erases?\b|clears?\b", verb) and draft:
            steps.append({"op": "pause", "ms": DEFAULT_PAUSE_MS})
            steps.append({"op": "erase"})
            draft = ""
        if re.search(r"backspaces? to|replaces? (?:it )?with|corrects? (?:it )?(?:to )?|to correct", verb) and draft:
            prefix = _common_prefix(draft, quote)
            last_word = _WORD_RE.findall(draft)[-1] if _WORD_RE.findall(draft) else ""
            if prefix == 0 and last_word and difflib.SequenceMatcher(None, last_word.lower(), quote.lower()).ratio() >= 0.6:
                # Correcting just the last word (e.g. "ridiculus" -> "ridiculous").
                steps.append({"op": "pause", "ms": TYPO_PAUSE_MS})
                steps.append({"op": "backspace", "count": len(draft) - draft.rfind(last_word)})
                draft = draft[: draft.rfind(last_word)]
                steps.append({"op": "type", "text": quote})
                draft += quote
                continue
            if prefix == 0 and draft:
                steps.append({"op": "pause", "ms": DEFAULT_PAUSE_MS})
                steps.append({"op": "erase"})
                draft = ""
            elif len(draft) > prefix:
                steps.append({"op": "pause", "ms": DEFAULT_PAUSE_MS})
                steps.append({"op": "backspace", "count": len(draft) - prefix})
                draft = draft[:prefix]
            remainder = quote[len(draft):]
            if remainder:
                steps.append({"op": "type", "text": remainder})
                draft += remainder
            continue
        steps.append({"op": "type", "text": quote})
        draft += quote

    tail = direction[previous_end:].lower()
    tail_pause = _PAUSE_RE.search(tail)
    if re.search(r"deletes? (?:it|the entire|everything|the sentence)|erases?", tail) and draft:
        steps.append({"op": "pause", "ms": DEFAULT_PAUSE_MS})
        steps.append({"op": "erase"})
        draft = ""
    if tail_pause:
        steps.append({"op": "pause", "ms": int(float(tail_pause.group(1)) * 1000)})

    # Reconcile the simulated draft with the message actually sent.
    if draft == final_text:
        pass
    elif final_text.startswith(draft):
        remainder = final_text[len(draft):]
        if pending_typo:
            found = _closest_word(remainder, pending_typo)
            if found:
                word, offset = found
                _type_with_typo(remainder, pending_typo, word, offset, steps)
                pending_typo = None
            else:
                steps.append({"op": "type", "text": remainder})
        else:
            steps.append({"op": "type", "text": remainder})
        draft = final_text
    else:
        notes.append(f"Draft '{draft[:40]}' is not a prefix of the sent message; the draft is erased before the final text is typed.")
        steps.append({"op": "pause", "ms": DEFAULT_PAUSE_MS})
        steps.append({"op": "erase"})
        steps.append({"op": "type", "text": final_text})
        draft = final_text

    if pending_typo:
        # The typo belongs inside text that was already typed: re-express the last typed run with the typo.
        found = _closest_word(final_text, pending_typo)
        if found and steps and steps[-1].get("op") == "type" and found[0] in steps[-1]["text"]:
            last = steps.pop()
            start = last["text"].find(found[0])
            _type_with_typo(last["text"], pending_typo, found[0], start, steps)
        else:
            notes.append(f"Could not place the typo '{pending_typo}' in the sent message.")

    steps = _merge_adjacent(steps)
    simulated = _simulate(steps)
    if simulated != final_text:
        notes.append("Simulated draft does not match the sent message exactly; please review.")
        confidence = "low"
    elif notes:
        confidence = "medium"
    else:
        confidence = "high"
    return ComposeResult(steps, confidence, notes, cps)


def _merge_adjacent(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    for step in steps:
        if merged and step.get("op") == "type" and merged[-1].get("op") == "type":
            merged[-1] = {"op": "type", "text": merged[-1]["text"] + step["text"]}
        elif merged and step.get("op") == "pause" and merged[-1].get("op") == "pause":
            merged[-1] = {"op": "pause", "ms": merged[-1]["ms"] + step["ms"]}
        else:
            merged.append(dict(step))
    return merged


def validate_steps(steps: Any) -> list[str]:
    """Return human-readable problems with an authored compose sequence."""
    problems: list[str] = []
    if not isinstance(steps, list) or not steps:
        return ["compose.steps must be a non-empty list"]
    for i, step in enumerate(steps):
        if not isinstance(step, dict) or "op" not in step:
            problems.append(f"compose.steps[{i}] must be a mapping with an 'op'")
            continue
        op = step["op"]
        if op == "type" and not isinstance(step.get("text"), str):
            problems.append(f"compose.steps[{i}] 'type' requires text")
        elif op == "pause" and not (isinstance(step.get("ms"), (int, float)) and 0 <= step["ms"] <= 30000):
            problems.append(f"compose.steps[{i}] 'pause' requires ms between 0 and 30000")
        elif op == "backspace" and not (isinstance(step.get("count"), int) and step["count"] > 0):
            problems.append(f"compose.steps[{i}] 'backspace' requires a positive count")
        elif op not in ("type", "pause", "backspace", "erase"):
            problems.append(f"compose.steps[{i}] has unknown op '{op}'")
    return problems


def time_steps(steps: list[dict[str, Any]], cps: float, backspace_ms: float = 45.0) -> list[dict[str, Any]]:
    """Attach a duration (ms) to each step and return the timed copy."""
    timed: list[dict[str, Any]] = []
    for step in steps:
        op = step.get("op")
        if op == "type":
            text = str(step.get("text", ""))
            shout = bool(text) and sum(c.isupper() for c in text) > 0.8 * max(1, sum(c.isalpha() for c in text)) and len(text) > 6
            ms = int(len(text) / max(cps * (1.4 if shout else 1.0), 1) * 1000)
        elif op == "pause":
            ms = int(step.get("ms", DEFAULT_PAUSE_MS))
        elif op == "backspace":
            ms = int(int(step.get("count", 0)) * backspace_ms)
        else:  # erase (select-all + delete)
            ms = 500
        timed.append({**step, "ms": ms})
    return timed

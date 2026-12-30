"""Deterministic fictional Git state (story sidebar).

Companion ``git_event`` ops mutate a small in-memory model of branches, tags,
HEAD and status badges. Nothing here touches a real repository; the module has
no dependency on git and never spawns a process. Dependencies between ops
(e.g. renaming a branch that does not exist) are validated and reported.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any

OPS = {"init", "branch", "commit", "rename_branch", "delete_branch", "tag", "rename_tag", "move_tag", "merge", "cherry_pick", "set", "connect", "block", "note"}


@dataclass
class GitState:
    default_branch: str = "main"
    head: str = "main"
    remote: str = "origin"
    branches: dict[str, dict[str, Any]] = field(default_factory=dict)
    tags: dict[str, dict[str, Any]] = field(default_factory=dict)
    badge: str | None = None
    badge_level: str = "neutral"  # neutral | ok | warn | error
    release_status: str | None = None
    runner: str | None = None
    log: list[dict[str, Any]] = field(default_factory=list)
    refs_changed: int = 0
    initialised: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "default_branch": self.default_branch,
            "head": self.head,
            "remote": self.remote,
            "branches": copy.deepcopy(self.branches),
            "tags": copy.deepcopy(self.tags),
            "badge": self.badge,
            "badge_level": self.badge_level,
            "release_status": self.release_status,
            "runner": self.runner,
            "log": list(self.log[-12:]),
            "refs_changed": self.refs_changed,
            "initialised": self.initialised,
        }


def _branch(state: GitState, name: str, **fields: Any) -> dict[str, Any]:
    entry = state.branches.setdefault(name, {"ahead": 0, "behind": 0, "protected": False, "commits": [], "status": "active"})
    entry.update({k: v for k, v in fields.items() if v is not None})
    return entry


def apply_ops(state: GitState, ops: list[dict[str, Any]], summary: str | None = None) -> list[str]:
    """Apply ops in order, returning dependency problems (state is still mutated where possible)."""
    problems: list[str] = []
    for op in ops:
        kind = op.get("op")
        if kind not in OPS:
            problems.append(f"unknown git op '{kind}'")
            continue
        if kind == "init":
            state.initialised = True
            state.default_branch = op.get("default_branch", state.default_branch)
            state.head = op.get("head", state.default_branch)
            state.remote = op.get("remote", state.remote)
            for name, spec in (op.get("branches") or {}).items():
                _branch(state, name, **(spec or {}))
            for name, spec in (op.get("tags") or {}).items():
                state.tags[name] = {"target": None, "status": "fixed", **(spec or {})}
            _log(state, op, f"Repository baseline: {state.default_branch}")
        elif kind == "branch":
            name = op["name"]
            base = op.get("from")
            if base and base not in state.branches and base not in state.tags and not str(base).startswith("commit:"):
                problems.append(f"branch '{name}' created from unknown ref '{base}'")
            _branch(state, name, ahead=op.get("ahead", 0), behind=op.get("behind", 0), base=base, owner=op.get("owner"), protected=op.get("protected", False))
            if op.get("checkout", True):
                state.head = name
            _log(state, op, f"Created {name}" + (f" from {base}" if base else ""))
        elif kind == "commit":
            branch = op.get("branch", state.head)
            if branch not in state.branches:
                problems.append(f"commit on unknown branch '{branch}'")
                _branch(state, branch)
            entry = state.branches[branch]
            entry["ahead"] = int(entry.get("ahead", 0)) + int(op.get("count", 1))
            entry.setdefault("commits", []).append(op.get("message", "commit"))
            _log(state, op, f"{branch}: {op.get('message', 'commit')}")
        elif kind == "rename_branch":
            src, dst = op["from"], op["to"]
            if src not in state.branches:
                problems.append(f"rename of unknown branch '{src}'")
                _branch(state, src)
            state.branches[dst] = state.branches.pop(src)
            state.branches[dst]["renamed_from"] = src
            if state.head == src:
                state.head = dst
            state.refs_changed += 1
            _log(state, op, f"Renamed {src} -> {dst}")
        elif kind == "delete_branch":
            name = op["name"]
            if name not in state.branches:
                problems.append(f"delete of unknown branch '{name}'")
            else:
                state.branches[name]["status"] = "deleted"
            state.refs_changed += 1
            _log(state, op, f"Deleted {name}")
        elif kind == "tag":
            name = op["name"]
            state.tags[name] = {"target": op.get("target"), "status": op.get("status", "fixed"), "note": op.get("note")}
            state.refs_changed += 1
            _log(state, op, f"Tag {name}")
        elif kind == "rename_tag":
            src, dst = op["from"], op["to"]
            if src not in state.tags:
                problems.append(f"rename of unknown tag '{src}'")
                state.tags[src] = {"target": None, "status": "fixed"}
            state.tags[dst] = {**state.tags.pop(src), "renamed_from": src, "status": op.get("status", "moved")}
            state.refs_changed += 1
            _log(state, op, f"Tag {src} -> {dst}")
        elif kind == "move_tag":
            name = op["name"]
            if name not in state.tags:
                problems.append(f"move of unknown tag '{name}'")
                state.tags[name] = {"target": None}
            state.tags[name].update({"target": op.get("target"), "status": "moved"})
            state.refs_changed += 1
            _log(state, op, f"Tag {name} moved")
        elif kind == "merge":
            into = op["into"]
            sources = op.get("from") or []
            if isinstance(sources, str):
                sources = [sources]
            for src in sources:
                if src not in state.branches:
                    problems.append(f"merge from unknown branch '{src}'")
                    _branch(state, src)
            if into not in state.branches:
                problems.append(f"merge into unknown branch '{into}'")
                _branch(state, into)
            target = state.branches[into]
            target["ahead"] = int(target.get("ahead", 0)) + 1 + sum(int(state.branches[s].get("ahead", 0)) for s in sources)
            target["merged"] = list(sources)
            target["merge_status"] = op.get("status", "complete")
            target["files_changed"] = op.get("files_changed")
            target["conflicts"] = op.get("conflicts", 0)
            target["verified"] = bool(op.get("verified", False))
            for src in sources:
                state.branches[src]["status"] = "merged"
            _log(state, op, f"Merged {', '.join(sources)} into {into}")
        elif kind == "cherry_pick":
            branch = op.get("branch", state.head)
            if branch not in state.branches:
                problems.append(f"cherry-pick onto unknown branch '{branch}'")
                _branch(state, branch)
            entry = state.branches[branch]
            entry["ahead"] = int(entry.get("ahead", 0)) + 1
            entry.setdefault("commits", []).append(op.get("commit", "cherry-pick"))
            _log(state, op, f"Cherry-picked {op.get('commit', 'commit')} onto {branch}")
        elif kind == "set":
            for key in ("default_branch", "head", "remote", "badge", "badge_level", "release_status", "runner"):
                if key in op:
                    setattr(state, key, op[key])
            for name, spec in (op.get("branches") or {}).items():
                _branch(state, name, **(spec or {}))
            for name, spec in (op.get("tags") or {}).items():
                state.tags.setdefault(name, {"target": None}).update(spec or {})
            if "refs_changed" in op:
                state.refs_changed = int(op["refs_changed"])
            if op.get("message"):
                _log(state, op, str(op["message"]))
        elif kind == "connect":
            state.runner = op.get("runner", "runner")
            _log(state, op, f"{state.runner} connected" + (" (read-only)" if op.get("read_only") else ""))
        elif kind == "block":
            _log(state, op, op.get("message", "Ref update blocked"), level="warn")
            if op.get("badge"):
                state.badge, state.badge_level = op["badge"], op.get("badge_level", "warn")
        elif kind == "note":
            _log(state, op, op.get("message", ""), level=op.get("level", "info"))
    if summary and not ops:
        _log(state, {}, summary)
    return problems


def _log(state: GitState, op: dict[str, Any], message: str, level: str | None = None) -> None:
    state.log.append({"message": message, "level": level or op.get("level", "info")})


def validate_ops(ops: Any) -> list[str]:
    problems: list[str] = []
    if not isinstance(ops, list):
        return ["git ops must be a list"]
    for i, op in enumerate(ops):
        if not isinstance(op, dict) or op.get("op") not in OPS:
            problems.append(f"ops[{i}] must be a mapping with a known 'op' ({sorted(OPS)})")
            continue
        required = {"branch": ("name",), "rename_branch": ("from", "to"), "delete_branch": ("name",), "tag": ("name",), "rename_tag": ("from", "to"), "move_tag": ("name",), "merge": ("into", "from")}.get(op["op"], ())
        for key in required:
            if key not in op:
                problems.append(f"ops[{i}] '{op['op']}' requires '{key}'")
    return problems

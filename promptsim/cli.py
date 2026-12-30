"""Command-line story tools.

Usage::

    python -m promptsim.cli validate [CONTENT_DIR] [--json] [--strict]
    python -m promptsim.cli prepare  STORY.md [--id ID] [--preset natural|fast_preview|dramatic|custom]
                                     [--timing timing.json] [--corrections corrections.json]
                                     [--document FILE ...] [--content-dir DIR] [--json]
    python -m promptsim.cli diff     STORY.md [--id ID] [--content-dir DIR]        # dry run: existing vs regenerated
    python -m promptsim.cli staged   [--content-dir DIR]
    python -m promptsim.cli publish  ID [--replace] [--content-dir DIR]
    python -m promptsim.cli discard  ID [--content-dir DIR]

Exit status is 1 on validation failure (or, with --strict, warnings).
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

from .config import get_settings
from .library import StoryLibrary


def validate(content_dir: Path, as_json: bool = False, strict: bool = False, out=None) -> int:
    out = out or sys.stdout
    library = StoryLibrary(content_dir)
    packages = library.list(include_hidden=True)
    failed = 0
    report = []
    if not packages:
        print(f"No stories found in {content_dir}", file=out)
        return 1
    for package in packages:
        errors = [p for p in package.problems if p.level == "error"]
        warnings = [p for p in package.problems if p.level == "warning"]
        ok = not errors and not (strict and warnings)
        failed += 0 if ok else 1
        report.append({**package.summary(), "ok": ok})
        if as_json:
            continue
        status = "OK " if ok else "FAIL"
        duration = package.timeline.duration_ms / 60000 if package.timeline else 0
        print(f"[{status}] {package.story_id}: {package.meta['title']} (rev {package.meta['revision'] or '-'}, {len(package.events)} events, ~{duration:.1f} min)", file=out)
        for problem in errors + warnings:
            print(f"    {problem}", file=out)
    if as_json:
        json.dump({"content_dir": str(content_dir), "stories": report}, out, indent=2)
        print(file=out)
    else:
        print(f"{len(packages) - failed} valid, {failed} failed.", file=out)
    return 1 if failed else 0


def _load_json(path: str | None) -> dict | None:
    if not path:
        return None
    return json.loads(Path(path).read_text(encoding="utf-8"))


def prepare(args: argparse.Namespace, content_dir: Path, out=None) -> int:
    from .prepare import prepare_story

    out = out or sys.stdout
    prepared = prepare_story(
        Path(args.story),
        content_dir,
        story_id=args.id,
        preset=args.preset,
        custom_timing=_load_json(args.timing),
        corrections=_load_json(args.corrections),
        documents=[Path(d) for d in (args.document or [])],
    )
    report = prepared.report
    if args.json:
        json.dump(report.to_dict(), out, indent=2, ensure_ascii=False)
        print(file=out)
        return 0 if report.valid else 1
    print(f"Prepared '{prepared.story_id}' -> {prepared.staging_dir}", file=out)
    print(f"  Title: {report.title}  Revision: {report.revision or '-'}  Preset: {report.preset}", file=out)
    print("  Recognised: " + ", ".join(f"{k} {v}" for k, v in sorted(report.counts.items())), file=out)
    for speaker_id, entry in report.speakers.items():
        print(f"  Speaker {entry['name']} ({speaker_id}): {entry['messages']} messages, labels {entry['labels']}", file=out)
    if report.unknown_speakers:
        print(f"  Unknown speaker labels ({len(report.unknown_speakers)}):", file=out)
        for item in report.unknown_speakers:
            print(f"    line {item['line']}: '{item['label']}' -> {item['text'][:60]}", file=out)
    if report.uncertain:
        print(f"  Needs review ({len(report.uncertain)}):", file=out)
        for item in report.uncertain:
            print(f"    line {item['line']} [{item['kind']}]: {item['reason']}", file=out)
    if report.orphaned_overrides:
        print(f"  Orphaned overrides ({len(report.orphaned_overrides)}):", file=out)
        for item in report.orphaned_overrides:
            print(f"    {json.dumps(item['rule'].get('match'))}: {item['reason']}", file=out)
    if report.preserved_overrides:
        print(f"  Preserved overrides: {report.preserved_overrides}", file=out)
    if report.missing_assets:
        print(f"  Missing assets: {report.missing_assets}", file=out)
    for problem in prepared.problems:
        print(f"  {problem}", file=out)
    print(f"  Validation: {'PASS' if report.valid else 'FAIL'}", file=out)
    return 0 if report.valid else 1


def diff(args: argparse.Namespace, content_dir: Path, out=None) -> int:
    from .metadata import find_companion, load_companion
    from .prepare import diff_companions, prepare_story

    out = out or sys.stdout
    story = Path(args.story)
    story_id = args.id or story.stem
    existing_path = None
    for candidate in (content_dir / "_staging" / story_id / f"{story_id}.playback.yaml", find_companion(content_dir / f"{story_id}.md"), find_companion(story)):
        if candidate and Path(candidate).is_file():
            existing_path = Path(candidate)
            break
    if existing_path is None:
        print("No existing companion found; everything would be new.", file=out)
        existing = {}
    else:
        loaded = load_companion(existing_path)
        existing = {"story": loaded.story, "sections": loaded.sections, "speakers": loaded.speakers, "timing": loaded.timing, "documents": loaded.documents, "events": loaded.events}
    with tempfile.TemporaryDirectory() as tmp:
        prepared = prepare_story(story, Path(tmp), story_id=story_id, preset=args.preset, existing_companion=existing_path)
    result = diff_companions(existing, prepared.companion)
    result["orphaned_overrides"] = prepared.report.orphaned_overrides
    if args.json:
        json.dump(result, out, indent=2, ensure_ascii=False, default=str)
        print(file=out)
        return 0
    print(f"Dry run for '{story_id}' against {existing_path or 'nothing'}:", file=out)
    print(f"  unchanged rules: {result['unchanged']}", file=out)
    print(f"  added rules:     {len(result['added'])}", file=out)
    for rule in result["added"]:
        print(f"    + {json.dumps(rule.get('match'))} {rule.get('note', '')}", file=out)
    print(f"  removed rules:   {len(result['removed'])}", file=out)
    for rule in result["removed"]:
        print(f"    - {json.dumps(rule.get('match'))}", file=out)
    print(f"  changed rules:   {len(result['changed'])}", file=out)
    for change in result["changed"]:
        print(f"    ~ {json.dumps(change['match'])}", file=out)
    for section in result["top_level"]:
        print(f"  {section}: changed", file=out)
    for item in result["orphaned_overrides"]:
        print(f"  ORPHAN {json.dumps(item['rule'].get('match'))}: {item['reason']}", file=out)
    return 0


def staged(args: argparse.Namespace, content_dir: Path, out=None) -> int:
    from .prepare import list_staged

    out = out or sys.stdout
    items = list_staged(content_dir)
    if args.json:
        json.dump(items, out, indent=2)
        print(file=out)
        return 0
    if not items:
        print("No staged stories.", file=out)
        return 0
    for item in items:
        print(f"[{'OK ' if item['valid'] else 'FAIL'}] {item['id']}: {item['title']} (rev {item['revision'] or '-'}, preset {item['preset']}, {item['uncertain']} to review, {item['errors']} errors)", file=out)
    return 0


def publish(args: argparse.Namespace, content_dir: Path, out=None) -> int:
    from .prepare import publish_story

    out = out or sys.stdout
    try:
        result = publish_story(content_dir, args.id, replace=args.replace)
    except (FileNotFoundError, FileExistsError, ValueError) as exc:
        print(f"Publish failed: {exc}", file=out)
        return 1
    print(f"Published '{result['id']}' ({'replaced' if result['replaced'] else 'new'}): {', '.join(result['copied'])}", file=out)
    return 0 if result["valid"] else 1


def discard(args: argparse.Namespace, content_dir: Path, out=None) -> int:
    from .prepare import discard_staged

    out = out or sys.stdout
    if discard_staged(content_dir, args.id):
        print(f"Discarded staged '{args.id}'.", file=out)
        return 0
    print(f"No staged story '{args.id}'.", file=out)
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="promptsim", description="Story tools for The Prompt That Ate the Project.")
    sub = parser.add_subparsers(dest="command", required=True)

    v = sub.add_parser("validate", help="Validate story packages in a content directory.")
    v.add_argument("content_dir", nargs="?", default=None, help="Directory containing story Markdown (default: configured content dir).")
    v.add_argument("--json", action="store_true", help="Emit a JSON report.")
    v.add_argument("--strict", action="store_true", help="Treat warnings as failures.")

    p = sub.add_parser("prepare", help="Prepare a Markdown dialogue into a staged, validated package.")
    p.add_argument("story", help="Path to the Markdown dialogue.")
    p.add_argument("--id", default=None, help="Story id (default: filename stem).")
    p.add_argument("--preset", default=None, choices=["natural", "fast_preview", "dramatic", "custom"], help="Timing preset (default: keep the existing companion's preset, else natural).")
    p.add_argument("--timing", default=None, help="JSON file with custom timing overrides.")
    p.add_argument("--corrections", default=None, help="JSON file with speaker/event corrections.")
    p.add_argument("--document", action="append", help="Supporting document to include (repeatable).")
    p.add_argument("--content-dir", default=None)
    p.add_argument("--json", action="store_true")

    d = sub.add_parser("diff", help="Dry-run diff between the existing companion and a regenerated one.")
    d.add_argument("story")
    d.add_argument("--id", default=None)
    d.add_argument("--preset", default=None, choices=["natural", "fast_preview", "dramatic", "custom"])
    d.add_argument("--content-dir", default=None)
    d.add_argument("--json", action="store_true")

    s = sub.add_parser("staged", help="List staged stories.")
    s.add_argument("--content-dir", default=None)
    s.add_argument("--json", action="store_true")

    pub = sub.add_parser("publish", help="Publish a staged story into the content directory.")
    pub.add_argument("id")
    pub.add_argument("--replace", action="store_true", help="Replace an already published story with the same id or document revision.")
    pub.add_argument("--content-dir", default=None)

    disc = sub.add_parser("discard", help="Delete a staged story.")
    disc.add_argument("id")
    disc.add_argument("--content-dir", default=None)

    args = parser.parse_args(argv)
    if args.command == "validate":
        content_dir = Path(args.content_dir).resolve() if args.content_dir else get_settings().content_dir
        return validate(content_dir, as_json=args.json, strict=args.strict)
    content_dir = Path(args.content_dir).resolve() if getattr(args, "content_dir", None) else get_settings().content_dir
    return {"prepare": prepare, "diff": diff, "staged": staged, "publish": publish, "discard": discard}[args.command](args, content_dir)


if __name__ == "__main__":
    sys.exit(main())

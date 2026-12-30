from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from promptsim.cli import main as cli_main
from promptsim.config import Settings
from promptsim.library import StoryLibrary
from promptsim.main import create_app
from promptsim.prepare import diff_companions, discard_staged, list_staged, prepare_story, publish_story, staging_root

UNKNOWN_SPEAKER_STORY = """# UNKNOWN
## Mapping test
**Document:** PRJ-TST-0003 | **Revision:** 2 | **Status:** DRAFT

### ACT I: HELLO
*Monday, 09:00.*

**Me:** Who is this?

**The Oracle:** I see all branches.

**Primary Agent:** Noted.
"""


def write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# prepare / stage / publish
# ---------------------------------------------------------------------------


def test_prepare_writes_a_staged_package_without_touching_the_source(tmp_path, directive_text):
    content = tmp_path / "content"
    content.mkdir()
    source = write(tmp_path / "incoming" / "my story.md" if False else tmp_path / "my-story.md", directive_text)
    before = source.read_bytes()
    prepared = prepare_story(source, content, preset="fast_preview")
    assert source.read_bytes() == before
    stage = staging_root(content) / "my-story"
    assert (stage / "my-story.md").read_text(encoding="utf-8") == directive_text
    assert (stage / "my-story.playback.yaml").is_file() and (stage / "preparation-report.json").is_file()
    assert prepared.valid and prepared.report.valid
    assert prepared.report.counts["message"] == 11 and prepared.report.counts["model_card"] == 1 and prepared.report.counts["git_event"] == 2
    assert prepared.companion["story"]["preset"] == "fast_preview" and prepared.companion["timing"]["type_cap_ms"] == 3000
    # Directive proposals are made explicit and keyed by stable id.
    compose_rules = [r for r in prepared.companion["events"] if "compose" in r.get("set", {})]
    assert compose_rules and all(set(r["match"]) == {"id"} for r in compose_rules)
    assert [u["kind"] for u in prepared.report.uncertain].count("git_event") == 2
    # Staged stories are not discovered by the library until published.
    assert StoryLibrary(content).list() == []
    assert [s["id"] for s in list_staged(content)] == ["my-story"]


def test_unknown_speaker_is_reported_and_can_be_mapped(tmp_path):
    content = tmp_path / "content"
    content.mkdir()
    source = write(tmp_path / "oracle.md", UNKNOWN_SPEAKER_STORY)
    prepared = prepare_story(source, content)
    assert prepared.report.unknown_speakers == [{"label": "The Oracle", "line": 10, "eid": prepared.report.unknown_speakers[0]["eid"], "text": "**The Oracle:** I see all branches."}]
    assert any("Unrecognised speaker label 'The Oracle'" in p["message"] for p in prepared.report.problems)
    # Map to an existing speaker.
    mapped = prepare_story(source, content, corrections={"speakers": {"The Oracle": "architect"}})
    assert mapped.report.unknown_speakers == []
    oracle = next(e for e in mapped.events if "I see all branches" in e.text)
    assert oracle.kind == "message" and oracle.speaker == "architect"
    assert "The Oracle" in mapped.companion["speakers"]["architect"]["aliases"]
    # Or introduce a new speaker.
    fresh = prepare_story(source, content, corrections={"speakers": {"The Oracle": {"id": "oracle", "name": "Oracle", "role": "specialist", "color": "teal"}}})
    oracle = next(e for e in fresh.events if "I see all branches" in e.text)
    assert oracle.speaker == "oracle" and fresh.companion["speakers"]["oracle"]["aliases"] == ["The Oracle"]


def test_event_kind_correction_and_override_preservation(tmp_path, directive_text):
    content = tmp_path / "content"
    content.mkdir()
    source = write(tmp_path / "story.md", directive_text)
    first = prepare_story(source, content)
    target = next(e for e in first.events if e.kind == "message" and e.text == "Begin the work.")
    corrected = prepare_story(source, content, corrections={"events": {target.eid: {"hold_ms": 4321, "kind": "narration"}}})
    rule = next(r for r in corrected.companion["events"] if r["match"] == {"id": target.eid})
    assert rule["set"]["hold_ms"] == 4321 and rule["set"]["kind"] == "narration" and rule["note"] == "manual correction"
    assert next(e for e in corrected.events if e.text == "Begin the work.").kind == "narration"
    # Re-preparing without corrections preserves the manual override (same anchor).
    again = prepare_story(source, content)
    assert again.report.preserved_overrides == len(corrected.companion["events"])
    assert next(r for r in again.companion["events"] if r["match"] == {"id": target.eid})["set"]["hold_ms"] == 4321
    # Editing that line orphans the override instead of silently dropping it.
    edited = write(tmp_path / "story.md", directive_text.replace("Begin the work.", "Begin the work now."))
    orphaned = prepare_story(edited, content)
    assert [o["rule"]["match"] for o in orphaned.report.orphaned_overrides] == [{"id": target.eid}]
    assert orphaned.report.orphaned_overrides[0]["reason"] == "no matching event"
    assert not any(r["match"] == {"id": target.eid} for r in orphaned.companion["events"])


def test_diff_reports_added_removed_and_changed_rules():
    existing = {"events": [{"match": {"id": "a"}, "set": {"think_ms": 1}}, {"match": {"id": "b"}, "set": {"hold_ms": 2}}], "story": {"title": "x"}}
    regenerated = {"events": [{"match": {"id": "a"}, "set": {"think_ms": 5}}, {"match": {"id": "c"}, "set": {}}], "story": {"title": "y"}}
    result = diff_companions(existing, regenerated)
    assert [r["match"] for r in result["added"]] == [{"id": "c"}]
    assert [r["match"] for r in result["removed"]] == [{"id": "b"}]
    assert [c["match"] for c in result["changed"]] == [{"id": "a"}] and result["unchanged"] == 0
    assert set(result["top_level"]) == {"story"}


def test_publish_discovery_duplicates_and_replace(tmp_path, directive_text):
    content = tmp_path / "content"
    content.mkdir()
    source = write(tmp_path / "pub.md", directive_text)
    prepare_story(source, content)
    result = publish_story(content, "pub")
    assert result["copied"] == ["pub.md", "pub.playback.yaml"] and result["replaced"] is False and result["valid"]
    library = StoryLibrary(content)
    assert [p.story_id for p in library.list()] == ["pub"]
    assert library.get("pub").meta["revision"] == "1"
    # Same document+revision under another id is a duplicate revision.
    prepare_story(source, content, story_id="pub-copy")
    with pytest.raises(FileExistsError, match="Already published as pub"):
        publish_story(content, "pub-copy")
    assert [p.story_id for p in StoryLibrary(content).list()] == ["pub"]
    # Replacing is explicit.
    prepare_story(source, content, preset="dramatic")
    replaced = publish_story(content, "pub", replace=True)
    assert replaced["replaced"] is True
    assert StoryLibrary(content).get("pub").companion.story["preset"] == "dramatic"
    assert discard_staged(content, "pub-copy") and not discard_staged(content, "pub-copy")
    with pytest.raises(FileNotFoundError):
        publish_story(content, "pub-copy")


def test_malformed_story_is_isolated_and_cannot_be_published(tmp_path, directive_text):
    content = tmp_path / "content"
    content.mkdir()
    write(content / "good.md", directive_text)
    broken = write(tmp_path / "broken.md", "# Broken\n\nNo speakers at all.\n")
    prepared = prepare_story(broken, content)
    assert not prepared.valid and any("No dialogue messages" in p["message"] for p in prepared.report.problems)
    with pytest.raises(ValueError, match="validation errors"):
        publish_story(content, "broken")
    assert [p.story_id for p in StoryLibrary(content).list()] == ["good"]
    assert StoryLibrary(content).get("good").valid


def test_invalid_story_id_and_preset_are_rejected(tmp_path, directive_text):
    content = tmp_path / "content"
    content.mkdir()
    source = write(tmp_path / "x.md", directive_text)
    with pytest.raises(ValueError, match="Story id"):
        prepare_story(source, content, story_id="../escape")
    with pytest.raises(ValueError, match="Unknown preset"):
        prepare_story(source, content, preset="hyperspeed")


def test_rev20_prepares_cleanly_with_recognised_structure(tmp_path, repo_content_dir):
    content = tmp_path / "content"
    content.mkdir()
    prepared = prepare_story(repo_content_dir / "REV20.md", content, story_id="atlas20")
    counts = prepared.report.counts
    assert counts == {"narration": 5, "section": 13, "message": 183, "planning_log": 20, "annotation": 11, "telemetry": 6, "git_event": 10, "visual_cue": 2, "model_card": 1, "model_card_close": 1, "system": 1, "report": 3}
    assert prepared.report.unknown_speakers == [] and prepared.valid
    assert {u["kind"] for u in prepared.report.uncertain} == {"compose", "git_event", "visual_cue"}
    assert prepared.companion["story"]["deliverables"] == ["Report mapping patch", "CSV export", "Integration evidence", "Release archive", "SHA-256 manifest", "Deployment handover"]
    assert prepared.companion["sections"]["FINAL MEDIEVAL STATUS REPORT"]["kind"] == "report"
    assert publish_story(content, "atlas20")["valid"]


# ---------------------------------------------------------------------------
# CLI and HTTP API
# ---------------------------------------------------------------------------


def test_cli_prepare_diff_publish_round_trip(tmp_path, directive_text, capsys):
    content = tmp_path / "content"
    content.mkdir()
    source = write(tmp_path / "cli.md", directive_text)
    assert cli_main(["prepare", str(source), "--content-dir", str(content), "--preset", "fast_preview"]) == 0
    out = capsys.readouterr().out
    assert "Prepared 'cli'" in out and "Validation: PASS" in out and "Needs review" in out
    assert cli_main(["staged", "--content-dir", str(content)]) == 0 and "[OK ] cli" in capsys.readouterr().out
    assert cli_main(["diff", str(source), "--content-dir", str(content), "--preset", "fast_preview"]) == 0
    assert "added rules:     0" in capsys.readouterr().out
    assert cli_main(["publish", "cli", "--content-dir", str(content)]) == 0
    assert "Published 'cli' (new)" in capsys.readouterr().out
    assert cli_main(["publish", "cli", "--content-dir", str(content)]) == 1
    assert "Already published" in capsys.readouterr().out
    assert cli_main(["publish", "cli", "--replace", "--content-dir", str(content)]) == 0
    capsys.readouterr()
    assert cli_main(["validate", str(content)]) == 0
    assert cli_main(["discard", "cli", "--content-dir", str(content)]) == 0
    capsys.readouterr()
    assert cli_main(["prepare", str(write(tmp_path / "bad.md", "# nothing\n")), "--content-dir", str(content), "--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["valid"] is False


def test_api_prepare_review_publish_flow(tmp_path, directive_text):
    content = tmp_path / "content"
    content.mkdir()
    client = TestClient(create_app(Settings(content_dir=content, documents_subdir="documents", host="127.0.0.1", port=0)))
    response = client.post("/api/prepare", json={"filename": "Upload Me.md", "text": UNKNOWN_SPEAKER_STORY, "id": "upload", "preset": "natural"})
    assert response.status_code == 200 and response.json()["valid"]
    detail = client.get("/api/staging/upload").json()
    assert detail["report"]["unknown_speakers"][0]["label"] == "The Oracle"
    assert any(e["kind"] == "narration" and e["label"] == "The Oracle" for e in detail["events"])
    assert "**The Oracle:**" in detail["source"] and detail["published"] is False
    response = client.post("/api/staging/upload/prepare", json={"corrections": {"speakers": {"The Oracle": "architect"}}, "preset": "dramatic"})
    assert response.status_code == 200 and response.json()["report"]["unknown_speakers"] == []
    timeline = client.get("/api/staging/upload/timeline").json()
    assert timeline["story"]["staged"] is True and any(e["speaker"] == "architect" for e in timeline["events"])
    assert client.get("/api/staging/upload/diff").json()["published"] is False
    assert client.post("/api/staging/upload/publish", json={}).status_code == 200
    assert [s["id"] for s in client.get("/api/stories").json()["stories"]] == ["upload"]
    assert client.post("/api/staging/upload/publish", json={}).status_code == 409
    assert client.post("/api/staging/upload/publish", json={"replace": True}).status_code == 200
    assert client.get("/api/staging/upload/diff").json()["published"] is True
    assert client.delete("/api/staging/upload").status_code == 200
    assert client.get("/api/staging/upload").status_code == 404
    assert client.post("/api/prepare", json={"filename": "x.md", "text": "# x", "id": "../evil"}).status_code == 400
    assert client.post("/api/prepare", json={"filename": "x.md", "text": "# x", "preset": "warp"}).status_code == 400
    assert client.get("/api/staging/..%2Fsecret").status_code == 404
    broken = client.post("/api/prepare", json={"filename": "broken.md", "text": "# nothing here\n"}).json()
    assert broken["valid"] is False
    assert client.post("/api/staging/broken/publish", json={}).status_code == 422
    assert client.get("/api/staging/broken/timeline").status_code == 422
    assert client.get("/static/fonts/UnifrakturCook-Bold.ttf").status_code == 200
    assert "SIL Open Font License" in client.get("/static/fonts/OFL.txt").text


def test_companion_yaml_generated_by_prepare_is_valid_companion(tmp_path, directive_text):
    content = tmp_path / "content"
    content.mkdir()
    prepared = prepare_story(write(tmp_path / "y.md", directive_text), content)
    data = yaml.safe_load(prepared.companion_path.read_text(encoding="utf-8"))
    assert set(data) >= {"story", "sections", "events"}
    assert all("match" in rule for rule in data["events"])

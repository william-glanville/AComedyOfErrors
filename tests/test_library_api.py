from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from promptsim.cli import main as cli_main
from promptsim.config import Settings
from promptsim.library import StoryLibrary, load_story_package
from promptsim.main import create_app


def make_client(content_dir: Path) -> TestClient:
    settings = Settings(content_dir=content_dir, documents_subdir="documents", host="127.0.0.1", port=0)
    return TestClient(create_app(settings))


# ---------------------------------------------------------------------------
# Discovery and validation
# ---------------------------------------------------------------------------


def test_discovery_finds_only_top_level_markdown(content_dir):
    (content_dir / "notes.txt").write_text("not a story", encoding="utf-8")
    (content_dir / "documents" / "nested.md").write_text("# nested", encoding="utf-8")
    library = StoryLibrary(content_dir)
    assert [p.story_id for p in library.list()] == ["sample"]


def test_invalid_story_does_not_block_valid_ones(content_dir):
    (content_dir / "broken.md").write_text("# Broken\n\nNo speakers here at all.\n", encoding="utf-8")
    (content_dir / "sample.playback.yaml").write_text("story:\n  title: Good\n", encoding="utf-8")
    (content_dir / "bad-companion.md").write_text("### ACT I\n\n**Me:** Hi.\n", encoding="utf-8")
    (content_dir / "bad-companion.playback.yaml").write_text("events:\n  - match: {speaker: Nobody}\n    set: {think_ms: 1}\n", encoding="utf-8")
    library = StoryLibrary(content_dir)
    packages = {p.story_id: p for p in library.list()}
    assert packages["sample"].valid and packages["sample"].timeline is not None
    assert not packages["broken"].valid and packages["broken"].timeline is None
    assert not packages["bad-companion"].valid
    assert any("matched no event" in p.message for p in packages["bad-companion"].problems)
    client = make_client(content_dir)
    listing = client.get("/api/stories").json()["stories"]
    assert {s["id"]: s["valid"] for s in listing} == {"sample": True, "broken": False, "bad-companion": False}
    assert client.get("/api/stories/sample").status_code == 200
    assert client.get("/api/stories/broken").status_code == 422


def test_ordering_hidden_and_metadata_overrides(content_dir):
    (content_dir / "zeta.md").write_text("### ACT I\n\n**Me:** Z.\n", encoding="utf-8")
    (content_dir / "zeta.playback.json").write_text(json.dumps({"story": {"order": 1, "title": "Zeta First"}}), encoding="utf-8")
    (content_dir / "hidden.md").write_text("### ACT I\n\n**Me:** H.\n", encoding="utf-8")
    (content_dir / "hidden.playback.json").write_text(json.dumps({"story": {"hidden": True}}), encoding="utf-8")
    library = StoryLibrary(content_dir)
    assert [p.story_id for p in library.list()] == ["zeta", "sample"]
    assert [p.story_id for p in library.list(include_hidden=True)] == ["zeta", "hidden", "sample"]
    assert library.get("zeta").meta["title"] == "Zeta First"
    assert library.get("sample").meta["revision"] == "3"


def test_referenced_document_must_exist(content_dir):
    (content_dir / "sample.playback.yaml").write_text("documents:\n  - filename: missing.md\n    path: documents/missing.md\n", encoding="utf-8")
    package = load_story_package(content_dir / "sample.md", content_dir, content_dir / "documents")
    assert any("does not exist" in p.message for p in package.errors)


def test_document_path_cannot_escape_content_dir(content_dir, tmp_path):
    outside = tmp_path / "secret.md"
    outside.write_text("secret", encoding="utf-8")
    (content_dir / "sample.playback.yaml").write_text("documents:\n  - filename: secret.md\n    path: ../secret.md\n", encoding="utf-8")
    package = load_story_package(content_dir / "sample.md", content_dir, content_dir / "documents")
    assert any("relative path inside" in p.message or "escapes" in p.message for p in package.errors)
    library = StoryLibrary(content_dir)
    assert library.document_path("sample", "secret.md") is None


def test_library_refreshes_when_files_change(content_dir):
    library = StoryLibrary(content_dir)
    assert len(library.list()) == 1
    (content_dir / "another.md").write_text("### ACT I\n\n**Me:** New.\n", encoding="utf-8")
    assert {p.story_id for p in library.list()} == {"sample", "another"}


# ---------------------------------------------------------------------------
# HTTP API
# ---------------------------------------------------------------------------


def test_api_health_index_and_static(content_dir):
    client = make_client(content_dir)
    health = client.get("/api/health")
    assert health.status_code == 200 and health.json()["simulated"] is True
    index = client.get("/")
    assert index.status_code == 200 and "THE PROMPT THAT ATE THE PROJECT" in index.text
    assert client.get("/static/js/engine.js").status_code == 200
    assert client.get("/static/css/app.css").status_code == 200


def test_api_story_payload_shape(repo_content_dir):
    client = make_client(repo_content_dir)
    body = client.get("/api/stories/REV14").json()
    assert body["story"]["id"] == "REV14" and body["story"]["event_count"] == len(body["events"])
    assert body["story"]["duration_ms"] == body["events"][-1]["timing"]["end"]
    assert {s["id"] for s in body["speakers"]} >= {"developer", "primary", "delegate", "squire", "platform"}
    event = body["events"][0]
    assert set(event) >= {"id", "index", "kind", "speaker", "text", "timing", "state", "flags", "payload"}
    assert set(event["timing"]) >= {"start", "think_start", "prepare_start", "type_start", "complete_at", "end"}
    assert set(event["state"]) >= {"story_time", "tokens_total", "credits_remaining", "deadline_remaining_minutes", "deliverables", "blockers"}
    assert body["initial_state"]["credits_limit"] == 8000
    assert client.get("/api/stories/REV14/validate").json()["valid"] is True


def test_api_unknown_and_unsafe_story_ids(repo_content_dir):
    client = make_client(repo_content_dir)
    assert client.get("/api/stories/does-not-exist").status_code == 404
    assert client.get("/api/stories/..%2Fpyproject").status_code == 404
    assert client.get("/api/stories/REV14%00").status_code in (404, 422)
    assert client.get("/api/stories/REV14/documents/..%2F..%2Fpyproject.toml").status_code == 404
    assert client.get("/api/stories/REV14/documents/%2e%2e%5c%2e%2e%5cpyproject.toml").status_code == 404
    assert client.get("/api/stories/REV14/documents/REV14.md").status_code == 404  # not a declared document
    assert client.get("/api/stories/REV14/documents/nope.md").status_code == 404


def test_api_declared_document_downloads(repo_content_dir):
    client = make_client(repo_content_dir)
    response = client.get("/api/stories/REV14/documents/PRJ-ATL-QA-BMK-0071-REV00.md")
    assert response.status_code == 200
    assert "0/5 passed" in response.text
    assert response.headers["content-type"].startswith("text/markdown")
    listing = client.get("/api/stories/REV14").json()["story"]["documents"]
    assert listing[0]["filename"] == "PRJ-ATL-QA-BMK-0071-REV00.md" and listing[0]["exists"] is True


def test_real_content_directory_is_fully_valid(repo_library):
    packages = repo_library.list(include_hidden=True)
    assert {p.story_id for p in packages} == {"REV12", "REV13", "REV14", "REV19", "REV20"}
    for package in packages:
        assert package.valid, [str(p) for p in package.problems]
        assert package.timeline.duration_ms > 5 * 60 * 1000


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_cli_validate_reports_and_exit_codes(content_dir, capsys):
    assert cli_main(["validate", str(content_dir)]) == 0
    out = capsys.readouterr().out
    assert "[OK ] sample" in out and "1 valid, 0 failed" in out
    (content_dir / "broken.md").write_text("# Broken\n\nNothing.\n", encoding="utf-8")
    assert cli_main(["validate", str(content_dir)]) == 1
    out = capsys.readouterr().out
    assert "[FAIL] broken" in out and "No dialogue messages" in out
    assert cli_main(["validate", str(content_dir), "--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert {s["id"]: s["ok"] for s in report["stories"]} == {"sample": True, "broken": False}


def test_cli_validate_empty_directory(tmp_path, capsys):
    assert cli_main(["validate", str(tmp_path)]) == 1
    assert "No stories found" in capsys.readouterr().out


@pytest.mark.parametrize("story_id", ["REV12", "REV13", "REV14", "REV19", "REV20"])
def test_cli_validate_real_stories(repo_content_dir, story_id, capsys):
    assert cli_main(["validate", str(repo_content_dir), "--strict"]) == 0
    assert f"[OK ] {story_id}" in capsys.readouterr().out

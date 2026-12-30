"""FastAPI application: static frontend plus a small read-only JSON API."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__
from .config import STATIC_DIR, Settings, get_settings
from .library import STORY_ID_RE, StoryLibrary


class PrepareRequest(BaseModel):
    filename: str = Field(..., max_length=200)
    text: str = Field(..., max_length=2_000_000)
    id: str | None = Field(default=None, max_length=100)
    preset: str = "natural"
    corrections: dict | None = None
    timing: dict | None = None


class ReprepareRequest(BaseModel):
    preset: str | None = None
    corrections: dict | None = None
    timing: dict | None = None


class PublishRequest(BaseModel):
    replace: bool = False


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    library = StoryLibrary(settings.content_dir, settings.documents_subdir)

    app = FastAPI(title="The Prompt That Ate the Project", version=__version__, docs_url=None, redoc_url=None)
    app.state.settings = settings
    app.state.library = library

    @app.get("/api/health")
    def health() -> dict:
        return {"status": "ok", "version": __version__, "content_dir": str(settings.content_dir), "simulated": True}

    @app.get("/api/stories")
    def list_stories() -> dict:
        packages = library.list()
        return {"stories": [p.summary() for p in packages], "content_dir": str(settings.content_dir)}

    @app.get("/api/stories/{story_id}")
    def get_story(story_id: str) -> JSONResponse:
        package = library.get(story_id)
        if package is None:
            raise HTTPException(status_code=404, detail="Story not found.")
        if package.timeline is None:
            return JSONResponse(status_code=422, content={"detail": "Story is invalid.", "story": package.summary()})
        body = package.timeline.to_dict()
        body["story"].update({k: v for k, v in package.meta.items() if k not in body["story"]})
        body["problems"] = [p.to_dict() for p in package.problems]
        return JSONResponse(content=body)

    @app.get("/api/stories/{story_id}/validate")
    def validate_story(story_id: str) -> dict:
        package = library.get(story_id)
        if package is None:
            raise HTTPException(status_code=404, detail="Story not found.")
        return package.summary()

    @app.get("/api/stories/{story_id}/documents/{filename}")
    def get_document(story_id: str, filename: str) -> FileResponse:
        path = library.document_path(story_id, filename)
        if path is None:
            raise HTTPException(status_code=404, detail="Document not found.")
        return FileResponse(path, media_type="text/markdown; charset=utf-8", filename=path.name)

    # ------------------------------------------------------------------ authoring
    from . import prepare as prep

    def _staged_or_404(story_id: str):
        package = prep.load_staged(settings.content_dir, story_id)
        if package is None:
            raise HTTPException(status_code=404, detail="No staged story with that id.")
        return package

    def _staged_detail(story_id: str) -> dict:
        package = _staged_or_404(story_id)
        stage_dir = prep.staging_root(settings.content_dir) / story_id
        report_path = stage_dir / "preparation-report.json"
        report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.is_file() else {}
        companion_path = package.companion.path
        companion_text = companion_path.read_text(encoding="utf-8") if companion_path and companion_path.is_file() else ""
        events = []
        for raw in package.events:
            events.append({
                "eid": raw.eid,
                "kind": raw.kind,
                "speaker": raw.speaker,
                "label": raw.label,
                "title": raw.title,
                "line": raw.line,
                "section": raw.section,
                "text": raw.text[:400],
                "flags": raw.flags,
                "directive": raw.extra.get("directive"),
                "overrides": {k: v for k, v in (raw.extra.get("overrides") or {}).items() if k in ("compose", "narrative_think_s", "thinking_label", "kind")},
                "inserted": bool(raw.extra.get("inserted")),
            })
        return {
            "id": story_id,
            "summary": package.summary(),
            "report": report,
            "events": events,
            "speakers": [s.to_dict() for s in package.registry.all()],
            "source": package.path.read_text(encoding="utf-8"),
            "companion": companion_text,
            "presets": sorted(prep.PRESETS) + ["custom"],
            "published": library.get(story_id) is not None,
        }

    @app.post("/api/prepare")
    def api_prepare(body: PrepareRequest) -> dict:
        stem = Path(body.filename).stem
        story_id = body.id or stem
        if not STORY_ID_RE.match(story_id or ""):
            raise HTTPException(status_code=400, detail="Story id may only contain letters, digits, '.', '_' and '-'.")
        if body.preset not in prep.PRESETS and body.preset != "custom":
            raise HTTPException(status_code=400, detail="Unknown timing preset.")
        stage_dir = prep.staging_root(settings.content_dir) / story_id
        stage_dir.mkdir(parents=True, exist_ok=True)
        source = stage_dir / f"{story_id}.md"
        source.write_text(body.text, encoding="utf-8")
        try:
            prepared = prep.prepare_story(source, settings.content_dir, story_id=story_id, preset=body.preset, custom_timing=body.timing, corrections=body.corrections)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"id": prepared.story_id, "valid": prepared.valid, "report": prepared.report.to_dict()}

    @app.get("/api/staging")
    def api_staging() -> dict:
        return {"staged": prep.list_staged(settings.content_dir)}

    @app.get("/api/staging/{story_id}")
    def api_staged(story_id: str) -> dict:
        if not STORY_ID_RE.match(story_id or ""):
            raise HTTPException(status_code=404, detail="No staged story with that id.")
        return _staged_detail(story_id)

    @app.post("/api/staging/{story_id}/prepare")
    def api_reprepare(story_id: str, body: ReprepareRequest) -> dict:
        package = _staged_or_404(story_id)
        preset = body.preset or str((package.companion.story or {}).get("preset") or "natural")
        if preset not in prep.PRESETS and preset != "custom":
            raise HTTPException(status_code=400, detail="Unknown timing preset.")
        prepared = prep.prepare_story(package.path, settings.content_dir, story_id=story_id, preset=preset, custom_timing=body.timing, corrections=body.corrections)
        return {"id": prepared.story_id, "valid": prepared.valid, "report": prepared.report.to_dict()}

    @app.get("/api/staging/{story_id}/timeline")
    def api_staged_timeline(story_id: str) -> JSONResponse:
        package = _staged_or_404(story_id)
        if package.timeline is None:
            return JSONResponse(status_code=422, content={"detail": "Staged story is invalid.", "story": package.summary()})
        body = package.timeline.to_dict()
        body["story"].update({k: v for k, v in package.meta.items() if k not in body["story"]})
        body["story"]["staged"] = True
        body["problems"] = [p.to_dict() for p in package.problems]
        return JSONResponse(content=body)

    @app.get("/api/staging/{story_id}/diff")
    def api_staged_diff(story_id: str) -> dict:
        package = _staged_or_404(story_id)
        published = library.get(story_id)
        existing = {}
        if published is not None:
            c = published.companion
            existing = {"story": c.story, "sections": c.sections, "speakers": c.speakers, "timing": c.timing, "documents": c.documents, "events": c.events}
        c = package.companion
        staged = {"story": c.story, "sections": c.sections, "speakers": c.speakers, "timing": c.timing, "documents": c.documents, "events": c.events}
        return {"id": story_id, "published": published is not None, **prep.diff_companions(existing, staged)}

    @app.post("/api/staging/{story_id}/publish")
    def api_publish(story_id: str, body: PublishRequest) -> dict:
        _staged_or_404(story_id)
        try:
            result = prep.publish_story(settings.content_dir, story_id, replace=body.replace)
        except FileExistsError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        library.refresh(force=True)
        return result

    @app.delete("/api/staging/{story_id}")
    def api_discard(story_id: str) -> dict:
        if not prep.discard_staged(settings.content_dir, story_id):
            raise HTTPException(status_code=404, detail="No staged story with that id.")
        return {"id": story_id, "discarded": True}

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app


app = create_app()


def run() -> None:
    import uvicorn

    settings = get_settings()
    uvicorn.run("promptsim.main:app", host=settings.host, port=settings.port, reload=False)


if __name__ == "__main__":
    run()


__all__ = ["app", "create_app", "run", "Path"]

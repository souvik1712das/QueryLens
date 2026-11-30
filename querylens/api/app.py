"""FastAPI application for the QueryLens web client.

The API is a thin transport layer over :class:`QueryLensService`. HITL is
enforced here, not in the browser: execution requires the plan id, the matching
query hash, and an explicit approval flag.
"""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from querylens.api.schemas import (
    CanvasItemCreate,
    ConversationCreate,
    ConversationPatch,
    ExecuteRequest,
    FeedbackRequest,
    LookupRequest,
    LookupSuggestRequest,
    PlanRequest,
    SettingsUpdate,
)
from querylens.api.service import ApiError, QueryLensService
from querylens.logging_config import bind_trace_id

API_VERSION = "0.6.0"

_WEB_DIST = Path(__file__).resolve().parents[2] / "web" / "dist"

_DEFAULT_CORS = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:4173",
    "http://127.0.0.1:4173",
]


def _cors_origins() -> list[str]:
    raw = os.getenv("QUERYLENS_CORS_ORIGINS", "").strip()
    if not raw:
        return list(_DEFAULT_CORS)
    return [item.strip() for item in raw.split(",") if item.strip()]


def _mount_web(app: FastAPI) -> None:
    """Serve the built React app when ``web/dist`` exists."""
    if not (_WEB_DIST / "index.html").is_file():
        return
    assets = _WEB_DIST / "assets"
    if assets.is_dir():
        app.mount("/assets", StaticFiles(directory=assets), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):  # noqa: ANN202 - FastAPI route
        if path == "api" or path.startswith("api/"):
            return JSONResponse({"detail": "Not found"}, status_code=404)
        candidate = (_WEB_DIST / path).resolve()
        try:
            candidate.relative_to(_WEB_DIST.resolve())
        except ValueError:
            return JSONResponse({"detail": "Not found"}, status_code=404)
        if candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(_WEB_DIST / "index.html")


def create_app(service: QueryLensService | None = None) -> FastAPI:
    service = service or QueryLensService()
    app = FastAPI(
        title="QueryLens API",
        version=API_VERSION,
        description=(
            "Natural-language planning, Evaluator checks, human approval, and "
            "read-only Elasticsearch execution."
        ),
    )
    app.state.service = service
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins(),
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Trace-Id"],
    )

    @app.middleware("http")
    async def trace_middleware(request: Request, call_next):  # noqa: ANN001
        trace_id = bind_trace_id()
        response = await call_next(request)
        response.headers["X-Trace-Id"] = trace_id
        return response

    @app.exception_handler(ApiError)
    async def api_error_handler(request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.message, **exc.details},
        )

    # ── runtime ──────────────────────────────────────────────────────────────

    @app.get("/api/health")
    def health() -> dict:
        settings = service.settings
        return {
            "status": "ok",
            "version": API_VERSION,
            "provider": "ollama",
            "provider_url": settings.provider_url,
            "model": settings.model,
            "es_connected": service.es_connected,
            "index": settings.index,
        }

    @app.get("/api/settings")
    def get_settings() -> dict:
        return service.public_settings()

    @app.put("/api/settings")
    def update_settings(update: SettingsUpdate) -> dict:
        return service.update_settings(update)

    @app.get("/api/presets")
    def presets() -> dict:
        return {"presets": service.presets()}

    # ── inference and Elasticsearch connectivity ─────────────────────────────

    @app.get("/api/models")
    def models() -> dict:
        return {"models": service.list_models()}

    @app.post("/api/provider/test")
    def test_provider() -> dict:
        return service.test_provider()

    @app.post("/api/es/test")
    def test_es() -> dict:
        return service.test_es()

    @app.post("/api/schema/discover")
    def discover_schema() -> dict:
        return service.schema_discover()

    @app.get("/api/freshness")
    def freshness(refresh: bool = False) -> dict:
        return service.freshness(refresh=refresh)

    # ── planning, approval, execution ────────────────────────────────────────

    @app.post("/api/plan")
    def plan(request: PlanRequest) -> dict:
        return service.plan(request)

    @app.post("/api/execute")
    def execute(request: ExecuteRequest) -> dict:
        return service.execute(request)

    @app.post("/api/feedback")
    def feedback(request: FeedbackRequest) -> dict:
        return service.feedback(request)

    # ── entity quick lookup ──────────────────────────────────────────────────

    @app.post("/api/lookup/suggest")
    def suggest_lookup(request: LookupSuggestRequest) -> dict:
        return service.suggest_lookup(request)

    @app.post("/api/lookup")
    def lookup(request: LookupRequest) -> dict:
        return service.lookup(request)

    # ── conversations ────────────────────────────────────────────────────────

    @app.get("/api/conversations")
    def conversations(limit: int = 50) -> dict:
        return service.list_conversations(limit)

    @app.post("/api/conversations", status_code=201)
    def create_conversation(request: ConversationCreate) -> dict:
        return service.create_conversation(request)

    @app.get("/api/conversations/{conversation_id}")
    def get_conversation(conversation_id: str) -> dict:
        return service.get_conversation(conversation_id)

    @app.patch("/api/conversations/{conversation_id}")
    def rename_conversation(
        conversation_id: str, request: ConversationPatch
    ) -> dict:
        return service.rename_conversation(conversation_id, request)

    @app.delete("/api/conversations/{conversation_id}")
    def delete_conversation(conversation_id: str) -> dict:
        return service.delete_conversation(conversation_id)

    # ── persistent canvas ────────────────────────────────────────────────────

    @app.get("/api/canvas")
    def canvas(conversation_id: str) -> dict:
        return service.canvas_list(conversation_id)

    @app.post("/api/canvas", status_code=201)
    def pin_canvas_item(request: CanvasItemCreate) -> dict:
        return service.canvas_add(request)

    @app.delete("/api/canvas/{item_id}")
    def unpin_canvas_item(conversation_id: str, item_id: str) -> dict:
        return service.canvas_delete(conversation_id, item_id)

    @app.delete("/api/canvas")
    def clear_canvas(conversation_id: str) -> dict:
        return service.canvas_clear(conversation_id)

    @app.get("/api/runs")
    def runs(limit: int = 20) -> dict:
        return {"runs": service.recent_runs(limit)}

    @app.get("/api/logs")
    def logs(lines: int = 200) -> dict:
        return service.logs(lines)

    _mount_web(app)
    return app

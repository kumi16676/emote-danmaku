"""FastAPI application factory, lifecycle and static frontend hosting."""

from __future__ import annotations

import os
import threading
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from backend import __version__
from backend.db import Database, init_workspace
from backend.db import repositories as repo
from backend.db.workspace import get_workspace_paths
from backend.engine import EventBus, TaskRunner, WebhookDebouncer, create_workflow

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass
class AppState:
    workspace: Path | None = None
    paths: dict | None = None
    db: Database | None = None
    bus: EventBus = field(default_factory=EventBus)
    runner: TaskRunner | None = None
    debouncer: WebhookDebouncer = field(default_factory=WebhookDebouncer)
    auth_token: str = ""
    debounce_delay: float = 60.0
    start_worker: bool = True
    lock: threading.RLock = field(default_factory=threading.RLock)

    def workspace_info(self) -> dict:
        with self.lock:
            if self.workspace is None or self.paths is None or self.db is None:
                return {"initialized": False, "path": "", "workspace": None,
                        "history": []}
            paths = self.paths
            info = {
                "initialized": True,
                "path": str(self.workspace),
                "recordings": str(paths["recordings"]),
                "outputs": str(paths["outputs"]),
                "emotes": str(paths["emotes"]),
                "app": str(paths["app"]),
                "db": str(paths["db"]),
                "logs": str(paths["logs"]),
                "temp": str(paths["temp"]),
                "biliup_temp": str(paths["biliup_temp"]),
                "secrets": str(paths["secrets"]),
                "history": repo.list_workspaces(self.db),
            }
            info["workspace"] = {k: info[k] for k in (
                "path", "recordings", "outputs", "emotes", "app", "db",
                "logs", "temp", "biliup_temp", "secrets")}
            return info

    def switch_workspace(self, path: str | Path, *, create: bool = True) -> dict:
        with self.lock:
            if self.runner is not None:
                self.runner.stop()
            if self.db is not None:
                self.db.close()
            init_workspace(path, create=create)
            root = Path(path).expanduser().resolve()
            paths = get_workspace_paths(root)
            db = Database(paths["db"])
            self.workspace = root
            self.paths = paths
            self.db = db
            self.runner = TaskRunner(db, paths, bus=self.bus)
            self.runner.recover()
            if self.start_worker:
                self.runner.start()
            return self.workspace_info()

    def shutdown(self) -> None:
        with self.lock:
            try:
                self.debouncer.cancel_all()
            except Exception:  # noqa: BLE001
                pass
            if self.runner is not None:
                self.runner.stop()
            if self.db is not None:
                self.db.close()
                self.db = None

    def finalize_session(self, session_id: int) -> list[dict]:
        """Called by the webhook debouncer after the quiet period."""
        with self.lock:
            db = self.db
            if db is None:
                return []
            session = repo.get_session(db, session_id)
            if not session:
                return []
            if session.get("state") not in ("ended", "locked"):
                session = repo.update_session(
                    db, session_id, state="ended") or session
            existing = repo.list_tasks(db, session_id=session_id)
            if existing:
                return existing
            room = (repo.get_room(db, session["room_id"])
                    if session.get("room_id") is not None else None)
            if room is not None and not room.get("auto_pipeline"):
                self.bus.publish("system.stats", {
                    "event": "session.ended", "session_id": session_id,
                    "auto_pipeline": False})
                return []
            profile = None
            if room is not None and room.get("profile_id"):
                profile = repo.get_profile(db, room["profile_id"])
            if profile is None:
                profile = repo.ensure_default_profile(db)
            raw = session.get("raw_files") or []
            video = next((p for p in raw if Path(p).suffix.lower() in (
                ".flv", ".mp4", ".mkv", ".ts", ".m4v", ".mov")), "")
            xml = next((p for p in raw if Path(p).suffix.lower() == ".xml"), "")
            tasks = create_workflow(
                db, session_id, profile,
                payload={"video": video, "xml": xml,
                         "profile_id": profile.get("id")})
            self.bus.publish("system.stats", {
                "event": "workflow.created", "session_id": session_id,
                "task_ids": [t["id"] for t in tasks]})
            return tasks


def _token_from_request(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return (request.headers.get("x-api-token")
            or request.query_params.get("token") or "").strip()


def create_app(workspace: str | Path | None = None, *,
               start_worker: bool = True,
               auth_token: str | None = None,
               debounce_delay: float = 60.0,
               frontend_dist: str | Path | None = None) -> FastAPI:
    state = AppState(
        auth_token=(auth_token if auth_token is not None
                    else os.environ.get("EMOTE_APP_TOKEN", "")),
        debounce_delay=float(debounce_delay),
        start_worker=bool(start_worker),
    )
    state.debouncer = WebhookDebouncer(delay=state.debounce_delay)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if state.workspace is not None and state.runner is not None \
                and state.start_worker:
            state.runner.start()
        try:
            yield
        finally:
            state.shutdown()

    app = FastAPI(title="emote-danmaku", version=__version__,
                  lifespan=lifespan)
    app.state.app_state = state
    app.add_middleware(
        CORSMiddleware, allow_origins=["*"],
        allow_credentials=False, allow_methods=["*"], allow_headers=["*"])

    if workspace is not None:
        state.switch_workspace(workspace)

    @app.middleware("http")
    async def auth_middleware(request: Request, call_next):
        if state.auth_token and request.url.path.startswith("/api/"):
            if _token_from_request(request) != state.auth_token:
                return JSONResponse({"detail": "unauthorized"},
                                    status_code=401)
        return await call_next(request)

    from backend.api import accounts, emotes, profiles, rooms, sessions
    from backend.api import system, tasks, webhooks, workspace as ws_api

    for mod in (ws_api, system, rooms, profiles, sessions, tasks, emotes,
                accounts, webhooks):
        app.include_router(mod.router)

    from backend.api.ws import router as ws_router
    app.include_router(ws_router)

    @app.get("/api/health")
    async def health():
        return {"ok": True, "version": __version__,
                "workspace": str(state.workspace or "")}

    dist = (Path(frontend_dist) if frontend_dist
            else PROJECT_ROOT / "frontend" / "dist")
    if (dist / "index.html").is_file():
        app.mount("/", StaticFiles(directory=str(dist), html=True),
                  name="frontend")
    else:
        @app.get("/")
        async def index():
            return {"app": "emote-danmaku", "version": __version__,
                    "message": "前端尚未构建（frontend/dist 不存在）"}

    return app


def get_state(request: Request) -> AppState:
    return request.app.state.app_state

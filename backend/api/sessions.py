"""Session listing endpoints."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from backend.db import repositories as repo

from .deps import require_db, state_of

router = APIRouter(prefix="/api/sessions", tags=["sessions"])


@router.get("")
def list_sessions(request: Request, room_id: int | None = None,
                  state: str | None = None):
    db = require_db(state_of(request))
    return repo.list_sessions(db, room_id=room_id, state=state)


@router.get("/{session_id}")
def get_session(session_id: int, request: Request):
    db = require_db(state_of(request))
    session = repo.get_session(db, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="场次不存在")
    session["tasks"] = repo.list_tasks(db, session_id=session_id)
    return session

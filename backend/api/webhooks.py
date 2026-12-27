"""BililiveRecorder webhook receiver with 60s quiet-period debounce."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from backend.adapters import BililiveRecorderAdapter
from backend.db import repositories as repo

from .deps import require_db, state_of

router = APIRouter(prefix="/api/webhooks", tags=["webhooks"])


@router.post("/bililive")
async def bililive_webhook(request: Request):
    state = state_of(request)
    db = require_db(state)
    try:
        payload = await request.json()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400,
                            detail=f"Webhook 不是合法 JSON：{exc}") from exc
    try:
        info = BililiveRecorderAdapter.normalize_webhook(payload)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    event = info["event"]
    room_id = info["room_id"]
    if room_id is None:
        raise HTTPException(status_code=400, detail="Webhook 缺少 RoomId")

    if event == "SessionStarted":
        existing = repo.get_room(db, room_id)
        if existing is None:
            repo.upsert_room(db, room_id, name=info.get("room_name") or "",
                             auto_pipeline=True)
        elif info.get("room_name"):
            repo.upsert_room(db, room_id, name=info["room_name"])
        key = BililiveRecorderAdapter.session_key(room_id)
        session = repo.upsert_session(
            db, room_id, key, live_title=info.get("room_name") or "",
            state="recording")
        state.debouncer.cancel(str(room_id))
        state.bus.publish("system.stats", {
            "event": "session.started", "room_id": room_id,
            "session_id": session["id"]})
        return {"ok": True, "event": event, "session": session}

    if event == "FileClosed":
        key = BililiveRecorderAdapter.session_key(room_id)
        session = repo.upsert_session(
            db, room_id, key, live_title=info.get("room_name") or "",
            state="recording")
        if info.get("file"):
            session = repo.add_session_file(
                db, session["id"], info["file"]) or session
        return {"ok": True, "event": event, "session": session}

    if event == "SessionEnded":
        key = BililiveRecorderAdapter.session_key(room_id)
        session = repo.upsert_session(
            db, room_id, key, live_title=info.get("room_name") or "",
            state="recording")
        session = repo.update_session(
            db, session["id"], state="ended",
            ended_at=repo.now_iso()) or session
        sid = session["id"]
        delay = float(state.debounce_delay)
        if delay <= 0:
            tasks = state.finalize_session(sid)
            return {"ok": True, "event": event, "session": session,
                    "scheduled": False, "tasks": tasks}
        state.debouncer.schedule(
            str(room_id), lambda _key, _sid=sid: state.finalize_session(_sid))
        return {"ok": True, "event": event, "session": session,
                "scheduled": True, "delay": delay}

    return {"ok": True, "event": event, "ignored": True}

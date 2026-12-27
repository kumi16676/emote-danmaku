"""Task queue endpoints and manual task creation."""

from __future__ import annotations

import re
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from backend.db import repositories as repo
from backend.engine import create_workflow

from .deps import require_db, state_of

router = APIRouter(prefix="/api/tasks", tags=["tasks"])

_VIDEO_SUFFIXES = (".flv", ".mp4", ".mkv", ".ts", ".m4v", ".mov")
_RECORD_RE = re.compile(
    r"^录制-(?P<room>\d+)-(?P<date>\d{8})-(?:(?P<time>\d{6})-\d+-)?(?P<title>.*)$")


class ManualTaskRequest(BaseModel):
    video: str | None = None
    xml: str | None = None
    files: list[str] | None = None
    profile_id: int | None = None
    room_id: int | None = None
    session_key: str | None = None


def _derive_session(paths: list[Path], room_id: int | None,
                    session_key: str | None) -> tuple[int, str, str, str]:
    room = room_id
    date_raw = ""
    title = ""
    for p in paths:
        m = _RECORD_RE.match(p.stem)
        if m:
            if room is None:
                room = int(m.group("room"))
            date_raw = date_raw or m.group("date")
            title = title or m.group("title")
            break
    if room is None:
        room = 0
    date_text = date_raw or __import__("time").strftime("%Y%m%d")
    key = session_key or f"{room}_{date_text}"
    record_date = f"{date_text[:4]}-{date_text[4:6]}-{date_text[6:]}" \
        if len(date_text) == 8 else date_text
    return room, key, record_date, title


@router.get("")
def list_tasks(request: Request, session_id: int | None = None,
               status: str | None = None, step: str | None = None,
               limit: int = 200):
    db = require_db(state_of(request))
    return repo.list_tasks(db, session_id=session_id, status=status,
                           step=step, limit=limit)


@router.post("/manual")
def create_manual_task(body: ManualTaskRequest, request: Request):
    state = state_of(request)
    db = require_db(state)
    raw = list(body.files or [])
    if body.video:
        raw.append(body.video)
    if body.xml:
        raw.append(body.xml)
    seen: list[Path] = []
    for item in raw:
        p = Path(item).expanduser()
        if str(p) not in [str(x) for x in seen]:
            seen.append(p)
    if not seen:
        raise HTTPException(status_code=400,
                            detail="请至少提供一个视频或 XML 路径")
    video = next((str(p) for p in seen
                  if p.suffix.lower() in _VIDEO_SUFFIXES), body.video or "")
    xml = next((str(p) for p in seen
                if p.suffix.lower() == ".xml"), body.xml or "")
    room_id, key, record_date, title = _derive_session(
        seen, body.room_id, body.session_key)
    repo.upsert_room(db, room_id) if room_id else None
    session = repo.upsert_session(
        db, room_id, key, record_date=record_date, live_title=title,
        state="manual", raw_files=[str(p) for p in seen])
    profile = (repo.get_profile(db, body.profile_id)
               if body.profile_id is not None else None)
    if profile is None:
        profile = repo.ensure_default_profile(db)
    tasks = create_workflow(
        db, session["id"], profile,
        payload={"video": video, "xml": xml,
                 "profile_id": profile.get("id")})
    return {
        "ok": True,
        "session": session,
        "tasks": tasks,
        "task_ids": [t["id"] for t in tasks],
    }


@router.get("/{task_id}")
def get_task(task_id: int, request: Request):
    db = require_db(state_of(request))
    task = repo.get_task(db, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    return task


@router.post("/{task_id}/cancel")
def cancel_task(task_id: int, request: Request):
    state = state_of(request)
    db = require_db(state)
    if not repo.get_task(db, task_id):
        raise HTTPException(status_code=404, detail="任务不存在")
    if state.runner is None:
        raise HTTPException(status_code=503, detail="引擎未启动")
    task = state.runner.cancel_task(task_id)
    return task or {"ok": True}


@router.post("/{task_id}/retry")
def retry_task(task_id: int, request: Request):
    state = state_of(request)
    db = require_db(state)
    if not repo.get_task(db, task_id):
        raise HTTPException(status_code=404, detail="任务不存在")
    if state.runner is None:
        raise HTTPException(status_code=503, detail="引擎未启动")
    task = state.runner.retry_task(task_id)
    return task or {"ok": True}


@router.get("/{task_id}/log")
def task_log(task_id: int, request: Request, tail: int | None = None):
    db = require_db(state_of(request))
    task = repo.get_task(db, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    text = ""
    log_path = task.get("log_path")
    if log_path and Path(log_path).is_file():
        try:
            text = Path(log_path).read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            text = f"读取日志失败：{exc}"
    if tail and tail > 0:
        text = "\n".join(text.splitlines()[-int(tail):])
    return PlainTextResponse(text, media_type="text/plain; charset=utf-8")

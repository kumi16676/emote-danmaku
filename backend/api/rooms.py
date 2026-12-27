"""Rooms CRUD endpoints."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from backend.db import repositories as repo

from .deps import require_db, state_of

router = APIRouter(prefix="/api/rooms", tags=["rooms"])


class RoomIn(BaseModel):
    room_id: int
    name: str = ""
    profile_id: int | None = None
    auto_record: bool = False
    auto_pipeline: bool = False
    last_qn: int | None = None
    last_host: str = ""
    last_status: str = ""


class RoomPatch(BaseModel):
    name: str | None = None
    profile_id: int | None = None
    auto_record: bool | None = None
    auto_pipeline: bool | None = None
    last_qn: int | None = None
    last_host: str | None = None
    last_status: str | None = None


@router.get("")
def list_rooms(request: Request):
    db = require_db(state_of(request))
    return repo.list_rooms(db)


@router.post("")
def create_room(body: RoomIn, request: Request):
    db = require_db(state_of(request))
    return repo.upsert_room(
        db, body.room_id, name=body.name, profile_id=body.profile_id,
        auto_record=body.auto_record, auto_pipeline=body.auto_pipeline,
        last_qn=body.last_qn, last_host=body.last_host,
        last_status=body.last_status)


@router.get("/{room_id}")
def get_room(room_id: int, request: Request):
    db = require_db(state_of(request))
    room = repo.get_room(db, room_id)
    if not room:
        raise HTTPException(status_code=404, detail="房间不存在")
    return room


@router.put("/{room_id}")
def update_room(room_id: int, body: RoomPatch, request: Request):
    db = require_db(state_of(request))
    if not repo.get_room(db, room_id):
        raise HTTPException(status_code=404, detail="房间不存在")
    return repo.upsert_room(
        db, room_id, name=body.name, profile_id=body.profile_id,
        auto_record=body.auto_record, auto_pipeline=body.auto_pipeline,
        last_qn=body.last_qn, last_host=body.last_host,
        last_status=body.last_status)


@router.delete("/{room_id}")
def delete_room(room_id: int, request: Request):
    db = require_db(state_of(request))
    if not repo.delete_room(db, room_id):
        raise HTTPException(status_code=404, detail="房间不存在")
    return {"ok": True}

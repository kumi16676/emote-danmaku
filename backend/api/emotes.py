"""Emote library endpoints."""

from __future__ import annotations

import base64
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from backend.db import repositories as repo
from emote_danmaku.emote_resolver import EmoteResolver, tokens_from_xml
from emote_danmaku.library import EmoteLibrary, LibraryError

from .deps import require_db, require_paths, state_of

router = APIRouter(prefix="/api/emotes", tags=["emotes"])


def _entry_public(entry: dict, lib: EmoteLibrary) -> dict:
    image = lib.image_path(entry)
    out = dict(entry)
    out["exists"] = image.is_file()
    out["image_url"] = f"/api/emotes/{entry['id']}/image"
    return out


def _workspace_cookie(paths: dict) -> str:
    for name in ("cookie.txt", "emote_cookie.txt"):
        p = Path(paths["secrets"]) / name
        if p.is_file():
            try:
                text = p.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                continue
            if text:
                return text
    try:
        from emote_danmaku import http
        return http.resolve_cookie({})[0]
    except Exception:  # noqa: BLE001
        return ""


@router.get("")
def list_emotes(request: Request):
    paths = require_paths(state_of(request))
    lib = EmoteLibrary(paths["emotes"])
    entries = [_entry_public(e, lib) for e in lib.entries()]
    return {"count": len(entries), "emotes": entries,
            "root": str(lib.root)}


@router.get("/{entry_id}/image")
def emote_image(entry_id: str, request: Request):
    paths = require_paths(state_of(request))
    lib = EmoteLibrary(paths["emotes"])
    entry = lib._entries.get(entry_id)
    if not entry:
        raise HTTPException(status_code=404, detail="表情不存在")
    image = lib.image_path(entry)
    if not image.is_file():
        raise HTTPException(status_code=404, detail="表情图片文件缺失")
    return FileResponse(str(image))


class FetchRoomRequest(BaseModel):
    room_id: int
    platform: str = "pc"
    cookie: str = ""


class FetchMissingRequest(BaseModel):
    tokens: list[str] | None = None
    xml_path: str | None = None
    room_id: int | None = None
    enable_raw_harvest: bool | None = None


@router.post("/import")
async def import_emotes(request: Request):
    state = state_of(request)
    paths = require_paths(state)
    lib = EmoteLibrary(paths["emotes"])
    added: list[dict] = []
    ctype = request.headers.get("content-type", "")
    if "application/json" in ctype:
        body = await request.json()
        items = body.get("paths") or []
        overwrite = bool(body.get("overwrite", False))
        for item in items:
            p = Path(item).expanduser()
            try:
                entry = lib.add_file(p, overwrite=overwrite)
            except (LibraryError, OSError) as exc:
                raise HTTPException(status_code=400,
                                    detail=f"{p.name}: {exc}") from exc
            added.append(_entry_public(entry, lib))
    else:
        try:
            form = await request.form()
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=400,
                                detail=f"无法解析上传表单：{exc}") from exc
        uploads = []
        for key in ("files", "file"):
            uploads.extend(form.getlist(key))
        overwrite = str(form.get("overwrite") or "").lower() in (
            "1", "true", "yes")
        for up in uploads:
            filename = getattr(up, "filename", "") or "emote.png"
            try:
                data = await up.read()
            finally:
                close = getattr(up, "close", None)
                if close:
                    await close()
            suffix = Path(filename).suffix.lower() or ".png"
            tmp = Path(paths["temp"]) / f"import_{uuid.uuid4().hex}{suffix}"
            tmp.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_bytes(data)
            try:
                entry = lib.add_file(
                    tmp, name=Path(filename).stem, overwrite=overwrite)
            except (LibraryError, OSError) as exc:
                raise HTTPException(status_code=400,
                                    detail=f"{filename}: {exc}") from exc
            finally:
                tmp.unlink(missing_ok=True)
            added.append(_entry_public(entry, lib))
    return {"ok": True, "added": added, "count": len(added)}


@router.post("/fetch-room")
def fetch_room(body: FetchRoomRequest, request: Request):
    state = state_of(request)
    paths = require_paths(state)
    lib = EmoteLibrary(paths["emotes"])
    cookie = body.cookie or _workspace_cookie(paths)
    try:
        res = lib.fetch_room_pack(body.room_id, cookie=cookie,
                                  platform=body.platform)
    except LibraryError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"ok": True, **res}


@router.post("/fetch-missing")
def fetch_missing(body: FetchMissingRequest, request: Request):
    state = state_of(request)
    db = require_db(state)
    paths = require_paths(state)
    lib = EmoteLibrary(paths["emotes"])
    tokens = list(body.tokens or [])
    if not tokens and body.xml_path:
        xml = Path(body.xml_path)
        if xml.is_file():
            tokens = tokens_from_xml(xml)
    cfg = {}
    profile = repo.ensure_default_profile(db)
    cfg.update(profile.get("emote") or {})
    if body.room_id is not None:
        cfg["room_id"] = body.room_id
    if body.enable_raw_harvest is not None:
        cfg["enable_raw_harvest"] = bool(body.enable_raw_harvest)
    cookie = _workspace_cookie(paths)
    resolver = EmoteResolver.from_config(lib, cfg)
    if cookie:
        resolver.cookie = cookie
    report = resolver.resolve(tokens, xml_path=body.xml_path)
    return report.to_dict()


@router.delete("/{entry_id}")
def delete_emote(entry_id: str, request: Request):
    paths = require_paths(state_of(request))
    lib = EmoteLibrary(paths["emotes"])
    if not lib.remove(entry_id):
        raise HTTPException(status_code=404, detail="表情不存在")
    return {"ok": True, "deleted": entry_id}

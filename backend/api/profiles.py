"""Profile CRUD and single-frame PNG preview endpoints."""

from __future__ import annotations

import io
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel

from backend.db import repositories as repo

from .deps import require_db, state_of

router = APIRouter(prefix="/api/profiles", tags=["profiles"])


class ProfileIn(BaseModel):
    name: str = "新预设"
    danmaku: dict | None = None
    emote: dict | None = None
    encode: dict | None = None
    split: dict | None = None
    upload: dict | None = None
    post: dict | None = None
    schema_version: int = 2


class ProfilePatch(BaseModel):
    name: str | None = None
    danmaku: dict | None = None
    emote: dict | None = None
    encode: dict | None = None
    split: dict | None = None
    upload: dict | None = None
    post: dict | None = None
    schema_version: int | None = None


class PreviewRequest(BaseModel):
    title: str = ""
    width: int = 1280
    height: int = 720
    sample_text: str = "这是一条带 [妙啊] 表情的示例弹幕"


def _render_title(template: str, profile: dict) -> str:
    values = {"date": "2026-12-27", "title": "示例直播标题",
              "room": "12345", "folder": "录制目录"}
    text = template or ""
    for k, v in values.items():
        text = text.replace("{" + k + "}", v)
    return text or "示例直播标题"


def _make_preview_png(profile: dict, req: PreviewRequest) -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    width = max(320, min(1920, int(req.width)))
    height = max(180, min(1080, int(req.height)))
    img = Image.new("RGB", (width, height), (22, 26, 36))
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.load_default()
    except Exception:  # noqa: BLE001
        font = None
    danmaku = profile.get("danmaku") or {}
    emote = profile.get("emote") or {}
    title_tpl = str((profile.get("upload") or {}).get("titleTemplate") or "")
    rendered_title = req.title or _render_title(title_tpl, profile)
    lines = [
        f"预设预览：{profile.get('name', '未命名')}",
        f"标题预览：{rendered_title}",
        f"字体：{danmaku.get('fontname', 'Microsoft YaHei')} "
        f"{danmaku.get('fontsize', 40)}px  表情缩放：{emote.get('emote_scale', 1.3)}",
        req.sample_text,
    ]
    y = 32
    for line in lines:
        draw.text((32, y), line, fill=(235, 238, 245), font=font)
        y += 36
    # draw a sample emote placeholder box
    box = 96
    x = 32
    y += 16
    draw.rounded_rectangle((x, y, x + box, y + box), radius=16,
                           outline=(120, 180, 255), width=3,
                           fill=(40, 52, 74))
    draw.text((x + 14, y + box // 2 - 6), "[妙啊]", fill=(230, 235, 245),
              font=font)
    draw.rectangle((x + box + 24, y + 24, width - 32, y + 24 + 32),
                   fill=(46, 58, 82))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@router.get("")
def list_profiles(request: Request):
    db = require_db(state_of(request))
    return repo.list_profiles(db)


@router.post("")
def create_profile(body: ProfileIn, request: Request):
    db = require_db(state_of(request))
    return repo.create_profile(
        db, body.name, danmaku=body.danmaku, emote=body.emote,
        encode=body.encode, split=body.split, upload=body.upload,
        post=body.post, schema_version=body.schema_version)


@router.get("/{profile_id}")
def get_profile(profile_id: int, request: Request):
    db = require_db(state_of(request))
    profile = repo.get_profile(db, profile_id)
    if not profile:
        raise HTTPException(status_code=404, detail="预设不存在")
    return profile


@router.put("/{profile_id}")
def update_profile(profile_id: int, body: ProfilePatch, request: Request):
    db = require_db(state_of(request))
    profile = repo.update_profile(
        db, profile_id, **body.model_dump(exclude_unset=True))
    if not profile:
        raise HTTPException(status_code=404, detail="预设不存在")
    return profile


@router.delete("/{profile_id}")
def delete_profile(profile_id: int, request: Request):
    db = require_db(state_of(request))
    if not repo.delete_profile(db, profile_id):
        raise HTTPException(status_code=404, detail="预设不存在")
    return {"ok": True}


@router.post("/{profile_id}/preview")
def preview_profile(profile_id: int, request: Request,
                    body: PreviewRequest | None = None):
    db = require_db(state_of(request))
    profile = repo.get_profile(db, profile_id)
    if not profile:
        raise HTTPException(status_code=404, detail="预设不存在")
    png = _make_preview_png(profile, body or PreviewRequest())
    return Response(content=png, media_type="image/png",
                    headers={"Cache-Control": "no-store"})

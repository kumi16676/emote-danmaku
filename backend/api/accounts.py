"""Account / credential endpoints (secrets stay on disk, never returned)."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from backend.db import repositories as repo
from emote_danmaku import http

from .deps import require_db, require_paths, state_of

router = APIRouter(prefix="/api/accounts", tags=["accounts"])


def _mask_cookie(cookie: str) -> str:
    fields = http.parse_cookie(cookie)
    if not fields:
        return "***"
    return "; ".join(f"{k}=***" for k in fields)


def _secret_name(role: str) -> str:
    return "cookie.txt" if role == "emote" else f"{role}_cookie.txt"


def _read_secret(paths: dict, secret_ref: str) -> str:
    if not secret_ref:
        return ""
    root = Path(paths["root"]).resolve()
    p = Path(secret_ref)
    if not p.is_absolute():
        p = root / p
    try:
        if root not in p.resolve().parents and p.resolve() != root:
            return ""
        if not p.is_file():
            return ""
        return p.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def _public_account(account: dict, paths: dict | None = None) -> dict:
    out = {
        "id": account.get("id"),
        "role": account.get("role"),
        "mid": account.get("mid", ""),
        "uname": account.get("uname", ""),
        "secret_ref": account.get("secret_ref", ""),
        "last_check_ok": bool(account.get("last_check_ok")),
        "last_check_msg": account.get("last_check_msg", ""),
        "updated_at": account.get("updated_at", ""),
        "has_secret": bool(account.get("secret_ref")),
    }
    return out


def _verify_cookie(cookie: str, timeout: float = 10.0) -> tuple[bool, str, str]:
    if not cookie.strip():
        return False, "没有 Cookie", ""
    try:
        payload = http.request_json(
            "https://api.bilibili.com/x/web-interface/nav",
            cookie=cookie, timeout=timeout,
            referer="https://www.bilibili.com/")
    except Exception as exc:  # noqa: BLE001
        return False, http.describe_error(exc), ""
    code = payload.get("code")
    data = payload.get("data") or {}
    if code == 0 and data.get("isLogin"):
        return True, "验证通过", str(data.get("uname") or "")
    msg = str(payload.get("message") or payload.get("msg") or "")
    kind = http.classify_code(code, msg)
    return False, f"{kind} (code {code}): {msg}".strip(), ""


class CookieIn(BaseModel):
    role: str = "emote"
    cookie: str
    mid: str = ""
    uname: str = ""
    verify: bool = False


@router.get("")
def list_accounts(request: Request):
    db = require_db(state_of(request))
    paths = state_of(request).paths
    return [_public_account(a, paths) for a in repo.list_accounts(db)]


@router.post("/cookie")
def save_cookie(body: CookieIn, request: Request):
    state = state_of(request)
    db = require_db(state)
    paths = require_paths(state)
    role = body.role.strip().lower()
    if role not in ("record", "upload", "emote"):
        raise HTTPException(status_code=400, detail="role 必须是 record/upload/emote")
    cookie = (body.cookie or "").strip()
    if not cookie or "SESSDATA=" not in cookie:
        raise HTTPException(status_code=400, detail="Cookie 缺少 SESSDATA")
    secret_file = Path(paths["secrets"]) / _secret_name(role)
    secret_file.parent.mkdir(parents=True, exist_ok=True)
    secret_file.write_text(cookie, encoding="utf-8")
    rel_ref = f".emote-app/secrets/{secret_file.name}"
    ok = False
    message = ""
    uname = body.uname
    if body.verify:
        ok, message, verified_name = _verify_cookie(cookie)
        uname = verified_name or uname
    account = repo.upsert_account(
        db, role, mid=body.mid, uname=uname, secret_ref=rel_ref,
        last_check_ok=ok, last_check_msg=message)
    public = _public_account(account, paths)
    public["ok"] = True
    public["cookie_masked"] = _mask_cookie(cookie)
    return public


@router.post("/biliup-qr")
def biliup_qr(request: Request):
    from emote_danmaku.upload import find_biliup
    try:
        exe = find_biliup()
        command = f"{exe} login"
    except Exception:  # noqa: BLE001
        command = "biliup login"
    return {
        "ok": False,
        "code": "manual_required",
        "message": "请在终端运行命令扫码登录；桌面端会弹出终端窗口。",
        "command": command,
    }


@router.post("/{account_id}/verify")
def verify_account(account_id: int, request: Request):
    state = state_of(request)
    db = require_db(state)
    paths = require_paths(state)
    account = repo.get_account(db, account_id)
    if not account:
        raise HTTPException(status_code=404, detail="账号不存在")
    cookie = _read_secret(paths, account.get("secret_ref", ""))
    if not cookie:
        updated = repo.update_account_verify(
            db, account_id, False, "没有可用凭据") or account
        out = _public_account(updated, paths)
        out["ok"] = False
        out["message"] = "没有可用凭据"
        return out
    ok, message, uname = _verify_cookie(cookie)
    updated = repo.update_account_verify(
        db, account_id, ok, message) or account
    if ok and uname:
        updated = repo.upsert_account(
            db, account["role"], mid=updated.get("mid", ""), uname=uname,
            secret_ref=updated.get("secret_ref", ""), last_check_ok=True,
            last_check_msg=message)
    out = _public_account(updated, paths)
    out["ok"] = ok
    out["message"] = message
    return out

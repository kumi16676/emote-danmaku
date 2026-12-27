"""System health and UPOS line probing endpoints."""

from __future__ import annotations

import shutil
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import APIRouter, Request
from pydantic import BaseModel

from backend import __version__
from backend.adapters import (
    BiliupUploader,
    CookieUploader,
    DanmakuFactoryAdapter,
    FFmpegAdapter,
    RcloneAdapter,
)

from .deps import state_of

router = APIRouter(prefix="/api/system", tags=["system"])

DEFAULT_LINES = {
    "tx": "https://upos-sz-upcdntx.bilivideo.com/OK",
    "bda2": "https://upos-sz-upcdnbda2.bilivideo.com/OK",
    "cos": "https://upos-sz-mirrorcos.bililive.com/OK",
    "ali": "https://upos-sz-mirrorali.bililive.com/OK",
}


@router.get("/health")
def system_health(request: Request):
    state = state_of(request)
    ff = FFmpegAdapter(work_dir=state.paths.get("temp") if state.paths else None)
    df = DanmakuFactoryAdapter(work_dir=state.paths.get("temp") if state.paths else None)
    biliup = BiliupUploader(work_dir=state.paths.get("root") if state.paths else None)
    rclone = RcloneAdapter()
    cookie = CookieUploader(work_dir=state.paths.get("root") if state.paths else None)

    tools = {
        "ffmpeg": ff.health(),
        "danmaku_factory": df.health(),
        "biliup": biliup.health(),
        "rclone": rclone.health(),
        "cookie": cookie.health(),
    }
    try:
        from emote_danmaku.ass import TextMetrics
        fonts = [str(p) for p in TextMetrics().font_dirs]
    except Exception:  # noqa: BLE001
        fonts = []
    disk = {}
    if state.workspace is not None:
        try:
            usage = shutil.disk_usage(str(state.workspace))
            disk = {"total": usage.total, "used": usage.used,
                    "free": usage.free,
                    "free_gb": round(usage.free / 1024 ** 3, 2)}
        except OSError as exc:
            disk = {"error": str(exc)}
    return {
        "ok": True,
        "version": __version__,
        "workspace": state.workspace_info(),
        "tools": tools,
        "ffmpeg": tools["ffmpeg"],
        "danmaku_factory": tools["danmaku_factory"],
        "biliup": tools["biliup"],
        "rclone": tools["rclone"],
        "cookie": tools["cookie"],
        "fonts": fonts,
        "disk": disk,
    }


class ProbeLinesRequest(BaseModel):
    lines: list | None = None
    timeout: float = 3.0


def _probe_one(name: str, url: str, timeout: float) -> dict:
    started = time.perf_counter()
    status = 0
    ok = False
    error = ""
    try:
        req = urllib.request.Request(
            url, method="GET",
            headers={"User-Agent": "emote-danmaku-backend/0.1"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            ok = 200 <= status < 400
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        error = f"HTTP {exc.code}"
    except Exception as exc:  # noqa: BLE001
        error = str(exc)
    return {
        "line": name,
        "url": url,
        "ok": ok,
        "status": status,
        "latency_ms": round((time.perf_counter() - started) * 1000, 1),
        "error": error,
    }


@router.post("/probe-lines")
def probe_lines(body: ProbeLinesRequest | None = None):
    body = body or ProbeLinesRequest()
    items: list[tuple[str, str]] = []
    if body.lines:
        for item in body.lines:
            if isinstance(item, dict):
                name = str(item.get("line") or item.get("name") or "line")
                url = str(item.get("url") or item.get("probe_url") or "")
            else:
                name = str(item)
                url = DEFAULT_LINES.get(name, str(item))
            if url:
                items.append((name, url))
    else:
        items = list(DEFAULT_LINES.items())

    timeout = max(0.1, float(body.timeout or 3.0))
    if not items:
        return {"ok": True, "results": [], "best": None}
    workers = max(1, min(8, len(items)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(
            lambda pair: _probe_one(pair[0], pair[1], timeout), items))
    ok_results = [r for r in results if r["ok"]]
    best = min(ok_results, key=lambda r: r["latency_ms"]) if ok_results else None
    return {"ok": True, "results": results, "best": best}

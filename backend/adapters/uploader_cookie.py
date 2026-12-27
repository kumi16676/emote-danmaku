"""Browser-cookie UPOS upload adapter (dry-run by default)."""

from __future__ import annotations

from pathlib import Path

from .common import AdapterError, emit_progress
from emote_danmaku.progress import ProgressEvent


def _upload_config(cfg: dict | None) -> dict:
    cfg = cfg or {}
    raw = dict(cfg.get("upload") or cfg)
    raw.setdefault("method", "cookie")
    raw.setdefault("line", "tx")
    raw.setdefault("extraFields", {"watermark": {"state": 0}})
    return {"upload": raw, **{k: v for k, v in cfg.items() if k != "upload"}}


class CookieUploader:
    def __init__(self, work_dir: str | Path | None = None):
        self.work_dir = Path(work_dir) if work_dir else None

    def health(self) -> dict:
        from emote_danmaku import http
        try:
            cookie, source = http.resolve_cookie({})
            return {"ok": bool(cookie), "cookie_present": bool(cookie),
                    "source": source if cookie else "",
                    "message": "Cookie 可用" if cookie else "未找到可用 Cookie"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "cookie_present": False,
                    "message": str(exc)}

    def upload(self, folder: str | Path, config: dict | None = None, *,
               dry_run: bool = True, force: bool = False,
               hint: str | Path | None = None,
               progress_cb=None, log_cb=None, cancel_event=None) -> dict:
        from emote_danmaku.upload import UploadError, upload

        if cancel_event is not None and cancel_event.is_set():
            raise AdapterError("cancelled", "投稿已取消")
        cfg = _upload_config(config)
        if self.work_dir:
            cfg.setdefault("workspaceDir", str(self.work_dir))
        logs: list[str] = []

        def log(message=""):
            logs.append(str(message))
            if log_cb is not None:
                try:
                    log_cb({"stage": "upload", "line": str(message)})
                except TypeError:
                    log_cb(str(message))

        emit_progress(progress_cb, ProgressEvent(
            stage="upload", current=0, total=100, message="start"))
        try:
            result = upload(Path(folder), cfg, dry_run=bool(dry_run),
                            force=bool(force),
                            hint=Path(hint) if hint else None,
                            live_tty=False, log=log)
        except UploadError as exc:
            text = str(exc)
            code = "upload_fatal" if any(
                c in text for c in ("21566", "412", "601", "-101")) else "upload_failed"
            raise AdapterError(code, text, retryable=(code == "upload_failed"),
                               raw="\n".join(logs[-20:])) from exc
        emit_progress(progress_cb, ProgressEvent(
            stage="upload", current=100, total=100, message="done"))
        return {
            "ok": True,
            "dry_run": bool(dry_run),
            "status": result.get("status", ""),
            "bvid": result.get("bvid", ""),
            "method": result.get("method", "cookie"),
            "result": result,
            "log": logs,
        }

    def upload_file(self, path: str | Path, *, line: str = "tx",
                    cookie: str = "", chunk_size: int = 0,
                    concurrency: int = 3, progress_cb=None,
                    on_progress=None, cancel_event=None,
                    checkpoint_dir=None, log_cb=None) -> dict:
        """Low-level single-file UPOS upload with callback progress."""
        from emote_danmaku import cookie_upload as cu

        def _on_progress(done, total, speed, eta):
            event = ProgressEvent(stage="upload", current=done, total=total,
                                  speed=speed, eta=eta)
            if progress_cb is not None:
                emit_progress(progress_cb, event)
            if on_progress is not None:
                try:
                    on_progress(done, total, speed, eta)
                except TypeError:
                    on_progress(event)

        client = cu.CookieClient(cookie, log=(
            lambda m: log_cb({"stage": "upload", "line": str(m)})
            if log_cb else None))
        try:
            return cu.upload_file(
                client, Path(path), line=line, chunk_size=chunk_size,
                concurrency=concurrency,
                on_progress=_on_progress, cancel_event=cancel_event,
                checkpoint_dir=checkpoint_dir)
        except cu.CookieUploadError as exc:
            code = ("cancelled" if isinstance(exc, cu.CookieUploadCancelled)
                    else "upload_fatal" if getattr(exc, "code", None)
                    else "upload_failed")
            raise AdapterError(code, str(exc),
                               retryable=(code == "upload_failed")) from exc

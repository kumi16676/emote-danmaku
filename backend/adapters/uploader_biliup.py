"""biliup upload adapter (defaults to dry-run; never auto-submits in tests)."""

from __future__ import annotations

from pathlib import Path

from .common import AdapterError, emit_progress, run_process
from emote_danmaku.progress import ProgressEvent


def _upload_config(cfg: dict | None, method: str = "biliup") -> dict:
    cfg = cfg or {}
    raw = dict(cfg.get("upload") or cfg)
    raw.setdefault("method", method)
    raw.setdefault("line", "tx")
    raw.setdefault("submit", "app")
    raw.setdefault("extraFields", {"watermark": {"state": 0}})
    return {"upload": raw, **{k: v for k, v in cfg.items() if k != "upload"}}


class BiliupUploader:
    def __init__(self, exe: str | Path | None = None,
                 work_dir: str | Path | None = None):
        self.exe = Path(exe) if exe else None
        self.work_dir = Path(work_dir) if work_dir else None

    def health(self) -> dict:
        from emote_danmaku.upload import find_biliup
        try:
            exe = find_biliup(self.exe)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "available": False, "path": "",
                    "error": {"code": "tool_missing",
                              "message": str(exc), "retryable": False,
                              "raw": ""}}
        version = ""
        try:
            res = run_process([str(exe), "--version"], stage="health", timeout=10)
            version = (res.output or "").strip().splitlines()[0] if res.output else ""
        except Exception as exc:  # noqa: BLE001
            version = f"unknown ({exc})"
        return {"ok": True, "available": True, "path": str(exe),
                "version": version}

    def upload(self, folder: str | Path, config: dict | None = None, *,
               dry_run: bool = True, force: bool = False,
               hint: str | Path | None = None,
               progress_cb=None, log_cb=None, cancel_event=None) -> dict:
        from emote_danmaku.upload import UploadError, upload

        if cancel_event is not None and cancel_event.is_set():
            raise AdapterError("cancelled", "投稿已取消")
        cfg = _upload_config(config, "biliup")
        if self.exe:
            cfg["upload"]["biliupPath"] = str(self.exe)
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
            "method": result.get("method", "biliup"),
            "result": result,
            "log": logs,
        }

"""Optional rclone backup adapter."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from .common import AdapterError, ProcessResult, run_process


def find_rclone(explicit: str | Path | None = None) -> Path | None:
    cands: list[Path] = []
    if explicit:
        cands.append(Path(explicit).expanduser())
    env = os.environ.get("RCLONE_EXE", "").strip()
    if env:
        cands.append(Path(env).expanduser())
    root = Path(__file__).resolve().parents[2]
    cands += [root / "tools" / "rclone.exe", root / "tools" / "rclone"]
    for p in cands:
        if p.is_file():
            return p
    found = shutil.which("rclone")
    return Path(found) if found else None


class RcloneAdapter:
    def __init__(self, exe: str | Path | None = None):
        self.exe = find_rclone(exe)

    def health(self) -> dict:
        if not self.exe or not self.exe.is_file():
            return {"ok": False, "available": False, "path": "",
                    "error": {"code": "tool_missing",
                              "message": "找不到 rclone（可选组件）",
                              "retryable": False, "raw": ""}}
        version = ""
        try:
            res = run_process([str(self.exe), "version"], stage="health",
                              timeout=10)
            version = (res.output or "").strip().splitlines()[0] if res.output else ""
        except Exception as exc:  # noqa: BLE001
            version = f"unknown ({exc})"
        return {"ok": True, "available": True, "path": str(self.exe),
                "version": version}

    def sync(self, src: str | Path, dest: str, *, dry_run: bool = False,
             log_cb=None, progress_cb=None, cancel_event=None,
             stage: str = "backup") -> dict:
        if not self.exe or not self.exe.is_file():
            raise AdapterError("tool_missing",
                               "找不到 rclone（可选组件）", retryable=False)
        cmd = [str(self.exe), "copy", str(src), str(dest),
               "--stats", "1s", "--stats-one-line"]
        if dry_run:
            cmd.append("--dry-run")
        res: ProcessResult = run_process(
            cmd, stage=stage, log_cb=log_cb, progress_cb=progress_cb,
            cancel_event=cancel_event)
        if res.cancelled:
            raise AdapterError("cancelled", "rclone 已取消")
        if res.returncode != 0:
            raise AdapterError(
                "rclone_failed",
                f"rclone 失败（退出码 {res.returncode}）",
                retryable=True, raw="\n".join(res.tail[-20:]))
        return {"ok": True, "dry_run": bool(dry_run), "dest": dest,
                "command": cmd}

    backup = sync

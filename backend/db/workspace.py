"""Workspace directory layout and initialisation."""

from __future__ import annotations

import json
from pathlib import Path

from .db import Database
from . import repositories as repo

WORKSPACE_DIRS = (
    "recordings",
    "outputs",
    "emotes",
    ".emote-app",
    ".emote-app/logs",
    ".emote-app/temp",
    ".emote-app/temp/biliup",
    ".emote-app/secrets",
)


class WorkspaceError(RuntimeError):
    pass


def get_workspace_paths(root: str | Path) -> dict[str, Path]:
    root_path = Path(root).expanduser().resolve()
    return {
        "root": root_path,
        "recordings": root_path / "recordings",
        "outputs": root_path / "outputs",
        "emotes": root_path / "emotes",
        "app": root_path / ".emote-app",
        "db": root_path / ".emote-app" / "app.db",
        "logs": root_path / ".emote-app" / "logs",
        "temp": root_path / ".emote-app" / "temp",
        "biliup_temp": root_path / ".emote-app" / "temp" / "biliup",
        "secrets": root_path / ".emote-app" / "secrets",
    }


def _default_profile_data() -> dict:
    """Seed a sane default profile; never copy real credentials."""
    return {
        "name": "默认预设",
        "danmaku": {
            "resolution": [1920, 1080],
            "fontname": "Microsoft YaHei",
            "fontsize": 40,
            "font_size_strict": True,
            "bold": True,
            "outline": 2.0,
            "shadow": 1.0,
            "opacity": 180,
            "scrolltime": 10.0,
            "fixtime": 5.0,
        },
        "emote": {
            "emote_scale": 1.3,
            "emote_gap_tweak": 0.0,
            "max_colors": 10,
            "tolerance": 0.5,
            "unknown_emote": "text",
            "negativeTime": "skip",
            "bem_auto_fetch": True,
            "bem_query": "",
            "bem_full_scan": False,
            "enable_raw_harvest": False,
        },
        "encode": {
            "encoder": "auto",
            "preset": "medium",
            "crf": 23,
            "bitrate": "",
            "extra": "",
            "decode_hwaccel": False,
            "output_suffix": "_带表情",
        },
        "split": {
            "enabled": False,
            "mode": "duration",
            "maxSize": "16GB",
            "safetyMargin": 0.95,
            "duration": 3600,
            "probeSeconds": 30,
        },
        "upload": {
            "enabled": False,
            "dryRun": True,
            "method": "cookie",
            "line": "tx",
            "submit": "app",
            "limit": 6,
            "tid": 130,
            "tags": "",
            "source": "",
            "desc": "",
            "titleTemplate": "",
            "scheduleHour": None,
            "scheduleDays": 1,
            "coverSource": "firstframe",
            "coverAt": 1.0,
            "keepVideo": "keep",
            "retry": 3,
            "retryWait": 30,
            "extraFields": {"watermark": {"state": 0}},
        },
        "post": {
            "backup": {"enabled": False, "target": ""},
            "cleanup": {"mode": "keep"},
        },
        "schema_version": 2,
    }


def ensure_workspace_record(db: Database, root: str | Path) -> dict:
    paths = get_workspace_paths(root)
    ws = repo.upsert_workspace(db, paths["root"])
    return ws


def init_workspace(root: str | Path, *, create: bool = True) -> dict:
    """Create the workspace layout + SQLite DB and make it current."""
    root_path = Path(root).expanduser().resolve()
    if not root_path.exists():
        if not create:
            raise WorkspaceError(f"工作目录不存在：{root_path}")
        try:
            root_path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise WorkspaceError(f"无法创建工作目录：{root_path}（{exc}）") from exc
    if not root_path.is_dir():
        raise WorkspaceError(f"不是目录：{root_path}")

    paths = get_workspace_paths(root_path)
    for key in ("recordings", "outputs", "emotes", "app", "logs",
                "temp", "biliup_temp", "secrets"):
        paths[key].mkdir(parents=True, exist_ok=True)

    db = Database(paths["db"])
    repo.set_current_workspace(db, root_path)
    profile = repo.ensure_default_profile(db, _default_profile_data())
    ws = repo.get_current_workspace(db) or repo.upsert_workspace(db, root_path)
    db.close()
    return {
        "id": ws.get("id"),
        "path": str(root_path),
        "recordings": str(paths["recordings"]),
        "outputs": str(paths["outputs"]),
        "emotes": str(paths["emotes"]),
        "app": str(paths["app"]),
        "db": str(paths["db"]),
        "logs": str(paths["logs"]),
        "temp": str(paths["temp"]),
        "biliup_temp": str(paths["biliup_temp"]),
        "secrets": str(paths["secrets"]),
        "default_profile_id": profile.get("id"),
        "schema_version": profile.get("schema_version", 2),
    }


def load_workspace_config(root: str | Path) -> dict:
    """Load legacy config.json if present (used only for migration)."""
    root_path = Path(root).expanduser().resolve()
    for name in ("config.json", "config.local.json"):
        p = root_path / name
        if p.is_file():
            try:
                data = json.loads(p.read_text(encoding="utf-8-sig",
                                               errors="replace"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict):
                return data
    return {}

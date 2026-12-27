#!/usr/bin/env python3
"""Build the Python backend into a single executable sidecar for Tauri.

Usage (from the repository root)::

    pip install pyinstaller
    python desktop/sidecar/build_sidecar.py

The output is written to ``desktop/src-tauri/sidecar/emote-backend.exe`` and is
picked up by the Rust shell automatically (falls back to ``python -m backend``
when the sidecar has not been built yet).
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT_DIR = ROOT / "desktop" / "src-tauri" / "sidecar"
ENTRY = ROOT / "desktop" / "sidecar" / "backend_entry.py"


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean", "--onefile",
        "--name", "emote-backend",
        "--paths", str(ROOT),
        "--hidden-import", "backend",
        "--hidden-import", "backend.app",
        "--collect-submodules", "backend",
        "--collect-submodules", "emote_danmaku",
        str(ENTRY),
    ]
    print("运行:", " ".join(cmd))
    proc = subprocess.run(cmd, cwd=str(ROOT))
    if proc.returncode != 0:
        return proc.returncode
    suffix = ".exe" if sys.platform.startswith("win") else ""
    built = ROOT / "dist" / f"emote-backend{suffix}"
    if built.is_file():
        shutil.copy2(built, OUT_DIR / f"emote-backend{suffix}")
        print(f"已生成 Sidecar：{OUT_DIR / f'emote-backend{suffix}'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""ffmpeg / ffprobe adapter with progress events and cancellation."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from .common import AdapterError, ProcessResult, run_process

PROJECT_ROOT = Path(__file__).resolve().parents[2]

_VIDEO_SUFFIXES = (".flv", ".mp4", ".mkv", ".ts", ".m4v", ".mov")
_TS_RE = re.compile(
    r"^Dialogue:\s*([^,]*),(\d+):(\d{2}):(\d{2})\.(\d{2}),"
    r"(\d+):(\d{2}):(\d{2})\.(\d{2}),")


def find_ffmpeg(explicit: str | Path | None = None) -> Path | None:
    cands: list[Path] = []
    if explicit:
        cands.append(Path(explicit).expanduser())
    env = os.environ.get("FFMPEG_EXE", "").strip()
    if env:
        cands.append(Path(env).expanduser())
    cands += [
        PROJECT_ROOT / "tools" / "ffmpeg.exe",
        PROJECT_ROOT / "tools" / "ffmpeg" / "ffmpeg.exe",
    ]
    for p in cands:
        if p.is_file():
            return p
    found = shutil.which("ffmpeg")
    return Path(found) if found else None


def find_ffprobe(ffmpeg: str | Path | None = None,
                 explicit: str | Path | None = None) -> Path | None:
    cands: list[Path] = []
    if explicit:
        cands.append(Path(explicit).expanduser())
    env = os.environ.get("FFPROBE_EXE", "").strip()
    if env:
        cands.append(Path(env).expanduser())
    if ffmpeg:
        p = Path(ffmpeg)
        for name in ("ffprobe.exe", "ffprobe"):
            cands.append(p.with_name(name))
    cands += [
        PROJECT_ROOT / "tools" / "ffprobe.exe",
        PROJECT_ROOT / "tools" / "ffmpeg" / "ffprobe.exe",
    ]
    for c in cands:
        if c.is_file():
            return c
    found = shutil.which("ffprobe")
    return Path(found) if found else None


def _ass_filter(path: Path) -> str:
    p = str(path.resolve()).replace("\\", "/").replace(":", "\\:")
    return f"ass='{p}'"


def shift_ass(source: Path, offset: float, target: Path,
              negative_mode: str = "skip") -> Path:
    """Shift ASS timestamps back by ``offset`` seconds (for split segments)."""
    text = source.read_text(encoding="utf-8-sig", errors="replace")
    out_lines: list[str] = []
    clamp = str(negative_mode).strip().lower() == "clamp"

    def to_sec(h, m, s, cs) -> float:
        return int(h) * 3600 + int(m) * 60 + int(s) + int(cs) / 100.0

    def fmt(sec: float) -> str:
        sec = max(0.0, sec)
        h, rem = divmod(sec, 3600)
        m, s = divmod(rem, 60)
        return f"{int(h)}:{int(m):02d}:{s:05.2f}"

    for line in text.splitlines():
        m = _TS_RE.match(line)
        if not m:
            out_lines.append(line)
            continue
        start = to_sec(m.group(2), m.group(3), m.group(4), m.group(5)) - offset
        end = to_sec(m.group(6), m.group(7), m.group(8), m.group(9)) - offset
        if end <= 0 or (start < 0 and not clamp):
            continue
        rest = line[m.end():]
        out_lines.append(f"Dialogue: {m.group(1)},{fmt(start)},{fmt(end)},{rest}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(out_lines) + "\n", encoding="utf-8-sig")
    return target


class FFmpegAdapter:
    def __init__(self, exe: str | Path | None = None,
                 ffprobe: str | Path | None = None,
                 work_dir: str | Path | None = None):
        self.exe = find_ffmpeg(exe)
        self.ffprobe = find_ffprobe(self.exe, ffprobe)
        self.work_dir = Path(work_dir) if work_dir else None
        self._encoder_cache: dict[str, bool] = {}

    def list_encoders(self) -> list[str]:
        if not self.exe or not self.exe.is_file():
            return []
        try:
            proc = subprocess.run(
                [str(self.exe), "-hide_banner", "-encoders"],
                capture_output=True, text=True, errors="replace", timeout=15)
        except Exception:  # noqa: BLE001
            return []
        text = (proc.stdout or "") + (proc.stderr or "")
        return [enc for enc in ("hevc_nvenc", "hevc_qsv", "hevc_amf",
                                "libx265", "h264_nvenc", "h264_qsv",
                                "h264_amf", "libx264")
                if re.search(rf"\b{re.escape(enc)}\b", text)]

    def health(self) -> dict:
        if not self.exe or not self.exe.is_file():
            return {"ok": False, "available": False, "path": "",
                    "ffprobe": str(self.ffprobe or ""),
                    "encoders": [],
                    "error": {"code": "tool_missing",
                              "message": "找不到 ffmpeg",
                              "retryable": False, "raw": ""}}
        return {"ok": True, "available": True, "path": str(self.exe),
                "ffprobe": str(self.ffprobe or ""),
                "encoders": self.list_encoders()}

    def encoder_ok(self, encoder: str) -> bool:
        if encoder in self._encoder_cache:
            return self._encoder_cache[encoder]
        if not self.exe or not self.exe.is_file():
            self._encoder_cache[encoder] = False
            return False
        try:
            proc = subprocess.run(
                [str(self.exe), "-hide_banner", "-loglevel", "error", "-y",
                 "-f", "lavfi", "-i", "color=c=black:s=320x240:d=1:r=10",
                 "-c:v", encoder, "-f", "null", "-"],
                capture_output=True, timeout=30)
            ok = proc.returncode == 0
        except Exception:  # noqa: BLE001
            ok = False
        self._encoder_cache[encoder] = ok
        return ok

    def pick_encoder(self, wanted: str = "auto") -> str:
        wanted = (wanted or "auto").strip().lower()
        if wanted not in ("", "auto"):
            if self.encoder_ok(wanted):
                return wanted
        for enc in ("hevc_nvenc", "hevc_qsv", "hevc_amf", "libx265",
                    "h264_nvenc", "h264_qsv", "h264_amf", "libx264"):
            if self.encoder_ok(enc):
                return enc
        return "libx264"

    def probe(self, video: str | Path) -> dict:
        video = Path(video)
        if not video.is_file():
            raise AdapterError("video_not_found", f"找不到视频：{video}")
        if not self.ffprobe or not self.ffprobe.is_file():
            if not self.exe or not self.exe.is_file():
                raise AdapterError("tool_missing", "找不到 ffmpeg/ffprobe")
            raise AdapterError("tool_missing", "找不到 ffprobe")
        cmd = [str(self.ffprobe), "-v", "error", "-select_streams", "v:0",
               "-show_entries", "stream=width,height:format=duration",
               "-of", "json", str(video)]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True,
                                  errors="replace", timeout=60)
        except Exception as exc:  # noqa: BLE001
            raise AdapterError("probe_failed", f"ffprobe 失败：{exc}",
                               retryable=True, raw=str(exc)) from exc
        if proc.returncode != 0:
            raise AdapterError("probe_failed",
                               f"ffprobe 读取失败：{video}",
                               retryable=False, raw=proc.stderr[-500:])
        try:
            data = json.loads(proc.stdout or "{}")
        except ValueError as exc:
            raise AdapterError("probe_failed", "ffprobe 输出不是 JSON",
                               raw=proc.stdout[:500]) from exc
        stream = (data.get("streams") or [{}])[0]
        duration = float((data.get("format") or {}).get("duration") or 0)
        return {
            "width": int(stream.get("width") or 0),
            "height": int(stream.get("height") or 0),
            "duration": duration,
            "size": video.stat().st_size,
            "path": str(video),
        }

    @staticmethod
    def quality_args(encoder: str, cfg: dict | None) -> list[str]:
        cfg = cfg or {}
        try:
            from run_from_config import quality_args
            return list(quality_args(encoder, cfg))
        except Exception:  # noqa: BLE001
            args = ["-crf", str(cfg.get("crf", 23))]
            preset = str(cfg.get("preset") or "medium")
            if preset:
                args += ["-preset", preset]
            return args

    def build_command(self, video: str | Path, ass: str | Path,
                      output: str | Path, *, config: dict | None = None,
                      encoder: str | None = None,
                      start: float | None = None,
                      length: float | None = None) -> list[str]:
        if not self.exe or not self.exe.is_file():
            raise AdapterError("tool_missing", "找不到 ffmpeg")
        cfg = config or {}
        enc = encoder or self.pick_encoder(str(cfg.get("encoder") or "auto"))
        cmd = [str(self.exe), "-hide_banner", "-y"]
        if cfg.get("decode_hwaccel"):
            cmd += ["-hwaccel", "auto"]
        if start is not None:
            cmd += ["-ss", f"{start:.3f}"]
        if length is not None:
            cmd += ["-t", f"{length:.3f}"]
        cmd += ["-i", str(video), "-vf", _ass_filter(Path(ass)),
                "-c:v", enc, *self.quality_args(enc, cfg)]
        extra = str(cfg.get("extra") or "").strip()
        if extra:
            cmd += extra.split()
        if enc.startswith("hevc") or enc == "libx265":
            cmd += ["-tag:v", "hvc1"]
        cmd += ["-c:a", "copy", str(output)]
        return cmd

    def encode(self, video: str | Path, ass: str | Path,
               output: str | Path, *, config: dict | None = None,
               encoder: str | None = None,
               start: float | None = None, length: float | None = None,
               progress_cb=None, log_cb=None, cancel_event=None,
               stage: str = "burn") -> dict:
        video = Path(video)
        out = Path(output)
        out.parent.mkdir(parents=True, exist_ok=True)
        enc = encoder or self.pick_encoder(
            str((config or {}).get("encoder") or "auto"))
        cmd = self.build_command(video, ass, out, config=config, encoder=enc,
                                 start=start, length=length)
        started = time.time()
        res: ProcessResult = run_process(
            cmd, stage=stage, log_cb=log_cb, progress_cb=progress_cb,
            cancel_event=cancel_event, parse_ffmpeg=True)
        if res.cancelled:
            raise AdapterError("cancelled", "ffmpeg 已取消", retryable=False,
                               raw="\n".join(res.tail[-10:]))
        if res.returncode != 0:
            raise AdapterError(
                "ffmpeg_failed",
                f"ffmpeg 失败（退出码 {res.returncode}）",
                retryable=True, raw="\n".join(res.tail[-20:]))
        return {"ok": True, "output": str(out), "encoder": enc,
                "command": cmd,
                "elapsed_sec": round(time.time() - started, 3)}

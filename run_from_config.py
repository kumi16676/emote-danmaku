"""Batch-friendly entry point: reads ``config.json`` and runs the whole pipeline.

The Windows batch files (``一键出片.bat`` etc.) call this so that users can edit
one JSON file instead of remembering command line flags.

    python run_from_config.py <video-or-xml> [--config config.json] [--mode burn|ass|fetch]

Modes
-----
burn   video -> ASS -> emote ASS -> mp4   (default; needs a video)
ass    XML   -> ASS -> emote ASS          (no encoding, for handing to an editor)
fetch  refresh the emote library from the room in the config
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

try:
    import PIL  # noqa: F401
except ImportError:
    raise SystemExit(
        "缺少 Pillow（表情转矢量图需要它）。\n"
        f"当前 Python：{sys.executable}\n"
        "请执行：  \"%s\" -m pip install pillow\n"
        "或把带 Pillow 的便携版 Python 放到本目录的 python\\ 下。"
        % sys.executable)

from emote_danmaku.ass import RenderOptions, TextMetrics, read_ass, transform  # noqa: E402
from emote_danmaku.library import EmoteLibrary  # noqa: E402
from emote_danmaku.progress import (ask_yes_no, pause,  # noqa: E402
                                    run_with_progress)
from emote_danmaku.xmlfile import harvest_emotes  # noqa: E402

DF_NAME = "DanmakuFactory.exe"
VIDEO_SUFFIXES = (".flv", ".mp4", ".mkv", ".ts", ".m4v")
XML_SUFFIXES = (".xml",)


# --------------------------------------------------------------------------
# config
# --------------------------------------------------------------------------

def load_config(path: Path) -> dict:
    """读取配置；若同目录有 ``config.local.json``，用它覆盖同名键。

    这样仓库里的 ``config.json`` 可以是干净的模板（不含 cookie），
    真实凭据放在 ``config.local.json``（已在 .gitignore 中）。
    """
    if not path.is_file():
        raise SystemExit(f"找不到配置文件：{path}")
    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"配置文件格式有误（第 {exc.lineno} 行）：{exc.msg}\n{path}")

    local = path.with_name("config.local.json")
    if local.is_file() and local.resolve() != path.resolve():
        try:
            override = json.loads(local.read_text(encoding="utf-8-sig", errors="replace"))
        except json.JSONDecodeError as exc:
            raise SystemExit(f"config.local.json 格式有误（第 {exc.lineno} 行）：{exc.msg}")
        if isinstance(override, dict):
            for k, v in override.items():
                if not k.startswith("_"):
                    data[k] = v
    return data


def cfg_get(cfg: dict, key: str, default=None):
    value = cfg.get(key, default)
    if isinstance(value, str) and not value.strip():
        return default
    return value



def _resolve_bem_cookie(cfg: dict) -> str:
    """bem 用哪个 cookie：环境变量 > config.cookie > biliup cookies.json。

    现在主要走 biliup 的 cookies.json —— 那是扫码登录得到的，比浏览器
    导出的串稳定得多，用户只要跑过一次 登录.bat 就不用再管 cookie。
    """
    env = os.environ.get("BILIBILI_COOKIE", "").strip()
    if env:
        return env
    try:
        from emote_danmaku.bem import resolve_cookie
    except ImportError:
        return str(cfg.get("cookie") or "").strip()
    got, _source = resolve_cookie(cfg)
    return got


def resolve_path(cfg: dict, value: str | None, default: str) -> Path:
    """Relative paths are resolved against the config file's folder."""
    text = (value or default).strip()
    p = Path(text)
    return p if p.is_absolute() else (ROOT / p)


def find_python(cfg: dict) -> str:
    explicit = (cfg.get("python") or "").strip()
    if explicit:
        return explicit
    local = ROOT / "python" / "python.exe"
    if local.exists():
        return str(local)
    return sys.executable or "python"


def find_tool(name: str) -> Path | None:
    for candidate in (ROOT / name, ROOT / "tools" / name, ROOT / "tools" / "DanmakuFactory" / name):
        if candidate.exists():
            return candidate
    found = shutil.which(name)
    return Path(found) if found else None


def find_ffmpeg() -> str:
    exe = find_tool("ffmpeg.exe") or find_tool("ffmpeg")
    if not exe:
        raise SystemExit("找不到 ffmpeg.exe。请把它放在脚本目录，或加进 PATH。")
    return str(exe)


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def log(msg: str = "") -> None:
    print(msg, flush=True)


def ass_filter(path: Path) -> str:
    """Build an ``ass=`` filter value for ffmpeg."""
    p = str(path.resolve()).replace("\\", "/").replace(":", "\\:")
    return f"ass='{p}'"


def shifted_ass(source: Path, offset: float, target: Path,
                stats: dict | None = None, negative_mode: str = "skip") -> Path:
    """Write a copy of ``source`` with every timestamp moved back by ``offset``.

    When a recording is split, each segment is decoded from ``offset`` in the
    original timeline but ffmpeg's output clock starts at zero.  Shifting the
    subtitle file is more reliable than ``-itsoffset`` because libass resolves
    timings against the frame PTS, and the ``\\move`` trajectories must be
    recomputed from the new zero point anyway.

    Entries that would start before 0 are handled per ``negative_mode``:
    ``skip`` drops them (video timeline wins), ``clamp`` pulls them to 0.
    """
    text = source.read_text(encoding="utf-8-sig", errors="replace")
    out_lines: list[str] = []
    ts = re.compile(r"^Dialogue:\s*([^,]*),(\d+):(\d{2}):(\d{2})\.(\d{2}),"
                    r"(\d+):(\d{2}):(\d{2})\.(\d{2}),")

    if stats is None:
        stats = {}
    stats.setdefault("kept", 0)
    stats.setdefault("dropped_negative", 0)
    clamp = str(negative_mode).strip().lower() == "clamp"

    def to_sec(h, m, s, cs) -> float:
        return int(h) * 3600 + int(m) * 60 + int(s) + int(cs) / 100.0

    def fmt(sec: float) -> str:
        sec = max(0.0, sec)
        h, rem = divmod(sec, 3600)
        m, s = divmod(rem, 60)
        return f"{int(h)}:{int(m):02d}:{s:05.2f}"

    for line in text.splitlines():
        m = ts.match(line)
        if not m:
            out_lines.append(line)
            continue
        start = to_sec(m.group(2), m.group(3), m.group(4), m.group(5)) - offset
        end = to_sec(m.group(6), m.group(7), m.group(8), m.group(9)) - offset
        if end <= 0 or (start < 0 and not clamp):
            # 这一段开始前就结束了，或者起点落在负时间：跳过
            stats["dropped_negative"] += 1
            continue
        stats["kept"] += 1
        rest = line[m.end():]
        out_lines.append(f"Dialogue: {m.group(1)},{fmt(start)},{fmt(end)},{rest}")
    target.write_text("\n".join(out_lines) + "\n", encoding="utf-8-sig")
    return target


def run_cmd(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    if proc.returncode != 0:
        raise SystemExit(f"命令失败（{proc.returncode}）：\n{' '.join(cmd)}\n"
                         f"{(proc.stderr or '')[-1200:]}")


def probe_size(ffmpeg: str, video: Path) -> tuple[int, int]:
    ffprobe = str(Path(ffmpeg).with_name("ffprobe.exe"))
    if not Path(ffprobe).exists():
        ffprobe = shutil.which("ffprobe") or "ffprobe"
    proc = subprocess.run(
        [ffprobe, "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height", "-of", "json", str(video)],
        capture_output=True, text=True, errors="replace")
    if proc.returncode == 0:
        try:
            s = (json.loads(proc.stdout or "{}").get("streams") or [{}])[0]
            if s.get("width") and s.get("height"):
                return int(s["width"]), int(s["height"])
        except Exception:
            pass
    return 1920, 1080


def probe_duration(ffmpeg: str, video: Path) -> float:
    """Total duration in seconds (0.0 when it cannot be read)."""
    ffprobe = str(Path(ffmpeg).with_name("ffprobe.exe"))
    if not Path(ffprobe).exists():
        ffprobe = shutil.which("ffprobe") or "ffprobe"
    proc = subprocess.run(
        [ffprobe, "-v", "error", "-show_entries", "format=duration",
         "-of", "json", str(video)],
        capture_output=True, text=True, errors="replace")
    if proc.returncode == 0:
        try:
            return float((json.loads(proc.stdout or "{}").get("format") or {})
                         .get("duration") or 0.0)
        except Exception:
            pass
    return 0.0


# --------------------------------------------------------------------------
# 投稿体积控制：先试压一小段，按实测码率推算全长，超过上限就自动切分
# --------------------------------------------------------------------------

GB = 1024 ** 3
MB = 1024 ** 2


def parse_size(text) -> int:
    """``"16GB"`` / ``"16000MB"`` / ``"17179869184"`` -> bytes (0 when empty)."""
    if text is None:
        return 0
    if isinstance(text, (int, float)):
        return int(text)
    s = str(text).strip().upper().replace(" ", "")
    if not s:
        return 0
    mult = 1
    for suffix, factor in (("TB", 1024 * GB), ("GB", GB), ("G", GB),
                           ("MB", MB), ("M", MB), ("KB", 1024), ("K", 1024),
                           ("B", 1)):
        if s.endswith(suffix):
            s = s[: -len(suffix)]
            mult = factor
            break
    try:
        return int(float(s) * mult)
    except ValueError:
        return 0


def format_size(num_bytes: float) -> str:
    if num_bytes >= GB:
        return f"{num_bytes / GB:.2f} GB"
    if num_bytes >= MB:
        return f"{num_bytes / MB:.1f} MB"
    return f"{num_bytes / 1024:.0f} KB"


def format_duration(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def split_settings(cfg: dict) -> dict:
    """Normalise the ``split`` block of config.json into plain values."""
    raw = cfg.get("split") or {}
    if not isinstance(raw, dict):
        raw = {}
    mode = str(raw.get("mode", "size") or "size").strip().lower()
    if mode not in ("size", "duration"):
        mode = "size"
    limit = parse_size(raw.get("maxSize", "16GB")) or 16 * GB
    # leave a safety margin: encoders overshoot slightly and containers add overhead
    margin = float(raw.get("safetyMargin", 0.95) or 0.95)
    margin = min(1.0, max(0.5, margin))
    return {
        "enabled": bool(raw.get("enabled", False)),
        "mode": mode,
        "max_size": limit,
        "target_size": int(limit * margin),
        "duration": float(raw.get("duration", 0) or 0),
        "probe_seconds": int(raw.get("probeSeconds", 30) or 30),
        "margin": margin,
    }


def estimate_output(ffmpeg: str, video: Path, cfg: dict, encoder: str,
                    duration: float, opts: dict) -> int:
    """Encode a short sample and extrapolate to the full length.

    A CRF/CQ encode has no predictable bitrate, so guessing from settings alone
    is unreliable.  Encoding ``probe_seconds`` of real footage and measuring the
    result gives a much better number for the whole recording.
    """
    sample = max(3, min(int(opts.get("probe_seconds", 30)), 120))
    if duration and duration < sample:
        sample = max(3, int(duration))
    tmp = Path(tempfile.gettempdir()) / f"_ed_probe_{os.getpid()}.mp4"
    # start a little way in: the opening seconds are often static
    seek = min(max(0.0, duration * 0.25), max(0.0, duration - sample))
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
           "-ss", f"{seek:.2f}", "-t", str(sample), "-i", str(video),
           "-c:v", encoder, *quality_args(encoder, cfg)]
    if encoder.startswith("hevc") or encoder == "libx265":
        cmd += ["-tag:v", "hvc1"]
    cmd += ["-an", str(tmp)]
    try:
        log(f"      试压 {sample} 秒以估算体积…")
        proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
        if proc.returncode != 0 or not tmp.exists():
            log(f"      试压失败，改用码率粗估：{(proc.stderr or '')[-200:]}")
            return 0
        size = tmp.stat().st_size
        if not duration or sample <= 0:
            return size
        return int(size / sample * duration)
    finally:
        tmp.unlink(missing_ok=True)


def plan_split(cfg: dict, ffmpeg: str, video: Path, encoder: str,
               duration: float, opts: dict) -> list[tuple[float, float]]:
    """Return ``[(start, length), ...]`` segments, or ``[]`` for one full run."""
    if not opts["enabled"]:
        return []
    if duration <= 0:
        log("      读不到视频时长，跳过切分")
        return []

    log("")
    log("[投稿体积检查]")
    log(f"      上限 {format_size(opts['max_size'])}"
        f"（留 {opts['margin'] * 100:.0f}% 余量 -> "
        f"{format_size(opts['target_size'])}）")

    if opts["mode"] == "duration":
        seg = opts["duration"]
        if seg <= 0:
            log("      split.duration 未设置，跳过切分")
            return []
        count = int(math.ceil(duration / seg))
        log(f"      按 时长 {format_duration(seg)} 切分 -> {count} 段")
        return [(i * seg, min(seg, duration - i * seg)) for i in range(count)]

    # size mode: measure, then decide
    estimate = estimate_output(ffmpeg, video, cfg, encoder, duration, opts)
    if estimate <= 0:
        log("      估算失败，不做切分（可改用 mode=duration）")
        return []
    log(f"      预计成片 {format_size(estimate)}（{format_duration(duration)}）")

    if estimate <= opts["target_size"]:
        log("      未超过上限，无需切分")
        return []

    count = int(math.ceil(estimate / opts["target_size"]))
    seg = duration / count
    log(f"      超过上限，自动切分为 {count} 段，每段约 {format_duration(seg)}")
    return [(i * seg, min(seg, duration - i * seg)) for i in range(count)]


def df_args(cfg: dict, resolution: str) -> list[str]:
    """Translate config.json keys into DanmakuFactory CLI flags.

    ``msgboxSize`` / ``msgboxPos`` accept either ``[380, 650]`` (DanmakuFactory's
    own config format) or ``"380x650"``.
    """
    args: list[str] = ["-r", resolution]

    # Plain ``key=value`` flags: config key -> DanmakuFactory option.
    # Kept in the documented order so ``--help`` output stays easy to compare.
    mapping = {
        "fontname": "-N",
        "fontsize": "-S",
        "scrolltime": "-s",
        "fixtime": "-f",
        "density": "-d",
        "lineSpacing": "--line-spacing",
        "topMargin": "--top-margin",
        "bottomMargin": "--bottom-margin",
        "opacity": "-O",
        "outline": "-L",
        "outlineBlur": "--outline-blur",
        "outlineOpacity": "--outline-opacity",
        "shadow": "-D",
        "displayarea": "--displayarea",
        "scrollarea": "--scrollarea",
        "statmode": "--statmode",
        "msgboxFontSize": "--msgboxfontsize",
        "msgboxDuration": "--msgboxduration",
        "giftMinPrice": "--giftminprice",
        "blacklist": "--blacklist",
    }
    for key, flag in mapping.items():
        value = cfg.get(key)
        if value is None or value == "":
            continue
        if isinstance(value, (list, tuple)):
            value = "-".join(str(v) for v in value)
        args += [flag, str(value)]

    # Boolean switches: only emitted when the value is explicitly set.
    for key, flag in (
        ("bold", "-B"),
        ("showUsernames", "--showusernames"),
        ("showMsgbox", "--showmsgbox"),
        ("saveBlocked", "--saveblocked"),
        ("blacklistRegex", "--blacklist-regex"),
    ):
        value = cfg.get(key)
        if value is not None:
            args += [flag, "true" if value else "false"]

    # Validity-only switches (no value): emit when true.
    for key, flag in (
        ("fontSizeStrict", "--font-size-strict"),
        ("fontSizeNorm", "--font-size-norm"),
        ("ignoreWarnings", "--ignore-warnings"),
        ("force", "--force"),
    ):
        if cfg_get(cfg, key, False):
            args.append(flag)

    size = _pair(cfg.get("msgboxSize"))
    if size:
        args += ["--msgboxsize", size]
    pos = _pair(cfg.get("msgboxPos"))
    if pos:
        args += ["--msgboxpos", pos]
    blocks = cfg.get("blockmode") or []
    if blocks:
        args += ["-b", "-".join(str(b) for b in blocks)]

    # DanmakuFactory normally rescales each comment by its XML font size (25),
    # so the ASS style says 40 while libass draws ~29px glyphs.  That mismatch
    # makes every width we measure (for emote placement) too large, so strict
    # font size is on by default; ``fontSizeStrict: false`` disables it.
    if cfg_get(cfg, "fontSizeStrict", cfg_get(cfg, "font_size_strict", True)):
        if "--font-size-strict" not in args:
            args.append("--font-size-strict")
    return args


def _pair(value) -> str:
    """Normalise ``[380, 650]`` / ``"380x650"`` / ``"380,650"`` to ``380x650``."""
    if not value:
        return ""
    if isinstance(value, (list, tuple)) and len(value) >= 2:
        return f"{value[0]}x{value[1]}"
    text = str(value).strip().replace(",", "x").replace(" ", "")
    return text


def config_resolution(cfg: dict) -> str:
    """``[1920, 1080]`` or ``"1920x1080"`` or ``"auto"``."""
    value = cfg_get(cfg, "resolution", "auto")
    if isinstance(value, (list, tuple)) and len(value) >= 2:
        return f"{value[0]}x{value[1]}"
    return str(value or "auto")


_RECORD_NAME_RE = re.compile(
    r"^录制-(?P<room>\d+)-(?P<date>\d{8})-(?P<time>\d{6})-(?P<ms>\d+)-(?P<title>.*)$")


def parse_record_stamp(path: Path) -> dict | None:
    """从录播姬的文件名里拆出房间号/日期/时刻/毫秒/标题。

    ``录制-12345-20261211-231629-256-示例直播标题`` ->
    ``{"room": "12345", "date": "20261211", "time": "231629",
       "ms": "256", "title": "示例直播标题", "seconds": 83789.256}``
    """
    m = _RECORD_NAME_RE.match(path.stem)
    if not m:
        return None
    hh = m.group("time")[:2]
    mm = m.group("time")[2:4]
    ss = m.group("time")[4:]
    try:
        seconds = (int(hh) * 3600 + int(mm) * 60 + int(ss)
                   + int(m.group("ms")) / 1000.0)
    except ValueError:
        return None
    return {
        "room": m.group("room"),
        "date": m.group("date"),
        "time": m.group("time"),
        "ms": m.group("ms"),
        "title": m.group("title"),
        "seconds": seconds,
    }


def find_matching_xml(video: Path) -> tuple[Path | None, float]:
    """给视频找对应的弹幕 XML，返回 ``(xml 路径, 需要偏移的秒数)``。

    规则（按优先级）：

    1. 先看同目录里**所有** ``*.xml``，只保留「房间号 + 日期」与视频一致的
       —— 即**同一天**的弹幕文件；
    2. 在同一天的候选里挑**时间戳与视频最接近**的那个（同名的天然是差值 0，
       自然胜出；同名缺失时就会匹配到时间戳不同的那份）；
    3. 标题也要求一致，避免把同一天不同场次配错。

    偏移方向：``video_start - xml_start``。弹幕时间轴以 xml 起点为零，
    所以要把弹幕整体往后推这么多秒，才能和视频对上。
    """
    vinfo = parse_record_stamp(video)
    if vinfo is None:
        # 文件名不是录播姬格式，只能严格同名
        exact = video.with_suffix(".xml")
        return (exact, 0.0) if exact.is_file() else (None, 0.0)

    best = None
    for cand in video.parent.glob("*.xml"):
        cinfo = parse_record_stamp(cand)
        if cinfo is None:
            continue
        # 必须同一天、同房间、同标题
        if (cinfo["room"] != vinfo["room"]
                or cinfo["date"] != vinfo["date"]
                or cinfo["title"] != vinfo["title"]):
            continue
        delta = vinfo["seconds"] - cinfo["seconds"]
        # 优先「差值最小」；差值相同时优先文件更大（弹幕更全）的那个
        score = (abs(delta), -cand.stat().st_size)
        if best is None or score < best[0]:
            best = (score, cand, delta)

    if best is None:
        return None, 0.0
    return best[1], best[2]


def find_xml_chunks(video: Path,
                    duration: float | None = None) -> list[tuple[Path, float]]:
    """Find all danmaku XML chunks that belong to one complete video.

    Returns ``[(xml_path, offset_seconds), ...]`` sorted by chunk start.  Each
    chunk's ``p`` / ``ts`` values are relative to that chunk's own start, so
    ``offset = chunk_start - video_start`` is what must be added to put every
    chunk on the video timeline.

    When the video duration is known, only chunks whose actual event range
    overlaps ``[video_start, video_end]`` are kept.  This cleanly separates a
    complete recording from earlier/later streams in the same directory that
    happen to share the room id, date and title.  Without a duration we fall
    back to the old "closest chunk wins" anchor and take it plus every later
    same-session chunk.
    """
    info = parse_record_stamp(video)
    if info is None:
        exact = video.with_suffix(".xml")
        return [(exact, 0.0)] if exact.is_file() else []

    v_start = info["seconds"]
    candidates: list[tuple[Path, float]] = []
    for cand in video.parent.glob("*.xml"):
        cinfo = parse_record_stamp(cand)
        if cinfo is None:
            continue
        if (cinfo["room"] != info["room"]
                or cinfo["date"] != info["date"]
                or cinfo["title"] != info["title"]):
            continue
        candidates.append((cand, cinfo["seconds"]))
    if not candidates:
        return []
    candidates.sort(key=lambda item: (item[1], -item[0].stat().st_size))

    if duration and duration > 0:
        try:
            import shift_xml as sx
        except ImportError:
            sx = None
        if sx is not None:
            v_end = v_start + duration
            overlapping: list[tuple[Path, float]] = []
            for cand, c_start in candidates:
                try:
                    text = cand.read_text(encoding="utf-8-sig", errors="replace")
                except OSError:
                    continue
                span = sx.time_span(text)
                if span is None:
                    continue
                if c_start + span[1] <= v_start or c_start + span[0] >= v_end:
                    continue
                overlapping.append((cand, c_start - v_start))
            if overlapping:
                return overlapping

    anchor_idx = min(
        range(len(candidates)),
        key=lambda i: (abs(candidates[i][1] - v_start),
                       -candidates[i][0].stat().st_size))
    anchor_start = candidates[anchor_idx][1]
    v_end = v_start + duration if duration and duration > 0 else None
    chosen: list[tuple[Path, float]] = []
    for idx, (cand, c_start) in enumerate(candidates):
        if idx != anchor_idx:
            if c_start < anchor_start:
                continue
            if v_end is not None and c_start >= v_end:
                continue
        chosen.append((cand, c_start - v_start))
    return chosen


def prepare_xml(video: Path, log=print,
                duration: float | None = None) -> Path:
    """返回一份时间轴已对齐视频的 xml，原弹幕分块不会被修改。

    只匹配到一个 XML 时保持原行为：同名直接用，时间戳不同就偏移后写到
    ``.aligned.xml``。同一场直播有多个 XML 分块时，各分块先按自己的起点
    对齐到视频时间轴，再按时间排序合并到 ``<视频名>.merged.xml``。
    """
    chunks = find_xml_chunks(video, duration=duration)
    if not chunks:
        raise SystemExit(f"在视频同目录没找到对应的弹幕 XML：{video.stem}.xml")

    try:
        import shift_xml as sx
    except ImportError:
        raise SystemExit("需要 shift_xml.py 才能自动对齐或合并弹幕。")

    if len(chunks) == 1:
        # Keep the original single-file behaviour.  A lone chunk is only
        # handled separately here so existing recordings keep working as before.
        xml, _offset = chunks[0]
        _matched, delta = find_matching_xml(video)
        if abs(delta) < 0.001:
            return xml

        log(f"      弹幕时间戳与视频不一致，自动偏移 {delta:+.3f} 秒")
        log(f"        视频 {video.name}")
        log(f"        弹幕 {xml.name}")

        text = xml.read_text(encoding="utf-8-sig", errors="replace")
        new_text, stats = sx.shift_xml(text, delta, drop_negative=False)
        out = xml.with_name(f"{xml.stem}.aligned{xml.suffix}")
        out.write_text(new_text, encoding="utf-8-sig")
        log(f"        已生成 {out.name}（{stats.get('shifted', 0)} 条已调整）")
        return out

    log(f"      发现 {len(chunks)} 个弹幕分块，按各自起点对齐到视频时间轴后合并：")
    parts: list[tuple[str, float]] = []
    for xml, offset in chunks:
        text = xml.read_text(encoding="utf-8-sig", errors="replace")
        parts.append((text, offset))
        log(f"        {xml.name}  ({offset:+.3f}s)")

    merged, stats = sx.merge_xml_parts(parts, drop_negative=True)
    out = video.with_name(f"{video.stem}.merged.xml")
    out.write_text(merged, encoding="utf-8-sig")
    if stats.get("dropped_negative"):
        log(f"        视频开始前的 {stats['dropped_negative']} 条已丢弃")
    span = ""
    if stats.get("min_time") is not None and stats.get("max_time") is not None:
        span = (f"，时间范围 {sx.format_time(stats['min_time'])}"
                f" ~ {sx.format_time(stats['max_time'])}")
    log(f"        已生成 {out.name}（{stats['events']} 条{span}）")
    return out


def find_sidecar(target: Path, suffixes) -> Path | None:
    for suffix in suffixes:
        candidate = target.with_suffix(suffix)
        if candidate.exists():
            return candidate
    return None


# --------------------------------------------------------------------------
# modes
# --------------------------------------------------------------------------

def do_fetch(cfg: dict) -> int:
    lib = EmoteLibrary(resolve_path(cfg, cfg.get("library"), "emotes"))
    room = cfg_get(cfg, "room_id")
    if not room:
        raise SystemExit("配置里的 room_id 是空的，没法更新表情包。")
    cookie = _resolve_bem_cookie(cfg)
    if not cookie:
        raise SystemExit("配置里的 cookie 是空的。\n"
                         "要拉直播间表情包，必须填 B 站 Cookie（至少含 SESSDATA）。")
    log(f"正在从直播间 {room} 拉取表情包 ...")
    res = lib.fetch_room_pack(int(room), cookie=cookie)
    log(f"完成：新增 {res['added']}，已存在 {res['updated']}，失败 {res['failed']}")
    log(f"表情库现有 {len(lib)} 个：{lib.root}")
    return 0


def is_ascii_path(path: Path) -> bool:
    try:
        str(path).encode("ascii")
        return True
    except UnicodeEncodeError:
        return False


def handle_negative_entries(text: str, mode: str = "skip") -> tuple[str, int]:
    """Deal with ``<d>`` / ``<gift>`` / ``<sc>`` / ``<guard>`` recorded before 0s.

    DanmakuFactory silently clamps a negative timestamp to 0, so every comment
    recorded before the video's first frame would pile onto 0:00:00 and flash by
    all at once.  Two behaviours are configurable:

    * ``skip``  — drop them (the video's timeline is the authority);
    * ``clamp`` — rewrite to 0, so they show up at the very start.
    """
    tags = ("d", "gift", "guard", "sc")
    elem = re.compile(
        r'<(?P<tag>' + "|".join(tags) + r')\b(?P<attrs>[^>]*?)>'
        r'(?P<body>.*?)</(?P=tag)>'
        r'|<(?P<self>' + "|".join(tags) + r')\b(?P<self_attrs>[^>]*?)/>',
        re.S,
    )
    p_attr = re.compile(r'\bp="(?P<v>[^"]*)"')
    ts_attr = re.compile(r'\bts="(?P<v>[^"]*)"')
    mode = (mode or "skip").strip().lower()
    if mode not in ("skip", "clamp"):
        mode = "skip"
    touched = 0

    def handle(m: re.Match) -> str:
        nonlocal touched
        attrs = m.group("attrs")
        if attrs is None:
            attrs = m.group("self_attrs") or ""
        pm = p_attr.search(attrs)
        tm = ts_attr.search(attrs)
        if pm:
            fields = pm.group("v").split(",")
            try:
                if float(fields[0]) >= 0:
                    return m.group(0)
            except ValueError:
                return m.group(0)
            touched += 1
            if mode == "skip":
                return ""
            fields[0] = "0.000"
            new_attrs = attrs[:pm.start()] + f'p="{",".join(fields)}"' + attrs[pm.end():]
        elif tm:
            try:
                if float(tm.group("v")) >= 0:
                    return m.group(0)
            except ValueError:
                return m.group(0)
            touched += 1
            if mode == "skip":
                return ""
            new_attrs = attrs[:tm.start()] + 'ts="0.000"' + attrs[tm.end():]
        else:
            return m.group(0)

        tag = m.group("tag") or m.group("self")
        if m.group("self"):
            return f"<{tag}{new_attrs}/>"
        return f"<{tag}{new_attrs}>{m.group('body')}</{tag}>"

    return elem.sub(handle, text), touched


def run_danmaku_factory(df: Path, xml: Path, out_ass: Path, cfg: dict,
                        resolution: str) -> None:
    """Run DanmakuFactory, working around its non-ASCII path bug.

    DanmakuFactory 1.70 decodes its argv through the ANSI code page, so any
    Chinese path arrives mangled and it fails with ``ERROR [code wa100] Failed
    to create file``.  Feeding it ASCII-only temp names is the reliable fix;
    the result is then moved to the requested location.
    """
    # 处理负时间戳：DanmakuFactory 会把它们夹到 0，全挤在开头
    src_text = xml.read_text(encoding="utf-8-sig", errors="replace")
    neg_mode = str(cfg_get(cfg, "negativeTime", "skip")).strip().lower()
    cleaned, touched = handle_negative_entries(src_text, neg_mode)
    if touched:
        if neg_mode == "clamp":
            log(f"      {touched} 条负时间戳已归零（配置 negativeTime=clamp）")
        else:
            log(f"      跳过 {touched} 条负时间戳的弹幕/礼物（以视频时间为主）")
        xml = xml.with_name(f"{xml.stem}.noNeg{xml.suffix}")
        xml.write_text(cleaned, encoding="utf-8-sig")

    if is_ascii_path(xml) and is_ascii_path(out_ass):
        run_cmd([str(df), "-o", "ass", str(out_ass), "-i", "xml", str(xml),
                 *df_args(cfg, resolution), "--ignore-warnings", "--force"])
        return

    # plain mkdir: tempfile.mkdtemp creates 0700 dirs that some sandboxes refuse
    scratch = ROOT / f"_df_tmp_{os.getpid()}_{int(time.time() * 1000) % 100000}"
    scratch.mkdir(parents=True, exist_ok=True)
    try:
        tmp_xml = scratch / "input.xml"
        tmp_ass = scratch / "output.ass"
        shutil.copyfile(xml, tmp_xml)
        run_cmd([str(df), "-o", "ass", str(tmp_ass), "-i", "xml", str(tmp_xml),
                 *df_args(cfg, resolution), "--ignore-warnings", "--force"])
        if not tmp_ass.exists():
            raise SystemExit("ASS 生成失败（DanmakuFactory 未输出文件）。")
        out_ass.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(tmp_ass), str(out_ass))
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def build_ass(cfg: dict, xml: Path, video: Path | None) -> tuple[Path, Path]:
    """XML -> plain ASS -> emote ASS. Returns (plain, emote)."""
    ffmpeg = find_ffmpeg()
    df = find_tool(DF_NAME)
    if not df:
        raise SystemExit(f"找不到 {DF_NAME}。请把它放在脚本目录，或 tools/ 下。")

    resolution = config_resolution(cfg)
    if resolution.lower() in ("auto", ""):
        resolution = f"{probe_size(ffmpeg, video)[0]}x{probe_size(ffmpeg, video)[1]}" \
            if video else "1920x1080"

    plain = xml.with_suffix(".danmaku.ass")
    log(f"[1/3] 生成 ASS 字幕（{resolution}）...")
    if not is_ascii_path(xml):
        log("      路径含中文，已自动改用 ASCII 临时名调用 DanmakuFactory")
    run_danmaku_factory(df, xml, plain, cfg, resolution)
    if not plain.exists():
        raise SystemExit("ASS 生成失败，请检查 XML 是否损坏。")
    log("      字幕生成成功")

    lib = EmoteLibrary(resolve_path(cfg, cfg.get("library"), "emotes"))
    log(f"[2/3] 注入表情（表情库 {len(lib)} 个）...")
    doc = read_ass(plain)
    doc, stats = transform(doc, lib, TextMetrics(), _render_options(cfg))
    emote_ass = xml.with_suffix(".emote.ass")
    emote_ass.write_text(doc.to_text(), encoding="utf-8-sig")
    log(f"      绘制表情 {stats.emotes} 个（{stats.layers} 色层），"
        f"处理弹幕 {stats.events} 条")

    if stats.missing:
        log("")
        log("!" * 62)
        log(f"  有 {len(stats.missing)} 种表情没收录，共 {stats.missing_total} 处（全部列出）")
        log("!" * 62)
        ranked = sorted(stats.missing.items(), key=lambda kv: (-kv[1], kv[0]))
        width = max(len(t) for t, _ in ranked)
        for token, count in ranked:
            log(f"    {token:<{width}}  x{count}")
        log("")

        # 先尝试用 bem 自动补齐：bem 能列出 B 站全部表情包的逐条表情，
        # 正好覆盖房间接口拿不到的（别家粉丝牌、活动表情等）。
        if cfg_get(cfg, "bem_auto_fetch", True):
            missing_tokens = [t for t, _ in ranked]
            fetched = _try_bem_fetch(cfg, lib, missing_tokens)
            if fetched and fetched.added:
                log(f"  已自动补下载 {len(fetched.added)} 个，正在重新生成 ASS…")
                # 表情库变了，需要重跑一遍注入
                doc = read_ass(plain)
                doc, stats = transform(doc, lib, TextMetrics(),
                                       _render_options(cfg))
                emote_ass.write_text(doc.to_text(), encoding="utf-8-sig")
                log(f"      绘制表情 {stats.emotes} 个（{stats.layers} 色层），"
                    f"处理弹幕 {stats.events} 条")
            if fetched and fetched.missing:
                log("")
                log(f"  B 站表情库里也没有这 {len(fetched.missing)} 个（已跳过，"
                    f"将显示为文字）：")
                mw = max(len(t) for t in fetched.missing)
                for token in fetched.missing:
                    log(f"    {token:<{mw}}")
                log("")
            if fetched and fetched.failed:
                log(f"  下载失败 {len(fetched.failed)} 个（将显示为文字）："
                    + "、".join(fetched.failed[:8]))
                log("")

        if stats.missing:
            lib_path = resolve_path(cfg, cfg.get("library"), "emotes")
            log(f"  仍有 {len(stats.missing)} 种没收录。把图片放进：{lib_path}")
            log("  （子文件夹也会被扫描，文件名就是表情名，例如  示例主播_偷笑.png）")
            log("")
            if not ask_yes_no("  仍然继续压制吗？（未收录的会显示成 [名字] 文字）",
                              default=True):
                raise SystemExit("已取消。补齐表情后重新运行即可。")
            log("")
    return plain, emote_ass


def _render_options(cfg: dict):
    return RenderOptions(
        height_ratio=float(cfg_get(cfg, "emote_scale", 1.3)),
        side_bearing=float(cfg_get(cfg, "emote_gap_tweak", 0.0)),
        max_colors=int(cfg_get(cfg, "max_colors", 10)),
        tolerance=float(cfg_get(cfg, "tolerance", 0.5)),
        unknown=str(cfg_get(cfg, "unknown_emote", "text")),
    )


def _try_bem_fetch(cfg: dict, lib, tokens):
    """用 bem 补下载缺失表情；不可用时返回 None 并给出提示。"""
    try:
        from emote_danmaku.bem import BemError, fetch_missing
    except ImportError:
        return None
    try:
        log("  尝试从 B 站表情库自动补下载…")
        return fetch_missing(
            tokens, lib,
            bem=cfg_get(cfg, "bem_path", "") or None,
            cookie=_resolve_bem_cookie(cfg),
            proxy=cfg_get(cfg, "bem_proxy", "") or "",
            query=cfg_get(cfg, "bem_query", "") or "",
            full_scan=bool(cfg_get(cfg, "bem_full_scan", False)),
            log=log,
        )
    except BemError as exc:
        log(f"  跳过自动下载：{exc}")
        return None


def do_ass(cfg: dict, target: Path) -> int:
    xml = target if target.suffix.lower() in XML_SUFFIXES else find_sidecar(target, XML_SUFFIXES)
    if not xml or not xml.exists():
        raise SystemExit(f"找不到同名 XML 弹幕文件：{target.with_suffix('.xml')}")
    video = target if target.suffix.lower() in VIDEO_SUFFIXES else None
    plain, emote = build_ass(cfg, xml, video)
    log("")
    log("完成。字幕文件：")
    log(f"  原始 ASS   {plain}")
    log(f"  表情 ASS   {emote}")
    log("可直接拖进剪映/PR，或用 ffmpeg 压制。")
    return 0


# --------------------------------------------------------------------------
# encoders
# --------------------------------------------------------------------------

#: encoder -> (quality args, speed args) tuned per family
ENCODER_ARGS = {
    "libx264": ("crf", ("preset",)),
    "libx265": ("crf", ("preset",)),
    "h264_nvenc": ("cq", ("preset",)),
    "hevc_nvenc": ("cq", ("preset",)),
    "av1_nvenc": ("cq", ("preset",)),
    "h264_qsv": ("global_quality", ("preset",)),
    "hevc_qsv": ("global_quality", ("preset",)),
    "h264_amf": ("qp", ()),
    "hevc_amf": ("qp", ()),
}

_NVENC_PRESETS = {
    "ultrafast": "p1", "superfast": "p1", "veryfast": "p2", "faster": "p3",
    "fast": "p4", "medium": "p5", "slow": "p6", "slower": "p7", "veryslow": "p7",
}
_X264_PRESETS = {"p1": "ultrafast", "p2": "superfast", "p3": "faster",
                 "p4": "fast", "p5": "medium", "p6": "slow", "p7": "slower"}


def encoder_available(ffmpeg: str, encoder: str) -> bool:
    """Actually try the encoder — merely being compiled in is not enough."""
    probe = subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "color=c=black:s=320x240:d=1:r=10",
         "-c:v", encoder, "-f", "null", "-"],
        capture_output=True, text=True, errors="replace")
    return probe.returncode == 0


def pick_encoder(ffmpeg: str, wanted: str) -> str:
    """Resolve ``auto`` / an unavailable encoder into something that works.

    ``auto`` prefers HEVC (H.265): same quality at roughly half the bitrate of
    H.264, which matters for long recordings.  Hardware HEVC comes first, then
    the software ``libx265``, and H.264 only as a last resort — every Bilibili
    client plays HEVC now, so there is no compatibility reason to stay on H.264.
    """
    wanted = (wanted or "auto").strip().lower()
    if wanted not in ("", "auto"):
        if encoder_available(ffmpeg, wanted):
            return wanted
        log(f"      [警告] 编码器 {wanted} 不可用，改用自动选择")
    for candidate in ("hevc_nvenc", "hevc_qsv", "hevc_amf", "libx265",
                      "h264_nvenc", "h264_qsv", "h264_amf", "libx264"):
        if encoder_available(ffmpeg, candidate):
            return candidate
    return "libx264"


def quality_args(encoder: str, cfg: dict) -> list[str]:
    """Map the generic ``crf``/``preset`` settings onto the chosen encoder."""
    args: list[str] = []
    if encoder in ENCODER_ARGS:
        quality_key, speed_keys = ENCODER_ARGS[encoder]
    else:
        quality_key, speed_keys = "crf", ("preset",)

    preset = str(cfg_get(cfg, "preset", "medium")).strip()
    if encoder.endswith("_nvenc"):
        preset = _NVENC_PRESETS.get(preset, preset)
    elif not encoder.endswith(("_qsv", "_amf")):
        preset = _X264_PRESETS.get(preset, preset)

    value = cfg_get(cfg, "crf", 20)
    bitrate = str(cfg_get(cfg, "bitrate", "") or "").strip()
    if encoder.endswith(("_nvenc", "_qsv", "_amf")):
        # hardware encoders: constant-quality mode, bitrate is only a cap.
        # ``-b:v 0`` lets CQ alone decide, which keeps file sizes sane.
        if quality_key == "cq":
            args += ["-rc", "vbr", "-cq", str(value), "-b:v", bitrate or "0"]
        else:
            args += [f"-{quality_key}", str(value)]
            if bitrate:
                args += ["-b:v", bitrate]
    else:
        args += [f"-{quality_key}", str(value)]

    for key in speed_keys:
        if preset:
            args += [f"-{key}", preset]
    return args


def do_burn(cfg: dict, target: Path, force_upload: bool = False) -> int:
    video = target if target.suffix.lower() in VIDEO_SUFFIXES else find_sidecar(target, VIDEO_SUFFIXES)
    if not video or not video.exists():
        raise SystemExit(f"找不到同名视频文件：{target.with_suffix('.flv')} 或 .mp4")
    xml = prepare_xml(video, log=log)

    plain, emote = build_ass(cfg, xml, video)

    log("[3/3] 压制视频...")
    ffmpeg = find_ffmpeg()
    suffix = str(cfg_get(cfg, "output_suffix", "_带表情"))
    out = video.with_name(video.stem + suffix + ".mp4")
    encoder = pick_encoder(ffmpeg, str(cfg_get(cfg, "encoder", "auto")))
    hardware = encoder.endswith(("_nvenc", "_qsv", "_amf"))
    log(f"      编码器 {encoder}" + ("（硬件加速）" if hardware else "（CPU）"))

    # 投稿体积控制：先试压估算全长体积，超限就按时长/大小切分
    duration = probe_duration(ffmpeg, video)
    opts = split_settings(cfg)
    segments = plan_split(cfg, ffmpeg, video, encoder, duration, opts)

    def encode(start_s, length_s, target: Path) -> bool:
        cmd = [ffmpeg, "-hide_banner", "-y"]
        if start_s is not None:
            # 切分时 -ss 放在 -i 前面做快速定位；ASS 时间轴按原片计算，
            # 这里同时把字幕时间整体前移，保证每段的弹幕对得上。
            cmd += ["-ss", f"{start_s:.3f}", "-t", f"{length_s:.3f}"]
        sub_ass = emote
        if start_s:
            sub_ass = shifted_ass(
                emote, start_s,
                emote.with_name(f"{emote.stem}_part{int(start_s)}.ass"),
                negative_mode=str(cfg_get(cfg, "negativeTime", "skip")))
        cmd += ["-i", str(video), "-vf", ass_filter(sub_ass),
                "-c:v", encoder, *quality_args(encoder, cfg)]
        if cfg_get(cfg, "decode_hwaccel", False):
            cmd[2:2] = ["-hwaccel", "auto"]
        extra = (cfg.get("extra") or "").strip()
        if extra:
            cmd += extra.split()
        if encoder.startswith("hevc") or encoder == "libx265":
            # HEVC in MP4 defaults to ``hev1``, which QuickTime and some TV boxes
            # reject; ``hvc1`` is the broadly compatible sample entry.
            cmd += ["-tag:v", "hvc1"]
        cmd += ["-c:a", "copy", str(target)]
        return run_with_progress(cmd, label="压制", log=log) == 0

    outputs: list[Path] = []
    if not segments:
        if not encode(None, None, out):
            raise SystemExit("ffmpeg 压制失败，请检查上面的输出。")
        outputs.append(out)
    else:
        width = max(2, len(str(len(segments) * 3)))
        # 等时长切分不保证等体积：画面复杂度波动会让某几段明显偏大。
        # 所以每段压完就量一下，超限的那段按超出比例再拆两块重压。
        # 编号必须全局唯一：拆出来的子段会沿用原序号，否则同名覆盖。
        queue: list[tuple[float, float, int]] = [
            (s, ln, i + 1) for i, (s, ln) in enumerate(segments)]
        next_idx = len(segments) + 1
        while queue:
            seg_start, seg_len, idx = queue.pop(0)
            part = out.with_name(f"{out.stem}_part{idx:0{width}d}{out.suffix}")
            log("")
            log(f"      第 {idx} 段：{format_duration(seg_start)} 起，"
                f"时长 {format_duration(seg_len)}")
            if not encode(seg_start, seg_len, part):
                raise SystemExit(f"第 {idx} 段压制失败，请检查上面的输出。")
            size = part.stat().st_size
            if size > opts["max_size"] and seg_len > 20:
                ratio = opts["target_size"] / size
                half = max(10.0, seg_len * max(0.2, ratio * 0.95))
                part.unlink(missing_ok=True)
                log(f"      {format_size(size)} 超过上限，拆成两段重压")
                queue.insert(0, (seg_start, half, next_idx))
                queue.insert(1, (seg_start + half, seg_len - half, next_idx + 1))
                next_idx += 2
                continue
            over = "  <== 仍超上限（已无法再切）" if size > opts["max_size"] else ""
            log(f"      -> {part.name}  {format_size(size)}{over}")
            outputs.append(part)

    log("")
    log("=" * 55)
    log("压制完成！")
    for item in outputs:
        log(f"  成品  {item}")
    log(f"  字幕  {emote}")
    if segments:
        over_count = sum(1 for x in outputs
                         if x.exists() and x.stat().st_size > opts["max_size"])
        if over_count:
            log(f"  共 {len(outputs)} 段，其中 {over_count} 段仍超上限")
        else:
            log(f"  共 {len(outputs)} 段，每段均低于 {format_size(opts['max_size'])}")
    log("=" * 55)

    # 压制完自动投稿：config 里 upload.enabled 为真，或命令行加了 --upload
    try:
        from emote_danmaku.upload import upload, upload_after_burn, UploadError
    except ImportError:
        upload = upload_after_burn = None
        UploadError = Exception
    if upload_after_burn is not None:
        # 把刚压出来的第一个文件当 hint：目录里可能有多天的录制，
        # 不指定的话 upload() 会投最早那天，而不是刚压的这天。
        hint = outputs[0] if outputs else None
        if force_upload:
            log("")
            log("[投稿]（--upload 强制）")
            try:
                upload(out.parent, cfg, hint=hint, log=log)
            except UploadError as exc:
                log(f"  [警告] 投稿失败：{exc}")
                log("  视频已生成，可稍后单独跑 投稿.bat 重投。")
        else:
            upload_after_burn(out.parent, cfg, hint=hint, log=log)
    return 0


def do_split(cfg: dict, config_path: Path) -> int:
    """Interactively configure the 16GB submission-limit split."""
    opts = split_settings(cfg)
    log("投稿切分设置（B 站单稿上限 16GB）")
    log("")
    log(f"  当前状态：{'已开启' if opts['enabled'] else '已关闭'}")
    if opts["enabled"]:
        log(f"  切分依据：{'按体积' if opts['mode'] == 'size' else '按时长'}")
        if opts["mode"] == "size":
            log(f"  单段上限：{format_size(opts['max_size'])}"
                f"（实际目标 {format_size(opts['target_size'])}）")
        else:
            log(f"  每段时长：{format_duration(opts['duration'])}")
        log(f"  估算试压：{opts['probe_seconds']} 秒")
    log("")
    log("  1) 开启 / 关闭")
    log("  2) 改为「按体积」切分（推荐，卡 16GB 上限）")
    log("  3) 改为「按时长」切分（固定每段长度）")
    log("  4) 修改单段体积上限")
    log("  5) 修改每段时长")
    log("")
    choice = input("输入编号（直接回车保持不变）: ").strip()
    if not choice:
        log("未修改。")
        return 0

    raw = config_path.read_text(encoding="utf-8-sig", errors="replace")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        data = dict(cfg)
    block = data.get("split")
    if not isinstance(block, dict):
        block = {"enabled": False, "mode": "size", "maxSize": "16GB",
                 "safetyMargin": 0.95, "duration": 1800, "probeSeconds": 30}

    if choice == "1":
        block["enabled"] = not opts["enabled"]
        log(f"已{'开启' if block['enabled'] else '关闭'}切分。")
    elif choice == "2":
        block["mode"] = "size"
        block["enabled"] = True
        log("已改为按体积切分，并自动开启。")
    elif choice == "3":
        block["mode"] = "duration"
        block["enabled"] = True
        log("已改为按时长切分，并自动开启。")
    elif choice == "4":
        text = input("单段上限（如 16GB / 15000MB）: ").strip()
        size = parse_size(text)
        if size <= 0:
            raise SystemExit("体积格式无法识别，例如 16GB、15000MB。")
        block["maxSize"] = text
        log(f"单段上限已设为 {format_size(size)}。")
    elif choice == "5":
        text = input("每段时长（分钟，如 30）: ").strip()
        try:
            minutes = float(text)
        except ValueError:
            raise SystemExit("请输入数字，例如 30。")
        if minutes <= 0:
            raise SystemExit("时长必须大于 0。")
        block["duration"] = int(minutes * 60)
        block["mode"] = "duration"
        block["enabled"] = True
        log(f"每段时长已设为 {format_duration(block['duration'])}，并切换为按时长切分。")
    else:
        raise SystemExit("编号无效。")

    data["split"] = block
    config_path.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                           encoding="utf-8")
    log("")
    log(f"已保存到 {config_path.name}")
    return 0


def do_encoder(cfg: dict, config_path: Path) -> int:
    """Interactively pick an encoder and persist it into config.json."""
    ffmpeg = find_ffmpeg()
    current = str(cfg_get(cfg, "encoder", "auto"))
    log(f"当前编码器设置：{current}")
    log(f"实际会使用：{pick_encoder(ffmpeg, current)}")
    log("")
    options = [
        ("auto", "自动选择（优先 HEVC，其次 H.264）"),
        ("hevc_nvenc", "NVIDIA 显卡 HEVC（推荐，省体积）"),
        ("hevc_qsv", "Intel 核显 QuickSync HEVC"),
        ("hevc_amf", "AMD 显卡 AMF HEVC"),
        ("libx265", "CPU libx265（最省体积，很慢）"),
        ("h264_nvenc", "NVIDIA 显卡 H.264（最快，体积大）"),
        ("h264_qsv", "Intel 核显 QuickSync H.264"),
        ("h264_amf", "AMD 显卡 AMF H.264"),
        ("libx264", "CPU libx264（最稳，慢）"),
    ]
    log("可选：")
    for i, (key, desc) in enumerate(options, 1):
        mark = " *" if key == current else "  "
        ok = "" if key == "auto" else ("  [可用]" if encoder_available(ffmpeg, key)
                                       else "  [不可用]")
        log(f"  {mark}{i}) {key:<12} {desc}{ok}")
    log("")
    choice = input("输入编号（直接回车保持不变）: ").strip()
    if not choice:
        log("未修改。")
        return 0
    try:
        key = options[int(choice) - 1][0]
    except (ValueError, IndexError):
        raise SystemExit("编号无效。")

    raw = config_path.read_text(encoding="utf-8-sig", errors="replace")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        data = cfg
    data["encoder"] = key
    config_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    log("")
    log(f"已保存：encoder = {key}")
    log(f"下次压制将使用：{pick_encoder(ffmpeg, key)}")
    return 0


def do_scan(cfg: dict) -> int:
    """Re-scan the library folder so images dropped in by hand get indexed."""
    lib = EmoteLibrary(resolve_path(cfg, cfg.get("library"), "emotes"))
    log(f"表情库 {lib.root}")
    log(f"共 {len(lib)} 个表情（含自动登记的手动图片）")
    loose = [e for e in lib.entries() if e.get("source") == "loose"]
    if loose:
        log(f"其中 {len(loose)} 个来自直接放进目录的图片：")
        for entry in loose[:20]:
            log(f"  {entry.get('name')}")
        if len(loose) > 20:
            log(f"  ... 还有 {len(loose) - 20} 个")
    log("")
    log("提示：文件名就是表情名。想让 [示例主播_偷笑] 生效，")
    log("      把图片命名为  示例主播_偷笑.png  即可（带不带方括号都行）。")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="按 config.json 跑完整流水线")
    p.add_argument("target", nargs="?", help="视频或 XML（拖拽进来的路径）")
    p.add_argument("--config", default=str(ROOT / "config.json"))
    p.add_argument("--upload", action="store_true",
                   help="压制完立即投稿（等同临时打开 upload.enabled）")
    p.add_argument("--mode", choices=("burn", "ass", "fetch", "report", "scan", "encoder", "split"),
                   default="burn")
    args = p.parse_args(argv)

    cfg_path = Path(args.config)
    cfg = load_config(cfg_path)
    if args.mode == "fetch":
        return do_fetch(cfg)
    if args.mode == "scan":
        return do_scan(cfg)
    if args.mode == "encoder":
        return do_encoder(cfg, cfg_path)
    if args.mode == "split":
        return do_split(cfg, cfg_path)
    if not args.target:
        raise SystemExit("请把视频或 XML 文件拖到批处理上。")
    target = Path(args.target)
    if not target.exists():
        raise SystemExit(f"文件不存在：{target}")

    if args.mode == "ass":
        return do_ass(cfg, target)
    if args.mode == "report":
        h = harvest_emotes(target if target.suffix.lower() in XML_SUFFIXES
                           else target.with_suffix(".xml"))
        log(f"弹幕 {h.total_comments} 条，raw 数据 {h.raw_comments} 条，"
            f"表情表 {len(h.emotes)} 个")
        return 0
    return do_burn(cfg, target, force_upload=bool(getattr(args, "upload", False)))


if __name__ == "__main__":
    raise SystemExit(main())

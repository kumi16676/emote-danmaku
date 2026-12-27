"""投稿模块：把压制好的视频自动上传到 B 站。

设计要点（都是踩过的坑）：

* **只走 biliup-rs**。网页模拟和第三方库在 B 站改风控后失效极快，
  biliup-rs 是 Rust CLI，鉴权用扫码得到的 ``cookies.json``，最稳。
* **强制 ``--line tx``**。不指定线路时 biliup 会并发测速，午夜高峰容易
  撞到 500 或被限速到 200KB/s；``tx``（腾讯云 UPOS）实测最稳。
* **多 P 一次投**。切片按文件名里的序号严格升序，一次把整个数组传给
  ``biliup upload``，B 站会合成同一个稿件的 P1/P2/P3，而不是发成一堆碎片。
* **幂等**。投完写 ``.biliup_done``；后续流程（转存、二次加工）失败重试时
  看到这个标记就秒过，绝不重复投稿。
* **标题截断到 75 字符**。B 站上限 80，留 5 个字符余量给可能的自动后缀。
* **``--copyright 1`` + ``--no-reprint 0`` + ``--source``** 三件套：
  声明自制，同时带上来源，防止 API 回退到移动端接口时撞
  ``21021 稿件类型为转载时来源不能为空``。
* **去水印**：biliup 没有 ``--watermark`` 参数，用
  ``--extra-fields '{"watermark":{"state":0}}'`` 达到同样效果。
"""

from __future__ import annotations

import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

#: 投稿成功的标记文件；重试时看到它就跳过 B 站环节
DONE_MARKER = ".biliup_done"

#: biliup 可执行文件的名字，依次在 PATH / tools/ 下查找
BILIUP_NAMES = ("biliup.exe", "biliup")

#: 标题长度上限。B 站硬限制 80，留 5 个字符余量
TITLE_LIMIT = 75

#: biliup 1.3.8 支持的提交接口；旧文档里的 client 已移除
VALID_SUBMIT = ("app", "web", "b-cut-android")

#: 视频扩展名（投稿只认这些）
VIDEO_EXTS = (".mp4", ".flv", ".mkv", ".mov", ".ts", ".m4v")

#: 项目根目录（未配置工作目录时的临时/日志回退位置）
PROJECT_ROOT = Path(__file__).resolve().parent.parent

#: 备用线路（按优先级兜底；优先使用 biliup 探测日志里的最佳线路）
FALLBACK_LINES = ("bda2", "alia", "bda", "ws")

#: 必须立即熔断、禁止重试的 B 站错误码
FATAL_ERROR_MESSAGES = {
    "21566": ("B 站限制投稿频率（code 21566）：投稿过于频繁。\n"
              "请等待一段时间（通常几小时到一天）后再试，\n"
              "期间不要反复重投，否则限制会延长。"),
    "412": "B 站风控拦截（code 412），请检查网络环境或稍后再试。",
    "601": "B 站账号异常（code 601），请检查账号状态或重新登录后再试。",
    "-101": "B 站账号未登录或 Cookie 已失效（code -101），请重新登录后再试。",
}

_FATAL_CODE_PATTERNS = (
    ("21566", re.compile(r"(?<![\d.])(21566)(?![\d.])")),
    ("412", re.compile(r"(?<![\d.])(412)(?![\d.])")),
    ("601", re.compile(r"(?<![\d.])(601)(?![\d.])")),
    ("-101", re.compile(r"(?<![\d])-101(?![\d.])")),
)

#: 最近一次从 biliup 探测行里看到的线路名（用于重试/错误行补充上下文）
_LAST_LINE_NAME = ""


class UploadError(RuntimeError):
    """投稿过程中的可预期错误（缺工具、缺 cookie、命令失败等）。"""


KEEP_VIDEO_MODES = ("keep", "move_done", "delete")


def _parse_keep_video(value) -> str:
    """Normalize ``keepVideo`` config (legacy bool or keep/move_done/delete)."""
    if value is None:
        return "keep"
    if isinstance(value, bool):
        return "keep" if value else "delete"
    text = str(value).strip().lower()
    if text in ("", "true", "1", "yes", "keep"):
        return "keep"
    if text in ("false", "0", "no", "delete", "remove"):
        return "delete"
    if text in ("move_done", "move-done", "movedone", "move", "done"):
        return "move_done"
    return "keep"


@dataclass
class UploadOptions:
    """从 ``config.json`` 的 ``upload`` 段读出来的设置。"""

    enabled: bool = False
    line: str = "tx"
    tid: int = 171
    tags: str = ""
    source: str = ""
    desc: str = ""
    cover: str = ""
    title_template: str = ""
    submit: str = "app"
    extra_fields: dict = field(default_factory=dict)
    #: 传了就把 cookies.json 指到这个路径
    cookie_file: str = ""
    #: 投稿后视频处理方式：keep=保留原文件；move_done=移入 done/；delete=删除
    keep_video: str = "keep"
    #: 单视频最大并发数（biliup --limit）
    limit: int = 6
    #: 定时发布：按文件名里的日期 + 该时刻（小时）发布；None = 立即发布
    schedule_hour: int | None = None
    #: 定时发布相对录制日期往后推几天
    schedule_days: int = 1
    #: 封面来源：firstframe = 视频首帧；file = 目录里的图片
    cover_source: str = "firstframe"
    #: 首帧截取的时间点（秒）
    cover_at: float = 1.0
    #: 上传失败后自动重试的次数（0 = 不重试）
    retry: int = 3
    #: 每次重试前等待的秒数，会按次数递增
    retry_wait: float = 30.0
    #: 投稿声明：1=自制，2=转载
    copyright_: int = 1
    #: 是否允许转载：0=允许，1=禁止
    no_reprint: int = 0
    #: Cookie 直投时的分片并发数
    concurrency: int = 3

    @classmethod
    def from_config(cls, cfg: dict) -> "UploadOptions":
        raw = cfg.get("upload") or {}
        if not isinstance(raw, dict):
            raw = {}
        extra = raw.get("extraFields")
        if isinstance(extra, str):
            try:
                extra = json.loads(extra)
            except json.JSONDecodeError:
                extra = {}
        if not isinstance(extra, dict):
            extra = {}
        # 默认关掉水印
        extra.setdefault("watermark", {"state": 0})
        return cls(
            enabled=bool(raw.get("enabled", False)),
            line=str(raw.get("line", "tx") or "tx"),
            tid=int(raw.get("tid", 171) or 171),
            tags=str(raw.get("tags", "") or ""),
            source=str(raw.get("source", "") or ""),
            desc=str(raw.get("desc", "") or ""),
            cover=str(raw.get("cover", "") or ""),
            title_template=str(raw.get("titleTemplate", "") or ""),
            submit=str(raw.get("submit", "app") or "app"),
            extra_fields=extra,
            cookie_file=str(raw.get("cookieFile", "") or ""),
            keep_video=_parse_keep_video(raw.get("keepVideo")),
            limit=int(raw.get("limit", 6) or 6),
            schedule_hour=(int(raw["scheduleHour"])
                           if raw.get("scheduleHour") not in (None, "", False)
                           else None),
            schedule_days=(int(raw["scheduleDays"])
                           if raw.get("scheduleDays") is not None else 1),
            cover_source=str(raw.get("coverSource", "firstframe") or "firstframe"),
            cover_at=(float(raw["coverAt"])
                      if raw.get("coverAt") is not None else 1.0),
            retry=int(raw.get("retry", 3) if raw.get("retry") is not None else 3),
            # 注意不能用 or 30：0 会被当成假值而变成 30
            retry_wait=float(raw["retryWait"]) if raw.get("retryWait") is not None else 30.0,
            copyright_=int(raw["copyright"]) if raw.get("copyright") is not None else 1,
            no_reprint=int(raw["noReprint"]) if raw.get("noReprint") is not None else 0,
            concurrency=int(raw.get("concurrency") or 3),
        )


# --------------------------------------------------------------------------
# 工具定位
# --------------------------------------------------------------------------

def find_biliup(explicit: str | Path | None = None) -> Path:
    """找 biliup 可执行文件：显式路径 → 环境变量 → 项目 tools/ → PATH。"""
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    env = os.environ.get("BILIUP_EXE", "").strip()
    if env:
        candidates.append(Path(env).expanduser())
    here = Path(__file__).resolve().parent.parent
    for name in BILIUP_NAMES:
        candidates.append(here / "tools" / name)
        candidates.append(here / name)

    for p in candidates:
        if p.is_file():
            return p

    for name in BILIUP_NAMES:
        found = shutil.which(name)
        if found:
            return Path(found)

    raise UploadError(
        "找不到 biliup。请从 https://github.com/biliup/biliup/releases 下载\n"
        "biliup-rs 的 Windows 版，把 biliup.exe 放到项目的 tools/ 目录，\n"
        "或设置环境变量 BILIUP_EXE 指向它。"
    )


def find_cookies(explicit: str = "", near: Path | None = None) -> Path:
    """找 cookies.json：显式 → 环境变量 → 视频目录 → 项目根 → 用户目录。"""
    cands: list[Path] = []
    if explicit:
        cands.append(Path(explicit).expanduser())
    env = os.environ.get("BILIUP_COOKIE", "").strip()
    if env:
        cands.append(Path(env).expanduser())
    if near:
        cands.append(near / "cookies.json")
    here = Path(__file__).resolve().parent.parent
    cands += [here / "cookies.json", Path.home() / "cookies.json"]

    for p in cands:
        if p.is_file():
            return p
    raise UploadError(
        "找不到 cookies.json（B 站登录凭据）。\n"
        "请先执行一次：  biliup login\n"
        "扫码登录后 cookies.json 会生成在当前目录，把它放到项目根目录即可。"
    )


# --------------------------------------------------------------------------
# 工作目录 / 临时目录 / 日志
# --------------------------------------------------------------------------

def _workspace_root(cfg: dict | None = None) -> Path | None:
    """Return the configured workspace root, or ``None`` when not enabled."""
    cfg = cfg or {}
    ws = cfg.get("workspaceDir") or cfg.get("workspace") or cfg.get("workspace_dir")
    if isinstance(ws, dict):
        ws = ws.get("path") or ws.get("root")
    if not (isinstance(ws, str) and ws.strip()):
        ws = os.environ.get("EMOTE_WORKSPACE", "")
    if isinstance(ws, str) and ws.strip():
        p = Path(ws.strip()).expanduser()
        return p if p.is_absolute() else (PROJECT_ROOT / p)
    return None


def _workspace_temp_root(cfg: dict | None = None) -> Path:
    ws = _workspace_root(cfg)
    if ws is not None:
        return ws / ".emote-app" / "temp"
    return PROJECT_ROOT / ".tmp"


def biliup_temp_dir(cfg: dict | None = None) -> Path:
    """Writable temp dir injected into biliup via TMP/TEMP/TMPDIR + cwd."""
    return _workspace_temp_root(cfg) / "biliup"


def biliup_log_dir(cfg: dict | None = None) -> Path:
    ws = _workspace_root(cfg)
    if ws is not None:
        return ws / ".emote-app" / "logs"
    return PROJECT_ROOT / "logs"


def _cookie_checkpoint_dir(cfg: dict | None = None) -> Path:
    return _workspace_temp_root(cfg) / "chunks"


def _ensure_writable_dir(path: Path) -> Path:
    """Create ``path`` and fail loudly if it is not writable."""
    path = Path(path)
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".write_test_{os.getpid()}_{int(time.time() * 1000)}"
        probe.write_bytes(b"")
        probe.unlink(missing_ok=True)
    except OSError as exc:
        raise UploadError(f"临时目录不可写：{path}（{exc}）") from exc
    return path


def _biliup_env(tmp_dir: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["TMP"] = str(tmp_dir)
    env["TEMP"] = str(tmp_dir)
    env["TMPDIR"] = str(tmp_dir)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


# --------------------------------------------------------------------------
# 文件收集与排序
# --------------------------------------------------------------------------

def _part_index(path: Path) -> tuple:
    """同一天内的 P 序排序键。

    排序依据（依次比较）：

    1. **录制开始时间**（文件名里的 ``231629``）——同一天录了两段，
       先录的那段是 P1；
    2. **切分序号**（``_part01``）——同一段录制被切开时，按数字升序，
       否则 ``part10`` 会排到 ``part2`` 前面；
    3. 文件名，保证结果稳定。
    """
    m = re.match(r"^录制-(\d+)-(\d{8})-(\d{6})-", path.stem)
    pm = re.search(r"_part(\d+)", path.stem, re.I)
    part_no = int(pm.group(1)) if pm else 0

    if m:
        rec_time = f"{m.group(2)}{m.group(3)}"
        return (0, rec_time, part_no, path.name.lower())
    return (1, "", part_no, path.name.lower())


def collect_videos(folder: Path, pattern: str = "") -> list[Path]:
    """收集待投稿的视频，按 P 序升序返回。

    ``pattern`` 非空时只收名字匹配它的文件（支持通配符）；
    为空时收目录下所有视频，但**排除**原始录播（``.flv``）和已投稿的。
    """
    if not folder.is_dir():
        raise UploadError(f"不是一个文件夹：{folder}")

    files = [p for p in folder.iterdir()
             if p.is_file() and p.suffix.lower() in VIDEO_EXTS]

    if pattern:
        import fnmatch
        files = [p for p in files if fnmatch.fnmatch(p.name, pattern)]
    else:
        # 没给规则时优先用「带表情」产物，避免把原始 flv 投上去
        marked = [p for p in files if "带表情" in p.stem or "emote" in p.stem.lower()]
        if marked:
            files = marked
        else:
            files = [p for p in files if p.suffix.lower() != ".flv"]

    return sorted(files, key=_part_index)


def first_frame_cover(video: Path, ffmpeg: str | Path | None = None,
                      at: float = 1.0, quality: int = 2) -> Path | None:
    """从视频截一帧当封面，返回生成的图片路径（失败返回 None）。

    ``at`` 默认取第 1 秒而不是第 0 帧：录播开头常是黑屏或切场过渡，
    往后一秒基本能拿到正常画面。

    封面存成 ``<视频名>.firstframe.jpg``，放在视频同目录。已存在就直接复用，
    避免每次投稿都重新解码。
    """
    out = video.with_suffix(".firstframe.jpg")
    if out.is_file() and out.stat().st_size > 0:
        return out

    exe = _resolve_ffmpeg(ffmpeg)
    if not exe:
        return None

    # B 站封面要求 16:9 且不小于 1146x717，这里等比缩放到 1920 宽、居中裁切
    vf = ("scale=1920:-2:flags=lanczos,"
          "crop=1920:1080:(iw-1920)/2:(ih-1080)/2")
    cmd = [str(exe), "-hide_banner", "-loglevel", "error", "-y",
           "-ss", f"{at:.2f}", "-i", str(video),
           "-frames:v", "1", "-vf", vf, "-q:v", str(quality), str(out)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              errors="replace", timeout=180)
        if proc.returncode == 0 and out.is_file() and out.stat().st_size > 0:
            return out
        out.unlink(missing_ok=True)
        return None
    except Exception:  # noqa: BLE001 截帧失败不该阻断投稿
        out.unlink(missing_ok=True)
        return None


def _resolve_ffmpeg(explicit: str | Path | None = None) -> Path | None:
    """找 ffmpeg：显式 → 环境变量 → tools/ → PATH。"""
    cands: list[Path] = []
    if explicit:
        cands.append(Path(explicit).expanduser())
    env = os.environ.get("FFMPEG_EXE", "").strip()
    if env:
        cands.append(Path(env).expanduser())
    here = Path(__file__).resolve().parent.parent
    for name in ("ffmpeg.exe", "ffmpeg"):
        cands.append(here / "tools" / name)
    for c in cands:
        if c.is_file():
            return c
    found = shutil.which("ffmpeg")
    return Path(found) if found else None


def earliest_video(videos: list[Path]) -> Path:
    """同一天有多个文件时，取文件名里时间戳最早的那个。

    排序键与 ``_part_index()`` 完全对齐：匹配录播格式的优先按
    ``(0, 日期+时分秒, part 序号, 文件名)``，未匹配的排在其后。
    """
    if not videos:
        raise UploadError("没有视频可用于截取封面")
    return sorted(videos, key=_part_index)[0]


def session_key(video: Path) -> str:
    """「同一天的录制」的标识：房间号 + 日期。

    文件名 ``录制-12345-20261212-231629-256-示例直播标题`` 里，
    ``20261212`` 是录制日期，``231629-256`` 是开始时刻。
    **同一天的所有录制算同一个稿件**，按开始时刻升序排 P1、P2、P3；
    切分出来的 ``_partNN`` 也归到它所属的那一段里。

    解析不出日期时退化成去掉后缀的 stem，避免把不相关的文件混在一起。
    """
    m = re.match(r"^录制-(\d+)-(\d{8})-", video.stem)
    if m:
        return f"{m.group(1)}_{m.group(2)}"
    stem = re.sub(r"_带表情$|_带弹幕$", "", video.stem)
    stem = re.sub(r"_part\d+$", "", stem, flags=re.I)
    return stem


def group_by_session(videos: list[Path]) -> dict[str, list[Path]]:
    """把视频按录制批次分组，返回 ``{session_key: [按 P 序排好的视频]}``。"""
    groups: dict[str, list[Path]] = {}
    for v in videos:
        groups.setdefault(session_key(v), []).append(v)
    for key in groups:
        groups[key] = sorted(groups[key], key=_part_index)
    return groups


def pick_session(videos: list[Path],
                 hint: Path | None = None) -> list[Path]:
    """从一堆视频里挑出「应该一起投」的那一组。

    一个录播目录里可能堆了好几场（不同日期/时段）。把不同场次当成
    同一稿件的 P1/P2/P3 投上去是错的，所以这里只保留一组：

    1. 给了 ``hint``（用户拖进来的那个文件）→ 用它所在的那一组；
    2. 否则取时间最早的那一组（与封面取首帧的规则一致）。
    """
    if not videos:
        return []
    groups = group_by_session(videos)
    if len(groups) == 1:
        return next(iter(groups.values()))

    if hint is not None:
        key = session_key(hint)
        if key in groups:
            return groups[key]

    def sort_key(key: str):
        # 新的 key 是「房间号_日期」；兼容旧格式「房间号_日期_时分秒」
        m = re.match(r"^(\d+)_(\d{8})(?:_(\d{6}))?$", key)
        if m:
            return (0, m.group(2), m.group(3) or "")
        return (1, key, "")

    first_key = sorted(groups, key=sort_key)[0]
    return groups[first_key]


def find_cover(folder: Path, explicit: str = "", video: Path | None = None) -> Path | None:
    """找封面：显式路径 → 与视频同名的 *.cover.* → cover.* → 任意图片。

    录播姬会给每个视频存一张 ``<同名>.cover.jpg``，目录里往往有多个视频的
    封面，所以必须优先匹配当前视频，否则会挂上别的场次封面。
    """
    if explicit:
        p = Path(explicit).expanduser()
        if not p.is_absolute():
            p = folder / p
        if p.is_file():
            return p

    if video is not None:
        # 输出文件常带 _带表情 / _partNN 后缀，录播姬的封面却是按原始
        # 文件名命名的，所以先剥离这些后缀再找 <原名>.cover.*
        clean = video.stem
        while True:
            stripped = re.sub(r"(?:_part\d+|_带表情|_带弹幕)$", "", clean,
                              flags=re.I)
            if stripped == clean:
                break
            clean = stripped
        stems = [clean] if clean and clean != video.stem else []
        stems.append(video.stem)
        for stem in stems:
            base = video.with_name(stem)
            for ext in (".jpg", ".jpeg", ".png", ".webp"):
                p = base.with_suffix(".cover" + ext)
                if p.is_file():
                    return p

    for name in ("cover", "封面"):
        for ext in (".jpg", ".jpeg", ".png", ".webp"):
            p = folder / f"{name}{ext}"
            if p.is_file():
                return p

    imgs = [p for p in folder.iterdir()
            if p.is_file() and p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp")]
    return imgs[0] if imgs else None


# --------------------------------------------------------------------------
# 标题
# --------------------------------------------------------------------------

def safe_title(text: str, limit: int = TITLE_LIMIT) -> str:
    """截断到 ``limit`` 个字符。

    按**字符**而不是字节算：中文一个字在 UTF-8 里占 3 字节，但 B 站的
    80 字符限制是字符数，按字节截会把标题砍得过短。
    """
    text = re.sub(r"[\r\n\t]+", " ", text or "").strip()
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def default_title(videos: list[Path], folder: Path) -> str:
    """没配标题模板时，用文件夹名或视频名做标题。

    录播姬的目录名形如 ``录制-12345-20261206-示例直播标题``，去掉前缀后
    剩下真正的内容标题。文件夹名不可用（例如是临时目录）时，从第一个
    视频文件名推。
    """
    def clean(name: str) -> str:
        # 录制-12345-20261211-231629-256-示例直播标题
        #      房间号     日期      时分秒 毫秒  真正标题
        name = re.sub(r"^录制-\d+-\d{8}-\d{6}-\d+-", "", name)
        name = re.sub(r"^录制-\d+-\d{8}-", "", name)
        name = re.sub(r"^录制-\d+-", "", name)
        name = re.sub(r"^\d{8}-\d{6}-\d+-", "", name)
        name = re.sub(r"^\d{8}-", "", name)
        name = re.sub(r"^\d{6}-\d+-", "", name)
        name = re.sub(r"^录制-", "", name)
        name = re.sub(r"-\d{6}-\d+$", "", name)
        name = re.sub(r"_part\d+$", "", name, flags=re.I)
        name = re.sub(r"_带表情$", "", name)
        name = re.sub(r"_带弹幕$", "", name)
        return name.strip()

    # 视频名里带本场标题（「录制-...-示例直播标题」），比目录名更准；
    # 目录名常是「房间号-主播名」，用它当标题会投成主播名。
    if videos:
        cleaned = clean(videos[0].stem)
        if cleaned:
            return safe_title(cleaned)
    base = folder.name or ""
    if base and not base.startswith("."):
        cleaned = clean(base)
        if cleaned:
            return safe_title(cleaned)
    return safe_title("未命名")


# --------------------------------------------------------------------------
# 标题模板与定时发布
# --------------------------------------------------------------------------

def parse_recording_name(path: Path) -> dict:
    """从录播姬的文件名里拆出日期和标题。

    ``录制-12345-20261211-231629-256-示例直播标题`` 拆成::

        {"room": "12345", "date": "2026-12-11",
         "date_raw": "20261211", "time": "231629",
         "title": "示例直播标题"}
    """
    stem = path.stem
    m = re.match(r"^录制-(\d+)-(\d{8})-(\d{6})-(\d+)-(.*)$", stem)
    if m:
        room, date_raw, tm, _ms, title = m.groups()
    else:
        m2 = re.match(r"^录制-(\d+)-(\d{8})-(.*)$", stem)
        if m2:
            room, date_raw, title = m2.groups()
            tm = ""
        else:
            return {"room": "", "date": "", "date_raw": "", "time": "",
                    "title": stem}

    # 顺序很重要：文件名是「示例直播标题_带表情_part2」，先剥 _part 才能剥 _带表情
    title = re.sub(r"_part\d+$", "", title, flags=re.I)
    title = re.sub(r"_带表情$", "", title)
    title = re.sub(r"_带弹幕$", "", title)
    return {
        "room": room,
        "date": f"{date_raw[:4]}-{date_raw[4:6]}-{date_raw[6:]}",
        "date_raw": date_raw,
        "time": tm,
        "title": title.strip(),
    }


def render_title(template: str, info: dict, folder: Path,
                 videos: list[Path]) -> str:
    """把模板里的 ``{date}`` / ``{title}`` 等占位符替换掉。

    模板为空时退回默认逻辑（视频名 → 目录名）。
    """
    if not template:
        return default_title(videos, folder)

    values = dict(info)
    values.setdefault("folder", folder.name)
    values.setdefault("room", "")
    # 容错：未知占位符原样保留，不让 KeyError 打断投稿
    def sub(m: re.Match) -> str:
        key = m.group(1)
        return str(values.get(key, m.group(0)))
    return safe_title(re.sub(r"\{(\w+)\}", sub, template))


def schedule_timestamp(info: dict, hour: int, days: int = 1) -> int | None:
    """算出「录制日期 + days 天 + hour 点」的时间戳（本地时区）。

    文件名的日期是录制当天，``days=1`` 表示第二天上午发布。
    解析不出日期时返回 None（调用方退回立即发布）。
    """
    raw = info.get("date_raw") or ""
    if len(raw) != 8 or not raw.isdigit():
        return None
    try:
        base = datetime.datetime(int(raw[:4]), int(raw[4:6]), int(raw[6:]))
    except ValueError:
        return None
    target = base + datetime.timedelta(days=days)
    target = target.replace(hour=hour, minute=0, second=0, microsecond=0)
    return int(target.timestamp())


def validate_dtime(dtime: int | None, *, now: float | None = None,
                   log=print) -> int | None:
    """Bilibili requires dtime > now + 4h; otherwise fall back to immediate."""
    if not dtime:
        return dtime
    current = int(time.time() if now is None else now)
    if int(dtime) <= current + 4 * 3600 + 300:
        log(f"  [警告] 定时发布时间过早（dtime={dtime}，距现在不足 4 小时），"
            "回退为立即发布")
        return None
    return int(dtime)


# --------------------------------------------------------------------------
# 幂等标记
# --------------------------------------------------------------------------

def read_marker(folder: Path) -> dict | None:
    p = folder / DONE_MARKER
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 标记坏了就当没投过，重投有风险但不至于崩
        return {"corrupt": True}


def write_marker(folder: Path, info: dict) -> Path:
    """Write the idempotency marker, merging previously uploaded file names.

    A folder may contain multiple days/sessions; uploading Day 2 must not
    overwrite Day 1's ``files`` record, otherwise Day 1 gets re-uploaded.
    """
    p = folder / DONE_MARKER
    old = read_marker(folder)
    old_files: set[str] = set()
    if old and not old.get("corrupt"):
        old_files = {str(x) for x in (old.get("files") or [])}
    new_files = {str(x) for x in (info.get("files") or [])}
    payload = dict(info)
    merged = sorted(old_files | new_files)
    if merged:
        payload["files"] = merged
    payload.setdefault("finished_at", time.strftime("%Y-%m-%d %H:%M:%S"))
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def finalize_uploaded_videos(folder: Path, videos: list[Path],
                             opts: UploadOptions, log=print) -> list[Path]:
    """Apply ``keepVideo`` after a successful upload.

    ``keep`` leaves files alone; ``move_done`` moves them into ``done/``;
    ``delete`` removes the uploaded videos.
    """
    mode = opts.keep_video if opts.keep_video in KEEP_VIDEO_MODES else "keep"
    changed: list[Path] = []
    if mode == "move_done":
        done_dir = Path(folder) / "done"
        try:
            done_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            log(f"  [警告] 创建 done/ 失败：{exc}")
            return changed
        for v in videos:
            if not v.exists():
                continue
            dest = done_dir / v.name
            try:
                if dest.exists():
                    dest.unlink()
                shutil.move(str(v), str(dest))
                changed.append(dest)
                log(f"  已移入 done/：{v.name}")
            except OSError as exc:
                log(f"  [警告] 移动失败（{v.name}）：{exc}")
    elif mode == "delete":
        for v in videos:
            try:
                if v.exists():
                    v.unlink()
                    changed.append(v)
                    log(f"  已删除已投稿视频：{v.name}")
            except OSError as exc:
                log(f"  [警告] 删除失败（{v.name}）：{exc}")
    return changed


# --------------------------------------------------------------------------
# 投稿
# --------------------------------------------------------------------------

def build_command(biliup: Path, videos: list[Path], opts: UploadOptions,
                  title: str, cover: Path | None,
                  cookie: Path | None,
                  dtime: int | None = None,
                  *, line: str | None = None,
                  limit: int | None = None) -> list[str]:
    """拼出 ``biliup upload`` 的完整命令行。

    参数顺序按官方文档排，``--line tx`` 是硬要求。``line`` / ``limit``
    可覆盖选项里的默认值，供外层渐进重试（降并发 / 切备用线）使用。
    """
    cmd = [str(biliup)]
    if cookie:
        # -u 必须放在子命令之前
        cmd += ["-u", str(cookie)]
    cmd += ["upload"]

    line_name = line or opts.line
    cmd += ["--line", line_name]           # 默认强制腾讯云专线，禁止自动测速
    # biliup 1.3.8 的 --submit 只认 app / web / b-cut-android；
    # 老文档里的 client 已被移除，传了会直接报参数错误。
    submit = opts.submit if opts.submit in VALID_SUBMIT else "app"
    cmd += ["--submit", submit]
    cmd += ["--copyright", "1"]            # 1 = 自制
    cmd += ["--no-reprint", "0"]           # 0 = 允许转载
    cmd += ["--tid", str(opts.tid)]
    cmd += ["--title", title]

    if opts.source:
        cmd += ["--source", opts.source]   # 防 21021
    if opts.tags:
        cmd += ["--tag", opts.tags]
    if opts.desc:
        cmd += ["--desc", opts.desc]
    if cover:
        cmd += ["--cover", str(cover)]
    lim = opts.limit if limit is None else limit
    if lim and lim > 0:
        cmd += ["--limit", str(lim)]
    if dtime:
        # 定时发布：10 位时间戳，必须比提交时间晚 4 小时以上
        cmd += ["--dtime", str(dtime)]
    if opts.extra_fields:
        cmd += ["--extra-fields", json.dumps(opts.extra_fields, ensure_ascii=False)]

    cmd += [str(v) for v in videos]
    return cmd


def upload(folder: Path, cfg: dict, *, dry_run: bool = False,
           force: bool = False, hint: Path | None = None,
           live_tty: bool = False, log=print) -> dict:
    """把 ``folder`` 里的视频投到 B 站，返回结果字典。

    幂等：已存在 ``.biliup_done`` 且不是 ``force`` 时直接返回 ``skipped``。
    ``live_tty=True`` 时（仅 CLI 前台）直接继承终端以保留 biliup 原生进度条。
    """
    folder = Path(folder).resolve()
    opts = UploadOptions.from_config(cfg)

    pattern = str((cfg.get("upload") or {}).get("pattern", "") or "")
    videos = collect_videos(folder, pattern)

    # 幂等判断：不能只看「标记文件在不在」，还要看「这一批文件是不是都投过了」。
    # 否则目录里上午投过一段、下午又压出新的一段时，新内容会被旧标记挡住。
    marker = read_marker(folder)
    if marker and not force:
        done_files = set(marker.get("files") or [])
        current = {v.name for v in videos}
        new_files = current - done_files if done_files else set()
        if not new_files:
            log(f"  已投稿过（{marker.get('finished_at', '?')}），跳过")
            if marker.get("bvid"):
                log(f"  BV 号 {marker['bvid']}")
            return {"status": "skipped", "marker": marker}
        log(f"  上次投过 {len(done_files)} 个文件，本次新增 "
            f"{len(new_files)} 个，继续投稿")
        for name in sorted(new_files):
            log(f"    + {name}")
    if not videos:
        raise UploadError(f"{folder} 里没有找到可投稿的视频"
                          f"（支持 {', '.join(VIDEO_EXTS)}）")

    # 目录里可能堆了多场录播；只投一场，否则会把不同场次混成同一稿件的分 P
    all_groups = group_by_session(videos)
    if len(all_groups) > 1:
        picked = pick_session(videos, hint)
        log(f"  目录里有 {len(all_groups)} 场录播，只投其中一场"
            f"（{len(picked)} 个文件）")
        for other_key, other in all_groups.items():
            if other_key != session_key(picked[0]):
                log(f"    跳过：{other[0].name}"
                    f"{f' 等 {len(other)} 个' if len(other) > 1 else ''}")
        videos = picked

    log(f"  待投稿 {len(videos)} 个文件：")
    for i, v in enumerate(videos, 1):
        log(f"    P{i}  {v.name}  ({v.stat().st_size / 1048576:.1f} MB)")

    # 封面：默认用「当天最早那个视频」的首帧，比录播姬的静态封面更贴近内容
    cover = None
    if opts.cover:
        cover = find_cover(folder, opts.cover, videos[0] if videos else None)
    elif opts.cover_source == "firstframe":
        target_video = earliest_video(videos)
        if target_video is not videos[0]:
            log(f"  封面取自当天最早的视频：{target_video.name}")
        ff = (cfg.get("ffmpegPath") or "").strip() or None
        cover = first_frame_cover(target_video, ff, at=opts.cover_at)
        if cover is None:
            log("  首帧截取失败，退回目录里的图片")
            cover = find_cover(folder, "", target_video)
    else:
        cover = find_cover(folder, "", videos[0] if videos else None)

    # 标题：模板里的 {date}/{title} 等占位符按文件名替换
    info = parse_recording_name(videos[0]) if videos else {}
    title = render_title(opts.title_template, info, folder, videos)
    title = safe_title(title)
    log(f"  标题：{title}（{len(title)} 字符）")

    # 定时发布：录制日期 + N 天的指定钟点
    dtime = None
    if opts.schedule_hour is not None:
        raw_dtime = schedule_timestamp(info, opts.schedule_hour, opts.schedule_days)
        if raw_dtime is None:
            log("  定时发布：文件名里没解析出日期，改为立即发布")
        else:
            dtime = validate_dtime(raw_dtime, log=log)
            if dtime is not None:
                when = datetime.datetime.fromtimestamp(dtime)
                log(f"  定时发布：{when:%Y-%m-%d %H:%M}（录制日 +{opts.schedule_days} 天）")
    if cover:
        log(f"  封面：{cover.name}")
    else:
        log("  封面：无（B 站会自动截帧）")

    # 判断走哪条路：Cookie 直投 还是 biliup
    use_cookie = (str((cfg.get("upload") or {}).get("method", "cookie")).lower()
                  == "cookie") and bool(_resolve_cookie_text(cfg))

    if dry_run:
        if use_cookie:
            log("  [预演] 投稿方式：Cookie 直投")
            log(f"    将上传 {len(videos)} 个文件到 B 站（UPOS 分片上传）")
            log(f"    然后提交稿件：tid={opts.tid} 标题={title}")
            return {"status": "dry_run", "method": "cookie",
                    "videos": [str(v) for v in videos],
                    "title": title, "tid": opts.tid, "dtime": dtime}
        # 预演不检查 biliup / cookies 是否存在，方便先确认命令对不对
        biliup = Path((cfg.get("upload") or {}).get("biliupPath", "") or "biliup.exe")
        cookie = Path(opts.cookie_file or "cookies.json")
        cmd = build_command(biliup, videos, opts, title, cover, cookie, dtime)
        log("  [预演] 投稿方式：biliup")
        log("    " + " ".join(f'"{c}"' if " " in str(c) else str(c) for c in cmd))
        return {"status": "dry_run", "method": "biliup",
                "command": [str(c) for c in cmd],
                "videos": [str(v) for v in videos],
                "dtime": dtime}

    # 优先用浏览器 Cookie 直投（不需要 access_token）
    if use_cookie:
        info = upload_by_cookie(folder, cfg, videos, opts, title, cover,
                                dtime, log=log)
        finalize_uploaded_videos(folder, videos, opts, log=log)
        return info

    global _LAST_LINE_NAME
    _LAST_LINE_NAME = ""
    biliup = find_biliup((cfg.get("upload") or {}).get("biliupPath", ""))
    cookie = find_cookies(opts.cookie_file, near=folder)

    total = sum(v.stat().st_size for v in videos if v.exists())
    size_hint = f"{total / 1048576:.0f} MB" if total < 1024 ** 3 \
        else f"{total / 1024 ** 3:.2f} GB"
    log(f"  正在上传… {size_hint}（线路 {opts.line}，多 P 会合成同一个稿件）")
    log("  " + "-" * 52)

    # biliup writes checkpoints into TMP/TEMP and cwd; make sure all three
    # point to a writable directory inside the workspace.
    tmp_dir = _ensure_writable_dir(biliup_temp_dir(cfg))
    env = _biliup_env(tmp_dir)
    log_path = biliup_log_dir(cfg) / f"upload_{time.strftime('%Y%m%d_%H%M%S')}.log"
    log(f"  临时目录：{tmp_dir}")
    log(f"  原始日志：{log_path}")

    attempts = max(1, opts.retry + 1)
    code, out = 0, ""
    attempt = 0
    backup_line: str | None = None
    used_line = opts.line
    probe_log = ""
    for attempt in range(1, attempts + 1):
        if attempt > 1:
            wait = opts.retry_wait * (attempt - 1)
            if wait > 0:
                log(f"  {wait:.0f} 秒后开始第 {attempt} 次尝试…")
                time.sleep(wait)

        # Progressive retry: full concurrency on main line -> reduced
        # concurrency on main line -> best probed backup line.
        if attempt == 1:
            line_name, limit = opts.line, (opts.limit or 6)
        elif attempt == 2:
            line_name, limit = opts.line, min(3, opts.limit or 6)
        else:
            if backup_line is None:
                backup_line = _pick_backup_line(probe_log or out, opts.line)
            line_name, limit = backup_line, 3
        used_line = line_name

        cmd = build_command(biliup, videos, opts, title, cover, cookie, dtime,
                            line=line_name, limit=limit)
        if attempt > 1:
            log(f"  第 {attempt}/{attempts} 次上传（线路 {line_name}，并发 {limit}）")

        code, out = _run_streaming(cmd, log, total, env=env, cwd=tmp_dir,
                                   log_path=log_path, live_tty=live_tty)
        probe_log = f"{probe_log}\n{out}" if probe_log else out

        ok, bv_found = _upload_looks_successful(out)
        if code == 0:
            break
        # 退出码非 0，但输出里有成功标志 → 实际已投出去，不能再试
        if ok:
            log(f"  注意：biliup 退出码为 {code}，但输出显示已投稿成功"
                f"{'（BV ' + bv_found + '）' if bv_found else ''}")
            log("  为避免重复投稿，不再重试。")
            break
        # 频率限制 / 风控 / 登录失效：重试只会让限制更久，直接熔断
        fatal = _detect_fatal_bilibili_error(out)
        if fatal:
            _, msg = fatal
            log(f"  ✗ {msg.splitlines()[0]}")
            raise UploadError(msg)

        if attempt < attempts:
            log(f"  ✗ 第 {attempt} 次上传失败（退出码 {code}）")
        else:
            log(f"  ✗ 已重试 {opts.retry} 次仍失败")

    log("  " + "-" * 52)
    ok, _bv_checked = _upload_looks_successful(out)
    if code != 0 and not ok:
        raise UploadError(
            f"biliup 上传失败（退出码 {code}，已尝试 {attempt} 次）：\n"
            f"{out[-2000:]}")

    # biliup 成功时会打印 BV 号
    bv = re.search(r"BV[0-9A-Za-z]{10}", out)
    info = {
        "status": "uploaded",
        "bvid": bv.group(0) if bv else "",
        "title": title,
        "parts": len(videos),
        "files": [v.name for v in videos],
        "line": used_line,
        "dtime": dtime,
    }
    write_marker(folder, info)
    log(f"  投稿完成{'，BV ' + info['bvid'] if info['bvid'] else ''}")
    finalize_uploaded_videos(folder, videos, opts, log=log)
    return info


def _upload_looks_successful(out: str) -> tuple[bool, str]:
    """从 biliup 的输出判断这次投稿是否其实成功了。

    返回 ``(是否成功, BV 号)``。

    只认 BV 号或明确的「投稿成功」文案；``All files uploaded`` 只说明分片
    传完了，不代表 ``add/v3`` 提交成功，不能当作成功标志。
    """
    out = out or ""
    bv = ""
    m = re.search(r"BV[0-9A-Za-z]{10}", out)
    if m:
        bv = m.group(0)
    submitted = "投稿成功" in out
    return bool(bv or submitted), bv


def _detect_fatal_bilibili_error(text: str) -> tuple[str, str] | None:
    """Detect Bilibili error codes that must abort immediately (no retry)."""
    if not text:
        return None
    if "投稿过于频繁" in text:
        return "21566", FATAL_ERROR_MESSAGES["21566"]
    for code, pattern in _FATAL_CODE_PATTERNS:
        if pattern.search(text):
            return code, FATAL_ERROR_MESSAGES[code]
    return None


def _extract_http_code(text: str) -> str:
    m = re.search(r"HTTP(?:\s+status)?[^0-9]{0,24}\(\s*(\d{3})\b", text, re.I)
    if m:
        return m.group(1)
    m = re.search(r"\b(?:code|status)\s*[:=]\s*(-?\d{3,5})\b", text, re.I)
    if m:
        return m.group(1)
    m = re.search(
        r"\b([45]\d{2})\s+(?:Internal|Bad|Service|Gateway|Forbidden|Request|Too|Not|Error)",
        text, re.I)
    if m:
        return m.group(1)
    m = re.search(r"\b(500|502|503|504|412|429|408)\b", text)
    if m:
        return m.group(1)
    return ""


def _extract_part_number(text: str) -> str:
    m = re.search(r"partNumber\s*[=: ]\s*(\d+)", text, re.I)
    if m:
        return m.group(1)
    m = re.search(r"\bpart\s*#?\s*(\d+)\b", text, re.I)
    if m:
        return m.group(1)
    return ""


def _extract_line_name(text: str) -> str:
    m = re.search(r"(?:^|[\s,{(])line\s*[:=]\s*\"?([A-Za-z0-9_-]+)\"?", text, re.I)
    if m:
        return m.group(1).lower()
    m = re.search(r"upcdn([a-z0-9]+)\.bilivideo\.com", text, re.I)
    if m:
        return m.group(1).lower()
    return ""


def _format_biliup_error(body: str) -> str:
    """Keep HTTP status / partNumber / line name even for long error lines."""
    text = re.sub(r"\s+", " ", body).strip()
    code = _extract_http_code(text)
    part = _extract_part_number(text)
    line_name = _extract_line_name(text) or _LAST_LINE_NAME
    summary = text if len(text) <= 180 else text[:177] + "…"
    tags = []
    if code and code not in summary:
        tags.append(f"HTTP {code}")
    if part and f"partNumber={part}" not in summary:
        tags.append(f"partNumber={part}")
    if line_name and line_name not in summary.lower():
        tags.append(f"线路 {line_name}")
    if tags:
        summary += "（" + "，".join(tags) + "）"
    return summary


def _pick_backup_line(out: str, primary: str) -> str:
    """Pick the best available backup line from biliup probe output."""
    candidates: list[tuple[int, str]] = []
    for m in re.finditer(r"Line\s*\{([^}]*)\}", out or ""):
        block = m.group(1)
        pm = re.search(r"probe_url:\s*\"([^\"]+)\"", block)
        if not pm or "OK" not in pm.group(1):
            continue
        lm = re.search(r"(?:^|[\s,{])line\s*[:=]\s*\"?([A-Za-z0-9_-]+)\"?",
                       block, re.I)
        name = lm.group(1).lower() if lm else _extract_line_name(pm.group(1))
        if not name or name == primary:
            continue
        cm = re.search(r"cost:\s*(\d+)", block)
        cost = int(cm.group(1)) if cm else 0
        candidates.append((cost, name))
    if candidates:
        candidates.sort(key=lambda item: (item[0], item[1]))
        return candidates[0][1]
    for name in FALLBACK_LINES:
        if name != primary:
            return name
    return primary


def _format_biliup_line(raw: str) -> str | None:
    """把 biliup 的日志行整理成给人看的一行。

    原始行形如::

        2026-12-13 01:10:24  INFO biliup: Retry attempt #1. Sleeping 2.32 ...
        2026-12-13 01:06:47  INFO biliup_cli::uploader: number of concurrent futures: 6

    返回 ``None`` 表示这行不值得显示（纯噪音）。
    """
    global _LAST_LINE_NAME
    line = raw.strip()
    if not line:
        return None

    # 去掉 ANSI 颜色
    line = re.sub(r"\x1b\[[0-9;]*m", "", line)

    m = re.match(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s+\w+\s+([\w:]+):\s*(.*)$",
                 line)
    if not m:
        # 不是标准日志行（比如错误堆栈），原样返回
        return line if len(line) < 300 else line[:300] + "…"

    stamp, target, body = m.group(1), m.group(2), m.group(3).strip()
    clock = stamp[11:16]          # 只留 HH:MM，省地方

    # 噪音过滤
    if "credential:" in target and "cookie" in body.lower():
        return None
    if body.startswith("Line {"):
        line_name = _extract_line_name(body)
        if line_name:
            _LAST_LINE_NAME = line_name
        return None
    if body.startswith("pre_upload:"):
        return None

    if "Retry attempt" in body:
        details = []
        code = _extract_http_code(body)
        if code:
            details.append(f"HTTP {code}")
        part = _extract_part_number(body)
        if part:
            details.append(f"partNumber={part}")
        line_name = _extract_line_name(body) or _LAST_LINE_NAME
        if line_name:
            details.append(f"线路 {line_name}")
        msg = "⚠ 服务端异常，biliup 自动重试"
        if details:
            msg += "（" + "，".join(details) + "）"
        return f"  [{clock}] {msg}"
    if "concurrent futures" in body:
        n = re.search(r"(\d+)", body)
        return f"  [{clock}] 开始上传（{n.group(1) if n else '?'} 并发）"
    if "all files uploaded" in body.lower():
        return f"  [{clock}] ✓ 所有分片上传完成"
    if "no checkpoint" in body.lower():
        return f"  [{clock}] 无断点记录，从头开始上传"
    if "found checkpoint" in body.lower():
        m2 = re.search(r"with (\d+) uploaded", body)
        return f"  [{clock}] 发现断点，从第 {m2.group(1) if m2 else '?'} 个分片续传"
    if "checkpoint saved" in body.lower():
        return f"  [{clock}] 分片进度已保存"
    if body.startswith("user:"):
        return f"  [{clock}] {body}"
    if body.startswith("http"):
        return f"  [{clock}] 封面已上传"
    if "upload completed" in body.lower():
        return f"  [{clock}] ✓ 上传完成"
    if "failed to save checkpoint" in body.lower():
        # 临时目录不可写时会报这个，不影响投稿本身
        return f"  [{clock}] 断点保存失败（不影响本次投稿；请检查临时目录权限）"
    if ("error" in body.lower() or "fail" in body.lower()
            or "timeout" in body.lower() or "timed out" in body.lower()):
        return f"  [{clock}] ✗ {_format_biliup_error(body)}"

    return f"  [{clock}] {body}" if len(body) < 160 else None


def _run_streaming(cmd: list[str], log, total_bytes: int = 0, *,
                   env: dict[str, str] | None = None,
                   cwd: str | Path | None = None,
                   log_path: str | Path | None = None,
                   live_tty: bool = False) -> tuple[int, str]:
    """跑 biliup，边跑边打印它的输出，并每 30 秒打一次心跳。

    返回 ``(退出码, 完整输出)``。原始未过滤 stdout/stderr 会完整追加写入
    ``log_path``；``live_tty=True`` 时直接继承终端以保留 biliup 原生动态
    进度条（此时无法捕获输出，只能依赖退出码判断结果）。
    """
    import threading
    import time as _time

    run_env = dict(os.environ) if env is None else dict(env)
    run_env.setdefault("PYTHONIOENCODING", "utf-8")
    cwd_arg = str(cwd) if cwd else None

    log_fh = None
    if log_path:
        lp = Path(log_path)
        lp.parent.mkdir(parents=True, exist_ok=True)
        log_fh = lp.open("a", encoding="utf-8", errors="replace")
        log_fh.write(
            f"\n===== {_time.strftime('%Y-%m-%d %H:%M:%S')} cmd: "
            f"{' '.join(str(c) for c in cmd)}\n")
        log_fh.write(f"===== TMP={run_env.get('TMP', '')} cwd={cwd_arg or ''}\n")
        log_fh.flush()

    try:
        if live_tty:
            proc = subprocess.Popen(cmd, env=run_env, cwd=cwd_arg)
            code = proc.wait()
            if log_fh:
                log_fh.write(f"===== exit code: {code}\n")
                log_fh.flush()
            return code or 0, ""

        # biliup 输出是 UTF-8；显式声明，否则在 chcp 936 的控制台里会显示乱码
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            env=run_env, cwd=cwd_arg,
        )

        collected: list[str] = []
        started = _time.time()
        stopped = threading.Event()

        def heartbeat() -> None:
            """每 30 秒提醒一次，让人知道没死。"""
            while not stopped.wait(30):
                mins = (_time.time() - started) / 60.0
                log(f"  [{_time.strftime('%H:%M')}] 仍在上传… 已用时 {mins:.0f} 分钟")

        beat = threading.Thread(target=heartbeat, daemon=True)
        beat.start()
        try:
            for raw in proc.stdout:              # type: ignore[union-attr]
                collected.append(raw)
                if log_fh:
                    log_fh.write(raw)
                    log_fh.flush()
                pretty = _format_biliup_line(raw)
                if pretty:
                    log(pretty)
            proc.wait()
        finally:
            stopped.set()
            if proc.stdout is not None:
                proc.stdout.close()
        if log_fh:
            log_fh.write(f"===== exit code: {proc.returncode}\n")
            log_fh.flush()
        return proc.returncode or 0, "".join(collected)
    finally:
        if log_fh:
            log_fh.close()


def _resolve_cookie_text(cfg: dict) -> str:
    """找一份可用于投稿的浏览器 Cookie 串。

    优先级：config.cookie（含 config.local.json）→ cookies.json 里的
    cookie_info。都没有就返回空串。
    """
    legacy = str(cfg.get("cookie") or "").strip()
    if legacy and "SESSDATA=" in legacy:
        return legacy

    # 从 biliup 的 cookies.json 拼（如果那是浏览器 Cookie 格式）
    path = Path(__file__).resolve().parent.parent / "cookies.json"
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig",
                                           errors="replace"))
        except (json.JSONDecodeError, OSError):
            return ""
        cks = (data.get("cookie_info") or {}).get("cookies") or []
        pairs = [f"{c.get('name')}={c.get('value')}" for c in cks
                 if c.get("name") and c.get("value") is not None]
        joined = "; ".join(pairs)
        if "SESSDATA=" in joined:
            return joined
    return ""


def upload_by_cookie(folder: Path, cfg: dict, videos: list[Path],
                     opts: "UploadOptions", title: str, cover: Path | None,
                     dtime: int | None, log=print,
                     *, on_progress=None, cancel_event=None) -> dict:
    """用浏览器 Cookie 直接投稿（不需要 access_token）。

    走 UPOS 链路：preupload → 分片上传 → 合并 → 提交稿件。
    """
    import importlib.util as _ilu
    _cu_path = Path(__file__).resolve().parent / "cookie_upload.py"
    _spec = _ilu.spec_from_file_location("_ed_cookie_upload", _cu_path)
    cu = _ilu.module_from_spec(_spec)
    sys.modules["_ed_cookie_upload"] = cu
    _spec.loader.exec_module(cu)

    cookie = _resolve_cookie_text(cfg)
    if not cookie:
        raise UploadError("没有可用的浏览器 Cookie")

    upload_cfg = cfg.get("upload") or {}
    insecure = bool(upload_cfg.get("insecureTls") or upload_cfg.get("insecure_tls"))
    client = cu.CookieClient(cookie, log=log, insecure_tls=insecure)
    concurrency = int(upload_cfg.get("concurrency") or opts.concurrency or 3)
    checkpoint_dir = _cookie_checkpoint_dir(cfg)
    log(f"  投稿方式：Cookie 直投（{len(videos)} 个分P）")
    log("  " + "-" * 52)

    uploaded: list[dict] = []
    try:
        for i, v in enumerate(videos, 1):
            log(f"    [{i}/{len(videos)}] {v.name}")
            uploaded.append(cu.upload_file(
                client, v, line=opts.line,
                concurrency=concurrency,
                on_progress=on_progress,
                cancel_event=cancel_event,
                checkpoint_dir=checkpoint_dir))

        log("  " + "-" * 52)
        log("  正在提交稿件…")

        cover_url = ""
        if cover:
            try:
                cover_url = cu.upload_cover(client, cover)
                log(f"    封面已上传：{cover_url}")
            except cu.CookieUploadFatalError:
                raise
            except cu.CookieUploadError as exc:
                log(f"    [警告] 封面上传失败，B 站会自动截帧：{exc}")

        data = cu.submit(
            client, title, uploaded,
            tid=opts.tid, tag=opts.tags, desc=opts.desc,
            source=opts.source, cover=cover_url, dtime=dtime,
            no_reprint=opts.no_reprint, copyright_=opts.copyright_,
            extra_fields=opts.extra_fields)
    except cu.CookieUploadError as exc:
        fatal_code = getattr(exc, "code", None)
        if fatal_code is not None and str(fatal_code) in FATAL_ERROR_MESSAGES:
            msg = FATAL_ERROR_MESSAGES[str(fatal_code)]
            log(f"  ✗ {msg.splitlines()[0]}")
            raise UploadError(msg) from exc
        detected = _detect_fatal_bilibili_error(str(exc))
        if detected:
            _, msg = detected
            log(f"  ✗ {msg.splitlines()[0]}")
            raise UploadError(msg) from exc
        if isinstance(exc, cu.CookieUploadCancelled):
            raise UploadError("投稿已取消") from exc
        raise UploadError(f"Cookie 投稿失败：{exc}") from exc

    bv = data.get("bvid") or ""
    info = {
        "status": "uploaded",
        "bvid": bv,
        "aid": data.get("aid"),
        "title": title,
        "parts": len(videos),
        "files": [v.name for v in videos],
        "line": opts.line,
        "dtime": dtime,
        "method": "cookie",
    }
    write_marker(folder, info)
    log(f"  投稿完成{'，BV ' + bv if bv else ''}")
    return info


def upload_after_burn(folder: Path, cfg: dict, *, hint: Path | None = None,
                      live_tty: bool = False, log=print) -> dict | None:
    """压制流程的收尾钩子：``upload.enabled`` 为真时才投。

    任何失败都只打印警告，不影响已经压制好的成品 —— 视频还在，
    用户可以手动重投。
    """
    opts = UploadOptions.from_config(cfg)
    if not opts.enabled:
        return None
    log("")
    log("[投稿]")
    try:
        return upload(folder, cfg, hint=hint, live_tty=live_tty, log=log)
    except UploadError as exc:
        log(f"  [警告] 自动投稿失败：{exc}")
        log("  视频已生成，可稍后手动重投。")
        return None

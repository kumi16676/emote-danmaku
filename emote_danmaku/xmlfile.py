"""Read 录播姬 (BililiveRecorder) danmaku XML and harvest its emote metadata.

录播姬 writes one ``<d>`` element per comment::

    <d p="12.345,1,25,16777215,1690000000000,0,10001,0" user="观众">[妙啊]</d>

With "录制弹幕原始数据" enabled it also stores the raw JSON of the message in a
``raw`` attribute, and *that* is where Bilibili puts the emote table::

    info[0][15].extra = "{\\"emots\\":{\\"[妙啊]\\":{\\"emoticon_unique\\":\\"official_109\\",
                        \\"url\\":\\"https://i0.hdslb.com/bfs/live/....png\\", ...}}}"

So a recording already contains everything needed to build the emote library,
as long as raw recording is on.  ``harvest`` extracts those entries; the CLI can
then download exactly the images that were used in that recording.
"""

from __future__ import annotations

import dataclasses
import json
import re
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path

INVALID_XML = re.compile(
    "[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ufeff\ufffe\uffff]"
)

#: 录播姬 XML 元素/属性正则（shift_xml.py 共用）
TIMED_TAGS = ("d",)
TS_TAGS = ("gift", "guard", "sc")
ALL_TAGS = TIMED_TAGS + TS_TAGS
ELEMENT_RE = re.compile(
    r'<(?P<tag>' + "|".join(ALL_TAGS) + r')\b(?P<attrs>[^>]*?)>'
    r'(?P<body>.*?)</(?P=tag)>'
    r'|<(?P<self>' + "|".join(ALL_TAGS) + r')\b(?P<self_attrs>[^>]*?)/>',
    re.S,
)
P_ATTR_RE = re.compile(r'\bp="(?P<p>[^"]*)"', re.S)
TS_ATTR_RE = re.compile(r'\bts="(?P<ts>[^"]*)"', re.S)


@dataclasses.dataclass
class Danmaku:
    time: float
    mode: int
    size: int
    color: int
    user: str
    text: str

    @property
    def is_scroll(self) -> bool:
        return self.mode in (1, 2, 3)

    @property
    def is_top(self) -> bool:
        return self.mode in (4, 5)

    @property
    def is_bottom(self) -> bool:
        return self.mode == 4

    def tokens(self) -> list[str]:
        return re.findall(r"\[[^\[\]\n]{1,40}\]", self.text)


@dataclasses.dataclass
class EmoteInfo:
    code: str            # "[妙啊]"
    unique: str          # "official_109"
    url: str
    width: int = 0
    height: int = 0


@dataclasses.dataclass
class HarvestResult:
    emotes: dict[str, EmoteInfo]
    raw_comments: int
    total_comments: int
    tokens: dict[str, int]


def parse_xml(path: str | Path) -> list[Danmaku]:
    """Parse a 录播姬/主站 XML file into danmaku records (text only)."""
    text = Path(path).read_text(encoding="utf-8-sig", errors="replace")
    text = INVALID_XML.sub("", text)
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        # 录播姬 files are not always well-formed after a crash; recover what we can
        root = _recover(text)
        if root is None:
            raise
    out: list[Danmaku] = []
    for node in root.iter("d"):
        p = (node.get("p") or "").split(",")
        if len(p) < 4:
            continue
        try:
            t = float(p[0])
        except ValueError:
            continue
        out.append(Danmaku(
            time=t,
            mode=int(float(p[1] or 1)) if p[1] else 1,
            size=int(float(p[2] or 25)) if p[2] else 25,
            color=int(float(p[3] or 16777215)) if p[3] else 16777215,
            user=node.get("user") or "",
            text=(node.text or "").strip(),
        ))
    return out


def _recover(text: str):
    """Best-effort parse of a truncated XML file: keep complete ``<d>`` nodes."""
    body = text[text.find("<i"):] if "<i" in text else text
    close = body.rfind("</i>")
    if close != -1:
        body = body[: close + 4]
    else:
        body += "</i>"
    try:
        return ET.fromstring(body)
    except ET.ParseError:
        pass
    # drop the tail element that was cut mid-write and retry
    cut = body.rfind("<d ")
    if cut == -1:
        return None
    try:
        return ET.fromstring(body[:cut] + "</i>")
    except ET.ParseError:
        return None


def harvest_emotes(path: str | Path) -> HarvestResult:
    """Collect emote metadata from the ``raw`` attributes of a 录播姬 XML."""
    text = Path(path).read_text(encoding="utf-8-sig", errors="replace")
    text = INVALID_XML.sub("", text)
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        root = _recover(text)
    emotes: dict[str, EmoteInfo] = {}
    tokens: dict[str, int] = {}
    raw_comments = 0
    total = 0
    if root is None:
        return HarvestResult(emotes, 0, 0, tokens)
    for node in root.iter("d"):
        total += 1
        body = (node.text or "").strip()
        for token in re.findall(r"\[[^\[\]\n]{1,40}\]", body):
            tokens[token] = tokens.get(token, 0) + 1
        raw = node.get("raw")
        if not raw:
            continue
        raw_comments += 1
        try:
            payload = json.loads(raw)
        except Exception:
            continue
        for code, info in _iter_emots(payload).items():
            if code not in emotes:
                emotes[code] = info
    return HarvestResult(emotes, raw_comments, total, tokens)


def _bracket_code(text: str) -> str:
    text = str(text or "").strip()
    if not text:
        return ""
    if text.startswith("[") and text.endswith("]"):
        return text
    return f"[{text}]"


def _slot_emote_code(item: dict, message_text: str) -> str:
    """Pick a ``[token]`` key for an ``info[0][13]`` big/single emote."""
    for key in ("text", "emoji"):
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            return _bracket_code(val)
    msg = str(message_text or "").strip()
    if msg.startswith("[") and msg.endswith("]"):
        return msg
    unique = item.get("emoticon_unique") or item.get("unique")
    if isinstance(unique, str) and unique.strip():
        return _bracket_code(unique)
    return "[emote]"


def _iter_slot13(slot, message_text: str) -> list[tuple[str, EmoteInfo]]:
    """Parse ``info[0][13]`` big / single-image emote metadata."""
    if isinstance(slot, str):
        raw = slot.strip()
        if not raw or raw in ("{}", "null", "None"):
            return []
        if raw.startswith("http://") or raw.startswith("https://") \
                or raw.startswith("//"):
            return [(_slot_emote_code({}, message_text),
                     EmoteInfo(code=_slot_emote_code({}, message_text),
                               unique="", url=_normalize_emote_url(raw)))]
        try:
            slot = json.loads(raw)
        except Exception:
            return []
    items = slot if isinstance(slot, list) else [slot]
    out: list[tuple[str, EmoteInfo]] = []
    for item in items:
        if isinstance(item, str):
            item = {"url": item}
        if not isinstance(item, dict):
            continue
        url = _normalize_emote_url(item.get("url") or "")
        if not url:
            continue
        code = _slot_emote_code(item, message_text)
        try:
            width = int(item.get("width") or 0)
        except (TypeError, ValueError):
            width = 0
        try:
            height = int(item.get("height") or 0)
        except (TypeError, ValueError):
            height = 0
        out.append((code, EmoteInfo(
            code=code,
            unique=str(item.get("emoticon_unique")
                       or item.get("unique") or ""),
            url=url,
            width=width,
            height=height,
        )))
    return out


def _normalize_emote_url(url: str) -> str:
    url = str(url or "").strip()
    if url.startswith("//"):
        return "https:" + url
    if url.startswith("http://") and ".hdslb.com" in url:
        return "https://" + url[len("http://"):]
    return url


def _iter_emots(payload) -> dict[str, EmoteInfo]:
    """Yield ``[code] -> EmoteInfo`` from one DANMU_MSG raw payload.

    Handles both emote tables:

    * ``info[0][15].extra.emots`` (string or object form);
    * ``info[0][13]`` big / single-image emote metadata (dict, list or JSON
      string).
    """
    found: dict[str, EmoteInfo] = {}
    info = payload.get("info") if isinstance(payload, dict) else None
    if not isinstance(info, list) or not info or not isinstance(info[0], list):
        return found
    message_text = str(info[1]) if len(info) > 1 and isinstance(info[1], str) else ""

    slot = info[0][15] if len(info[0]) > 15 else None
    extra = None
    if isinstance(slot, dict):
        extra = slot.get("extra")
    if isinstance(extra, str):
        try:
            extra = json.loads(extra)
        except Exception:
            extra = None
    emots = extra.get("emots") if isinstance(extra, dict) else None
    if isinstance(emots, dict):
        for code, item in emots.items():
            if not isinstance(item, dict):
                continue
            url = _normalize_emote_url(item.get("url") or "")
            if not url:
                continue
            found.setdefault(code, EmoteInfo(
                code=code,
                unique=item.get("emoticon_unique") or "",
                url=url,
                width=int(item.get("width") or 0),
                height=int(item.get("height") or 0),
            ))

    slot13 = info[0][13] if len(info[0]) > 13 else None
    for code, emote in _iter_slot13(slot13, message_text):
        found.setdefault(code, emote)
    return found


def image_url_for(code: str, harvest: HarvestResult) -> str | None:
    info = harvest.emotes.get(code)
    return info.url if info else None


def unique_for(code: str, harvest: HarvestResult) -> str | None:
    info = harvest.emotes.get(code)
    return info.unique if info else None

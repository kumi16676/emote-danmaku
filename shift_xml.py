#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""shift_xml.py —— 把录播姬弹幕 XML 的时间戳整体偏移。

适用场景
--------
* 录播姬开录比直播晚了几分钟，弹幕比视频「晚」了 —— 用负数往回拉；
* 视频被剪掉了开头一段，弹幕要跟着前移 —— 同样用负数；
* 视频前面拼接了片头，弹幕要往后推 —— 用正数；
* 只想截取某一段（例如 1:00:00 ~ 2:00:00）单独出片。

只改时间，不动任何其他内容：``raw`` 原始数据、样式表、礼物/SC 节点、
文件头注释全部原样保留，因此改完仍可直接喂给 DanmakuFactory。

用法
----
    python shift_xml.py 输入.xml --offset -90              # 整体前移 90 秒
    python shift_xml.py 输入.xml --offset 1:30             # 后移 1 分 30 秒
    python shift_xml.py 输入.xml --offset -0:05:00 -o out.xml
    python shift_xml.py 输入.xml --offset -30 --drop-negative   # 前移后丢掉变负的弹幕
    python shift_xml.py 输入.xml --crop 1:00:00 2:00:00    # 只保留这一段的弹幕

``--offset`` 的符号约定：**正数 = 弹幕往后（变晚），负数 = 往前（变早）**。
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

#: 带 ``p`` 属性的元素；p 的第一段是秒级时间，第五段是毫秒时间戳
TIMED_TAGS = ("d",)

#: 用 ``ts`` 属性记录时间的元素（礼物 / 舰长 / SC）。录播姬对这三类不用 p。
TS_TAGS = ("gift", "guard", "sc")

#: 所有需要改时间的元素
ALL_TAGS = TIMED_TAGS + TS_TAGS

#: 匹配一个完整的元素：``<d ... p="..." ...>正文</d>``（自闭合也支持）。
#: 删除时必须吃掉整个元素，只删开头标签会留下残片，把 XML 弄坏。
#: 两个分支都要捕获 attrs —— 礼物是自闭合的 ``<gift ... />``，漏了就拿不到 ts。
ELEMENT_RE = re.compile(
    r'<(?P<tag>' + "|".join(ALL_TAGS) + r')\b(?P<attrs>[^>]*?)>'
    r'(?P<body>.*?)</(?P=tag)>'
    r'|<(?P<self>' + "|".join(ALL_TAGS) + r')\b(?P<self_attrs>[^>]*?)/>',
    re.S,
)

#: 元素内部的 p 属性（普通弹幕）
P_ATTR_RE = re.compile(r'\bp="(?P<p>[^"]*)"', re.S)

#: 元素内部的 ts 属性（礼物 / 舰长 / SC）
TS_ATTR_RE = re.compile(r'\bts="(?P<ts>[^"]*)"', re.S)

#: XML 1.0 不允许的控制字符，录播姬偶尔会写进来
INVALID_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ufeff\ufffe\uffff]")


def parse_time(text: str) -> float:
    """把 ``90`` / ``1:30`` / ``0:01:30`` / ``1:02:03.5`` 解析成秒。"""
    text = str(text).strip()
    if not text:
        raise ValueError("时间是空的")
    negative = text.startswith("-")
    if negative:
        text = text[1:]
    parts = text.split(":")
    if len(parts) > 3:
        raise ValueError(f"时间格式无法识别：{text}")
    try:
        values = [float(p) for p in parts]
    except ValueError:
        raise ValueError(f"时间格式无法识别：{text}") from None
    seconds = 0.0
    for value in values:                     # 依次按 时:分:秒 累加
        seconds = seconds * 60 + value
    return -seconds if negative else seconds


def format_time(seconds: float) -> str:
    """秒 -> ``1:02:03.500``（去掉不必要的小数位）。"""
    negative = seconds < 0
    seconds = abs(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    body = f"{int(h)}:{int(m):02d}:{s:06.3f}" if h else f"{int(m)}:{s:06.3f}"
    body = body.rstrip("0").rstrip(".")
    return ("-" if negative else "") + body


def _split_p(p: str) -> list[str]:
    return p.split(",")


def _join_p(fields: list[str]) -> str:
    return ",".join(fields)


def shift_xml(text: str, offset: float,
              crop: tuple[float, float] | None = None,
              drop_negative: bool = False) -> tuple[str, dict]:
    """Return ``(new_text, stats)``.

    ``offset`` is added to every timestamp.  ``crop`` keeps only entries inside
    ``[start, end)`` *before* the offset is applied, which is what you want when
    extracting a slice of a recording.

    普通弹幕用 ``p`` 属性（首段秒、第五段毫秒时间戳），而礼物 / 舰长 / SC 用
    ``ts`` 属性，两者都要跟着改，否则礼物框会比弹幕错位。

    Matching works on whole elements: dropping an entry has to remove its closing
    tag too, otherwise the file stops being valid XML.
    """
    stats = {
        "total": 0, "shifted": 0, "dropped_negative": 0,
        "dropped_crop": 0, "unparsed": 0, "min_time": None, "max_time": None,
        "danmaku": 0, "ts_items": 0,
    }

    def record(new_time: float) -> None:
        lo, hi = stats["min_time"], stats["max_time"]
        stats["min_time"] = new_time if lo is None else min(lo, new_time)
        stats["max_time"] = new_time if hi is None else max(hi, new_time)

    def handle(match: re.Match) -> str:
        tag = match.group("tag") or match.group("self")
        whole = match.group(0)
        attrs = match.group("attrs")
        if attrs is None:
            attrs = match.group("self_attrs") or ""

        pm = P_ATTR_RE.search(attrs)
        tm = TS_ATTR_RE.search(attrs)
        if not pm and not tm:
            return whole

        stats["total"] += 1
        is_danmaku = bool(pm)

        # ---- 取原始时间 ----
        if is_danmaku:
            fields = _split_p(pm.group("p"))
            if len(fields) < 2:
                stats["unparsed"] += 1
                return whole
            try:
                seconds = float(fields[0])
            except ValueError:
                stats["unparsed"] += 1
                return whole
        else:
            try:
                seconds = float(tm.group("ts"))
            except ValueError:
                stats["unparsed"] += 1
                return whole

        # ---- 裁剪 ----
        if crop is not None:
            start, end = crop
            if not (start <= seconds < end):
                stats["dropped_crop"] += 1
                return ""
            seconds -= start
            if is_danmaku:
                fields[0] = f"{seconds:.3f}"

        # ---- 偏移 ----
        new_time = seconds + offset
        if new_time < 0 and drop_negative:
            stats["dropped_negative"] += 1
            return ""
        new_time = max(0.0, new_time)

        # ---- 写回 ----
        if is_danmaku:
            fields[0] = _fmt_seconds(new_time)
            # 第 5 段是毫秒时间戳，跟着一起平移，保持两者一致
            if len(fields) >= 5 and fields[4].strip().isdigit():
                try:
                    fields[4] = str(int(int(fields[4]) + round(offset * 1000)))
                except ValueError:
                    pass
            new_attrs = (attrs[: pm.start()] + f'p="{_join_p(fields)}"'
                         + attrs[pm.end():])
            stats["danmaku"] += 1
        else:
            new_attrs = (attrs[: tm.start()] + f'ts="{_fmt_seconds(new_time)}"'
                         + attrs[tm.end():])
            stats["ts_items"] += 1

        stats["shifted"] += 1
        record(new_time)

        if match.group("self"):
            return f"<{tag}{new_attrs}/>"
        return f"<{tag}{new_attrs}>{match.group('body')}</{tag}>"

    new_text = ELEMENT_RE.sub(handle, text)
    return new_text, stats


def merge_xml_parts(parts: list[tuple[str, float]],
                    drop_negative: bool = True) -> tuple[str, dict]:
    """Merge several 录播姬 XML parts onto one timeline.

    ``parts`` is ``[(xml_text, offset_seconds), ...]``; each part is first
    shifted by its own offset (normally ``part_start - video_start``) and then
    all timed elements are merged and sorted by their new time.  The header
    (comments, styles, recorder metadata) is taken from the first part so the
    result stays a valid, directly usable 录播姬 XML.

    Entries that still fall before 0 after shifting are dropped by default:
    the video timeline is the authority, and clamping them to 0 would pile
    older comments onto the first frame.
    """
    if not parts:
        raise ValueError("至少需要一个弹幕 XML 分块")

    base = INVALID_XML.sub("", parts[0][0])
    first = ELEMENT_RE.search(base)
    if first:
        header = base[: first.start()].rstrip() + "\n"
    else:
        close = base.find("</i>")
        header = (base[:close] if close != -1 else base).rstrip() + "\n"

    events: list[tuple[float, int, str]] = []
    stats = {"chunks": len(parts), "total": 0, "shifted": 0,
             "danmaku": 0, "ts_items": 0, "unparsed": 0,
             "dropped_negative": 0, "min_time": None, "max_time": None}
    seq = 0
    for text, offset in parts:
        cleaned = INVALID_XML.sub("", text)
        shifted, part_stats = shift_xml(cleaned, offset,
                                        drop_negative=drop_negative)
        for key in ("total", "shifted", "danmaku", "ts_items", "unparsed",
                    "dropped_negative"):
            stats[key] += part_stats.get(key, 0)
        for match in ELEMENT_RE.finditer(shifted):
            whole = match.group(0)
            attrs = match.group("attrs") or match.group("self_attrs") or ""
            pm = P_ATTR_RE.search(attrs)
            tm = TS_ATTR_RE.search(attrs)
            try:
                seconds = float((pm or tm).group(1).split(",")[0])
            except (AttributeError, ValueError, IndexError):
                seconds = float("inf")
            if seconds != float("inf"):
                lo, hi = stats["min_time"], stats["max_time"]
                stats["min_time"] = seconds if lo is None else min(lo, seconds)
                stats["max_time"] = seconds if hi is None else max(hi, seconds)
            events.append((seconds, seq, whole.strip()))
            seq += 1

    events.sort(key=lambda item: (item[0], item[1]))
    stats["events"] = len(events)
    body = "".join(f"  {whole}\n" for _, _, whole in events)
    return header + body + "</i>\n", stats


def time_span(text: str) -> tuple[float, float] | None:
    """Return ``(min_time, max_time)`` of all timed elements in an XML text."""
    cleaned = INVALID_XML.sub("", text)
    lo: float | None = None
    hi: float | None = None
    for match in ELEMENT_RE.finditer(cleaned):
        attrs = match.group("attrs") or match.group("self_attrs") or ""
        pm = P_ATTR_RE.search(attrs)
        tm = TS_ATTR_RE.search(attrs)
        try:
            seconds = float((pm or tm).group(1).split(",")[0])
        except (AttributeError, ValueError, IndexError):
            continue
        lo = seconds if lo is None else min(lo, seconds)
        hi = seconds if hi is None else max(hi, seconds)
    if lo is None or hi is None:
        return None
    return lo, hi


def _fmt_seconds(value: float) -> str:
    """录播姬写的是 ``4.303`` 这种三位小数，保持一致。"""
    return f"{value:.3f}"


def _normalise_argv(argv: list[str]) -> list[str]:
    """Rewrite ``--offset -90`` into ``--offset=-90``.

    argparse treats a value that starts with ``-`` as another option, so a plain
    ``--offset -90`` fails with "expected one argument".  Joining them with ``=``
    sidesteps that without asking the user to change how they type it.
    """
    out: list[str] = []
    i = 0
    value_opts = {"--offset", "--crop"}
    while i < len(argv):
        token = argv[i]
        if token in ("--offset",) and i + 1 < len(argv):
            nxt = argv[i + 1]
            if nxt.startswith("-") and not nxt.startswith("--"):
                out.append(f"{token}={nxt}")
                i += 2
                continue
        out.append(token)
        i += 1
    return out


def main(argv: list[str] | None = None) -> int:
    argv = _normalise_argv(list(sys.argv[1:] if argv is None else argv))
    parser = argparse.ArgumentParser(
        prog="shift_xml.py",
        description="把录播姬弹幕 XML 的时间戳整体偏移（或截取其中一段）。",
        epilog=(
            "示例:\n"
            "  python shift_xml.py danmaku.xml --offset -90\n"
            "  python shift_xml.py danmaku.xml --offset 1:30 -o out.xml\n"
            "  python shift_xml.py danmaku.xml --crop 1:00:00 2:00:00\n"
            "\n正数 = 弹幕变晚，负数 = 弹幕变早。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("xml", help="录播姬导出的弹幕 XML")
    parser.add_argument("-o", "--output",
                        help="输出文件（默认 <原名>.shifted.xml）")
    parser.add_argument("--offset", default="0",
                        help="时间偏移，如 -90 / 1:30 / -0:05:00（默认 0）")
    parser.add_argument("--crop", nargs=2, metavar=("开始", "结束"),
                        help="只保留这段时间内的弹幕，并把它平移到 0 开始")
    parser.add_argument("--drop-negative", action="store_true",
                        help="偏移后时间为负的弹幕直接删除（默认夹到 0）")
    parser.add_argument("--in-place", action="store_true",
                        help="直接覆盖原文件（会先备份 .bak）")
    parser.add_argument("-q", "--quiet", action="store_true")
    args = parser.parse_args(argv)

    src = Path(args.xml)
    if not src.is_file():
        print(f"错误：找不到文件 {src}", file=sys.stderr)
        return 2

    try:
        offset = parse_time(args.offset)
    except ValueError as exc:
        print(f"错误：--offset {exc}", file=sys.stderr)
        return 2

    crop = None
    if args.crop:
        try:
            start = parse_time(args.crop[0])
            end = parse_time(args.crop[1])
        except ValueError as exc:
            print(f"错误：--crop {exc}", file=sys.stderr)
            return 2
        if end <= start:
            print("错误：--crop 的结束时间必须大于开始时间", file=sys.stderr)
            return 2
        crop = (start, end)

    raw = src.read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig", errors="replace")
    text = INVALID_XML.sub("", text)

    new_text, stats = shift_xml(text, offset, crop, args.drop_negative)

    if stats["total"] == 0:
        print("错误：文件里没有找到带 p 属性的弹幕节点", file=sys.stderr)
        return 2

    if args.in_place:
        backup = src.with_suffix(src.suffix + ".bak")
        if not backup.exists():
            backup.write_bytes(raw)
        out = src
    else:
        out = Path(args.output) if args.output else \
            src.with_name(src.stem + ".shifted.xml")

    out.write_text(new_text, encoding="utf-8-sig" if bom else "utf-8")

    if not args.quiet:
        print(f"输入  {src}")
        print(f"输出  {out}")
        print(f"偏移  {format_time(offset)}（{'后移' if offset >= 0 else '前移'}）")
        if crop:
            print(f"截取  {format_time(crop[0])} ~ {format_time(crop[1])}")
        print(f"弹幕  {stats['total']} 条，已改 {stats['shifted']} 条"
              f"（弹幕 {stats['danmaku']}，礼物/舰长/SC {stats['ts_items']}）")
        if stats["dropped_crop"]:
            print(f"      截取范围外删除 {stats['dropped_crop']} 条")
        if stats["dropped_negative"]:
            print(f"      偏移后为负删除 {stats['dropped_negative']} 条")
        if stats["unparsed"]:
            print(f"      无法解析时间、原样保留 {stats['unparsed']} 条")
        if stats["min_time"] is not None:
            print(f"新时间范围  {format_time(stats['min_time'])}"
                  f" ~ {format_time(stats['max_time'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

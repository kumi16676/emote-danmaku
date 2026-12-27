#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""auto_upload.py —— 把压制好的视频自动投稿到 B 站。

三种用法
--------
1. **双击**（推荐）：把 ``投稿.bat`` 复制到录播文件夹里双击，
   自动处理**当前目录**的所有视频。
2. **传文件夹**：``python auto_upload.py "D:/录播/20261206"``
3. **不传参数**：处理当前工作目录。

会做什么
--------
* 找出目录里压制好的视频（优先 ``*_带表情.mp4``，其次其他视频格式）；
* 按 ``part01/part02/...`` 的序号升序排好，一次性投成一个稿件的 P1/P2/P3；
* 自动找封面（``cover.jpg`` / 任意图片）、自动生成标题（取文件夹名）；
* 投完写 ``.biliup_done``，重试时秒过，不会重复投稿。

配置
----
所有参数在 ``config.json`` 的 ``upload`` 段，详见 ``参数说明.md``。

退出码
------
0 成功（含「已投过，跳过」） / 1 出错 / 2 参数或环境问题
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

def _find_project_root() -> Path:
    """定位项目目录（含 emote_danmaku/upload.py 的那一层）。

    这个脚本可能被误复制到录播文件夹里运行，所以不能只认 ``__file__`` 的父目录。
    查找顺序：
      1. 脚本所在目录本身
      2. 环境变量 EMOTE_TOOL_DIR
      3. 从脚本目录往上找 4 层（兼容放在录播子目录的情况）
      4. 脚本旁边若有 _tool_dir.txt（投稿.bat 会写），用它
    """
    def has_project(d: Path) -> bool:
        return (d / "emote_danmaku" / "upload.py").is_file()

    here = Path(__file__).resolve().parent
    if has_project(here):
        return here

    env = os.environ.get("EMOTE_TOOL_DIR", "").strip()
    if env and has_project(Path(env)):
        return Path(env)

    cur = here
    for _ in range(4):
        cur = cur.parent
        if has_project(cur):
            return cur

    marker = here / "_tool_dir.txt"
    if marker.is_file():
        try:
            cand = Path(marker.read_text(encoding="utf-8", errors="replace").strip())
            if has_project(cand):
                return cand
        except Exception:  # noqa: BLE001
            pass

    # 都找不到就退回脚本目录，后面报错时能给出准确路径
    return here


ROOT = _find_project_root()
sys.path.insert(0, str(ROOT))


def _load_upload_module():
    """Import ``emote_danmaku.upload`` without triggering the package ``__init__``.

    投稿只依赖标准库，但 ``emote_danmaku/__init__.py`` 会连带导入 ``ass.py``，
    而那个模块需要 Pillow。把 upload.py 当作独立模块加载，就避开了这条依赖链，
    投稿脚本可以跑在没装 Pillow 的 Python 上。
    """
    import importlib.util

    path = ROOT / "emote_danmaku" / "upload.py"
    spec = importlib.util.spec_from_file_location("_ed_upload", path)
    module = importlib.util.module_from_spec(spec)
    # dataclasses 需要通过 sys.modules 查回模块命名空间，先注册再执行
    sys.modules["_ed_upload"] = module
    spec.loader.exec_module(module)          # type: ignore[union-attr]
    return module


try:
    _upload = _load_upload_module()
except FileNotFoundError:
    sys.stderr.write(
        f"错误：找不到项目文件 {ROOT / 'emote_danmaku' / 'upload.py'}\n\n"
        "这个脚本需要在项目目录里运行，不能单独复制到录播文件夹。\n"
        "正确做法：\n"
        "  1) 只把 投稿.bat 复制到录播文件夹，双击它；\n"
        "  2) 或设置环境变量 EMOTE_TOOL_DIR 指向项目目录；\n"
        "  3) 或在项目目录里运行：python auto_upload.py \"录播文件夹路径\"\n"
    )
    raise SystemExit(2)
DONE_MARKER = _upload.DONE_MARKER
UploadError = _upload.UploadError
collect_videos = _upload.collect_videos
find_cover = _upload.find_cover
safe_title = _upload.safe_title
upload = _upload.upload
U_VIDEO_EXTS = _upload.VIDEO_EXTS


def load_config(path: Path) -> dict:
    """读配置，并合并 config.local.json（真实凭据放那里）。"""
    import json

    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))
    except json.JSONDecodeError as exc:
        raise SystemExit(f"配置文件格式有误（第 {exc.lineno} 行）：{path}")

    local = path.with_name("config.local.json")
    if local.is_file() and local.resolve() != path.resolve():
        try:
            override = json.loads(local.read_text(encoding="utf-8-sig",
                                                  errors="replace"))
        except json.JSONDecodeError:
            override = {}
        if isinstance(override, dict):
            for k, v in override.items():
                if not k.startswith("_"):
                    data[k] = v
    return data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="auto_upload.py",
        description="把压制好的视频自动投稿到 B 站（走 biliup-rs，强制 tx 线路）。",
        epilog=(
            "示例:\n"
            '  python auto_upload.py "D:/录播/20261206"\n'
            "  python auto_upload.py --dry-run\n"
            "  python auto_upload.py --force          # 忽略 .biliup_done 重投\n"
            "\n不传文件夹时处理当前目录。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("folder", nargs="*",
                        help="录播文件夹或视频文件（可多个，默认当前目录）")
    parser.add_argument("--config", default=str(ROOT / "config.json"))
    parser.add_argument("--dry-run", action="store_true",
                        help="只打印将执行的命令，不真的上传")
    parser.add_argument("--force", action="store_true",
                        help=f"忽略 {DONE_MARKER}，强制重新投稿")
    parser.add_argument("--pattern", default="",
                        help="只投文件名匹配该通配符的视频，如 \"*_带表情*.mp4\"")
    parser.add_argument("-q", "--quiet", action="store_true")
    args = parser.parse_args(argv)

    def log(msg: str = "") -> None:
        if not args.quiet:
            print(msg)

    # 参数既可以是文件夹，也可以是视频文件；可以给多个（拖入多选）
    hint = None
    given_list = args.folder or []
    if not given_list:
        folder = Path.cwd().resolve()
    else:
        resolved = [Path(x).resolve() for x in given_list]

        # 多个视频文件 → 取第一个当 hint，目录取它们的公共父目录
        files = [x for x in resolved if x.is_file()]
        dirs = [x for x in resolved if x.is_dir()]

        bad = [x for x in files if x.suffix.lower() not in U_VIDEO_EXTS]
        if bad:
            print(f"错误：不是视频文件：{bad[0]}", file=sys.stderr)
            return 2

        if files:
            hint = files[0]
            folder = hint.parent
        else:
            folder = dirs[0] if dirs else Path.cwd().resolve()

    if not folder.is_dir():
        print(f"错误：不是一个文件夹：{folder}", file=sys.stderr)
        return 2

    cfg = load_config(Path(args.config))
    if args.pattern:
        cfg.setdefault("upload", {})["pattern"] = args.pattern

    log("=" * 55)
    log("  自动投稿")
    log("=" * 55)
    log(f"  目录  {folder}")
    if hint:
        log(f"  指定  {hint.name}")

    try:
        result = upload(folder, cfg, dry_run=args.dry_run,
                        force=args.force, hint=hint,
                        live_tty=sys.stdout.isatty() and not args.quiet,
                        log=log)
    except UploadError as exc:
        print(f"\n错误：{exc}", file=sys.stderr)
        return 2

    log("")
    status = result.get("status")
    if status == "skipped":
        log("本次无需操作（已投稿过）。如需重投加 --force。")
    elif status == "dry_run":
        log("预演完成，未实际投稿。")
    else:
        log("完成。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

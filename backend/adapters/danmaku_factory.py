"""DanmakuFactory CLI adapter (subprocess only)."""

from __future__ import annotations

import os
import shutil
import tempfile
import time
from pathlib import Path

from .common import AdapterError, ProcessResult, emit_log, run_process

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def find_danmaku_factory(explicit: str | Path | None = None) -> Path | None:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    for env_name in ("DANMAKU_FACTORY_EXE", "DANMAKU_FACTORY"):
        val = os.environ.get(env_name, "").strip()
        if val:
            candidates.append(Path(val).expanduser())
    candidates += [
        PROJECT_ROOT / "tools" / "DanmakuFactory" / "DanmakuFactory.exe",
        PROJECT_ROOT / "tools" / "DanmakuFactory.exe",
        PROJECT_ROOT / "DanmakuFactory.exe",
    ]
    for p in candidates:
        if p.is_file():
            return p
    found = shutil.which("DanmakuFactory.exe") or shutil.which("DanmakuFactory")
    return Path(found) if found else None


def _is_ascii(path: Path) -> bool:
    try:
        str(path).encode("ascii")
        return True
    except UnicodeEncodeError:
        return False


class DanmakuFactoryAdapter:
    def __init__(self, exe: str | Path | None = None,
                 work_dir: str | Path | None = None):
        self.exe = find_danmaku_factory(exe)
        self.work_dir = Path(work_dir) if work_dir else None

    def health(self) -> dict:
        if not self.exe or not self.exe.is_file():
            return {"ok": False, "available": False, "path": "",
                    "error": {"code": "tool_missing",
                              "message": "找不到 DanmakuFactory.exe",
                              "retryable": False, "raw": ""}}
        version = ""
        try:
            proc = run_process([str(self.exe), "--version"], stage="health",
                               timeout=10)
            version = (proc.output or "").strip().splitlines()[0] if proc.output else ""
        except Exception as exc:  # noqa: BLE001
            version = f"unknown ({exc})"
        return {"ok": True, "available": True, "path": str(self.exe),
                "version": version}

    @staticmethod
    def build_args(cfg: dict | None, resolution: str) -> list[str]:
        cfg = cfg or {}
        try:
            from run_from_config import df_args
            args = list(df_args(cfg, resolution))
        except ImportError:
            args = [
                "-N", str(cfg.get("fontname") or "Microsoft YaHei"),
                "-S", str(cfg.get("fontsize") or 40),
                "-s", str(cfg.get("scrolltime") or 10),
                "-f", str(cfg.get("fixtime") or 5),
            ]
        if "--font-size-strict" not in args:
            args.append("--font-size-strict")
        return args

    def convert(self, xml_path: str | Path, out_ass: str | Path, *,
                config: dict | None = None, resolution: str = "1920x1080",
                progress_cb=None, log_cb=None, cancel_event=None) -> dict:
        xml = Path(xml_path)
        out = Path(out_ass)
        if not self.exe or not self.exe.is_file():
            raise AdapterError("tool_missing",
                               "找不到 DanmakuFactory.exe", retryable=False)
        if not xml.is_file():
            raise AdapterError("xml_not_found", f"找不到弹幕 XML：{xml}")
        out.parent.mkdir(parents=True, exist_ok=True)
        cfg = config or {}

        # Normalize negative timestamps before handing off to DanmakuFactory.
        text = xml.read_text(encoding="utf-8-sig", errors="replace")
        try:
            from run_from_config import handle_negative_entries
            mode = str(cfg.get("negativeTime", "skip")).strip().lower()
            cleaned, touched = handle_negative_entries(text, mode)
            if touched:
                xml = xml.with_name(f"{xml.stem}.noNeg{xml.suffix}")
                xml.write_text(cleaned, encoding="utf-8-sig")
        except Exception as exc:  # noqa: BLE001
            emit_log(log_cb, "make_ass",
                     f"跳过负时间戳预处理：{exc}")

        args = self.build_args(cfg, resolution)
        scratch: Path | None = None
        try:
            if _is_ascii(xml) and _is_ascii(out):
                run_xml, run_out = xml, out
            else:
                base = self.work_dir
                if base is not None:
                    base.mkdir(parents=True, exist_ok=True)
                scratch = Path(tempfile.mkdtemp(prefix="df_", dir=str(base)
                                                if base else None))
                run_xml = scratch / "input.xml"
                run_out = scratch / "output.ass"
                shutil.copyfile(xml, run_xml)
            cmd = [str(self.exe), "-o", "ass", str(run_out), "-i", "xml",
                   str(run_xml), *args, "--ignore-warnings", "--force"]
            started = time.time()
            res: ProcessResult = run_process(
                cmd, stage="make_ass", log_cb=log_cb,
                progress_cb=progress_cb, cancel_event=cancel_event)
            if res.cancelled:
                raise AdapterError("cancelled", "DanmakuFactory 已取消")
            if res.returncode != 0:
                raise AdapterError(
                    "danmaku_factory_failed",
                    f"DanmakuFactory 失败（退出码 {res.returncode}）",
                    retryable=True, raw="\n".join(res.tail[-20:]))
            produced = run_out if run_out.is_file() else out
            if not produced.is_file():
                raise AdapterError(
                    "danmaku_factory_no_output",
                    "DanmakuFactory 未输出 ASS 文件", retryable=False,
                    raw="\n".join(res.tail[-20:]))
            if produced != out:
                out.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(produced), str(out))
            return {"ok": True, "output": str(out), "command": cmd,
                    "elapsed_sec": round(time.time() - started, 3)}
        finally:
            if scratch is not None:
                shutil.rmtree(scratch, ignore_errors=True)

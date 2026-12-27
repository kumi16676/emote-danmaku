"""Task runner: executes workflow steps with progress/log/cancel support."""

from __future__ import annotations

import dataclasses
import shutil
import threading
import time
import traceback
from pathlib import Path

from backend.adapters import (
    AdapterError,
    BiliupUploader,
    CookieUploader,
    DanmakuFactoryAdapter,
    FFmpegAdapter,
    RcloneAdapter,
    shift_ass,
)
from backend.db import repositories as repo
from emote_danmaku.progress import ProgressEvent

from .event_bus import EventBus

VIDEO_SUFFIXES = (".flv", ".mp4", ".mkv", ".ts", ".m4v", ".mov")


def check_disk_space(path: str | Path, input_bytes: int,
                     factor: float = 1.3) -> bool:
    try:
        usage = shutil.disk_usage(str(path))
    except OSError:
        return True
    return usage.free >= int(max(0, input_bytes) * factor)


def _workspace_cookie(paths: dict) -> str:
    secrets = paths.get("secrets")
    if secrets:
        for name in ("cookie.txt", "emote_cookie.txt"):
            p = Path(secrets) / name
            if p.is_file():
                try:
                    text = p.read_text(encoding="utf-8", errors="replace").strip()
                except OSError:
                    continue
                if text:
                    return text
    try:
        from emote_danmaku import http
        cookie, _src = http.resolve_cookie({})
        return cookie
    except Exception:  # noqa: BLE001
        return ""


@dataclasses.dataclass
class TaskContext:
    db: object
    paths: dict
    bus: EventBus
    adapters: dict
    task: dict
    profile: dict
    cancel_event: threading.Event
    log_cb: object
    progress_cb: object

    def log(self, message: str) -> None:
        if self.log_cb:
            self.log_cb(message)

    def progress(self, event) -> None:
        if self.progress_cb:
            self.progress_cb(event)


def default_adapters(paths: dict) -> dict:
    return {
        "ffmpeg": FFmpegAdapter(work_dir=paths.get("temp")),
        "danmaku_factory": DanmakuFactoryAdapter(work_dir=paths.get("temp")),
        "biliup": BiliupUploader(work_dir=paths.get("root")),
        "cookie": CookieUploader(work_dir=paths.get("root")),
        "rclone": RcloneAdapter(),
    }


def _session_for(ctx: TaskContext, task: dict) -> dict | None:
    sid = task.get("session_id")
    return repo.get_session(ctx.db, sid) if sid else None


def _resolve_inputs(ctx: TaskContext, task: dict) -> tuple[Path | None, Path | None]:
    payload = task.get("payload") or {}
    session = _session_for(ctx, task) or {}
    raw_files = [Path(p) for p in (session.get("raw_files") or []) if p]

    video = None
    for cand in (payload.get("video"), payload.get("video_path")):
        if cand and Path(cand).is_file():
            video = Path(cand)
            break
    if video is None:
        for p in raw_files:
            if p.suffix.lower() in VIDEO_SUFFIXES and p.is_file():
                video = p
                break

    xml = None
    for cand in (payload.get("xml"), payload.get("xml_path")):
        if cand and Path(cand).is_file():
            xml = Path(cand)
            break
    if xml is None:
        for p in raw_files:
            if p.suffix.lower() == ".xml" and p.is_file():
                xml = p
                break
    if xml is None and video is not None:
        try:
            from run_from_config import find_matching_xml
            found, _delta = find_matching_xml(video)
            if found and Path(found).is_file():
                xml = Path(found)
        except Exception:  # noqa: BLE001
            exact = video.with_suffix(".xml")
            if exact.is_file():
                xml = exact
    return video, xml


def _profile_section(profile: dict, name: str) -> dict:
    val = (profile or {}).get(name)
    return val if isinstance(val, dict) else {}


def handle_align(ctx: TaskContext, task: dict) -> dict:
    video, xml = _resolve_inputs(ctx, task)
    out_dir = Path(ctx.paths.get("outputs") or ctx.paths.get("root"))
    out_dir.mkdir(parents=True, exist_ok=True)
    if xml is None or not xml.is_file():
        raise AdapterError("input_missing", "找不到可对齐的弹幕 XML")
    aligned = xml
    if video is not None and video.is_file():
        try:
            from run_from_config import prepare_xml
            aligned = Path(prepare_xml(video, log=ctx.log))
        except Exception as exc:  # noqa: BLE001
            ctx.log(f"自动对齐失败，直接使用原 XML：{exc}")
            aligned = xml
    stem = (video or xml).stem
    target = out_dir / f"{stem}.aligned.xml"
    if Path(aligned).resolve() != target.resolve():
        shutil.copyfile(aligned, target)
    return {
        "xml": str(target),
        "source_xml": str(xml),
        "video": str(video) if video else "",
        "aligned_from": str(aligned),
    }


def handle_emote_fetch(ctx: TaskContext, task: dict) -> dict:
    _video, xml = _resolve_inputs(ctx, task)
    if xml is None or not xml.is_file():
        raise AdapterError("input_missing", "缺少弹幕 XML，无法补表情")
    from emote_danmaku.emote_resolver import EmoteResolver
    from emote_danmaku.library import EmoteLibrary

    lib = EmoteLibrary(ctx.paths["emotes"])
    emote_cfg = dict(_profile_section(ctx.profile, "emote"))
    session = _session_for(ctx, task) or {}
    emote_cfg.update({
        "room_id": session.get("room_id"),
        "library": str(ctx.paths["emotes"]),
        "bem_proxy": emote_cfg.get("bem_proxy") or "",
    })
    cookie = _workspace_cookie(ctx.paths)
    resolver = EmoteResolver.from_config(lib, emote_cfg, log=ctx.log)
    if cookie:
        resolver.cookie = cookie
    report = resolver.resolve_xml(xml)
    return report.to_dict()


def handle_make_ass(ctx: TaskContext, task: dict) -> dict:
    video, xml = _resolve_inputs(ctx, task)
    if xml is None or not xml.is_file():
        raise AdapterError("input_missing", "缺少弹幕 XML，无法生成 ASS")
    from emote_danmaku.ass import (RenderOptions, TextMetrics, read_ass,
                                   transform, write_ass)
    from emote_danmaku.library import EmoteLibrary

    out_dir = Path(ctx.paths.get("outputs") or ctx.paths.get("root"))
    out_dir.mkdir(parents=True, exist_ok=True)
    danmaku_cfg = _profile_section(ctx.profile, "danmaku")
    emote_cfg = _profile_section(ctx.profile, "emote")
    resolution = danmaku_cfg.get("resolution", [1920, 1080])
    if isinstance(resolution, (list, tuple)) and len(resolution) == 2:
        resolution = f"{int(resolution[0])}x{int(resolution[1])}"
    elif str(resolution).lower() in ("", "auto"):
        resolution = "1920x1080"
        ff = ctx.adapters.get("ffmpeg")
        if video is not None and ff is not None:
            try:
                info = ff.probe(video)
                if info.get("width") and info.get("height"):
                    resolution = f"{info['width']}x{info['height']}"
            except Exception as exc:  # noqa: BLE001
                ctx.log(f"读取视频分辨率失败，使用 1920x1080：{exc}")

    stem = (video or xml).stem
    plain = out_dir / f"{stem}.danmaku.ass"
    emote_ass = out_dir / f"{stem}.emote.ass"
    df = ctx.adapters["danmaku_factory"]
    df_cfg = dict(danmaku_cfg)
    df_cfg.setdefault("negativeTime", emote_cfg.get("negativeTime", "skip"))
    df.convert(xml, plain, config=df_cfg, resolution=str(resolution),
               progress_cb=ctx.progress_cb, log_cb=ctx.log_cb,
               cancel_event=ctx.cancel_event)
    if not plain.is_file():
        raise AdapterError("ass_missing", "DanmakuFactory 未生成 ASS")

    lib = EmoteLibrary(ctx.paths["emotes"])
    doc = read_ass(plain)
    opts = RenderOptions(
        height_ratio=float(emote_cfg.get("emote_scale", 1.3)),
        side_bearing=float(emote_cfg.get("emote_gap_tweak", 0.0)),
        max_colors=int(emote_cfg.get("max_colors", 10)),
        tolerance=float(emote_cfg.get("tolerance", 0.5)),
        unknown=str(emote_cfg.get("unknown_emote", "text")),
    )
    doc, stats = transform(doc, lib, TextMetrics(), opts)
    write_ass(doc, emote_ass)
    return {
        "plain_ass": str(plain),
        "emote_ass": str(emote_ass),
        "xml": str(xml),
        "video": str(video) if video else "",
        "resolution": str(resolution),
        "emotes": stats.emotes,
        "missing": stats.missing,
        "errors": stats.errors,
    }


def handle_burn(ctx: TaskContext, task: dict) -> dict:
    payload = task.get("payload") or {}
    video, _xml = _resolve_inputs(ctx, task)
    if payload.get("video") and Path(payload["video"]).is_file():
        video = Path(payload["video"])
    emote_ass = payload.get("emote_ass")
    if not emote_ass or not Path(emote_ass).is_file():
        raise AdapterError("input_missing", "缺少已注入表情的 ASS，无法压制")
    if video is None or not video.is_file():
        raise AdapterError("input_missing", "缺少源视频，无法压制")
    emote_ass = Path(emote_ass)

    out_dir = Path(ctx.paths.get("outputs") or ctx.paths.get("root"))
    out_dir.mkdir(parents=True, exist_ok=True)
    input_bytes = video.stat().st_size
    if not check_disk_space(out_dir, input_bytes):
        raise AdapterError(
            "disk_low",
            f"磁盘剩余空间不足（需要约 {input_bytes * 1.3 / 1048576:.0f} MB 余量）",
            retryable=True)

    encode_cfg = _profile_section(ctx.profile, "encode")
    split_cfg = _profile_section(ctx.profile, "split")
    emote_cfg = _profile_section(ctx.profile, "emote")
    suffix = str(encode_cfg.get("output_suffix") or "_带表情")
    out = out_dir / f"{video.stem}{suffix}.mp4"
    ff = ctx.adapters["ffmpeg"]

    segments: list[tuple[float, float]] = []
    if split_cfg.get("enabled"):
        total = 0.0
        try:
            probe = ff.probe(video)
            total = float(probe.get("duration") or 0)
        except Exception as exc:  # noqa: BLE001
            ctx.log(f"读取视频时长失败，按不切分处理：{exc}")
        seg_len = float(split_cfg.get("duration") or 0)
        mode = str(split_cfg.get("mode") or "duration").lower()
        if mode == "size" and total > 0 and not seg_len:
            seg_len = 1800.0
        if total > 0 and seg_len > 0 and total > seg_len:
            start = 0.0
            while start < total - 1e-3:
                length = min(seg_len, total - start)
                segments.append((start, length))
                start += length

    outputs: list[str] = []
    if segments:
        width = max(2, len(str(len(segments) * 3)))
        for idx, (start, length) in enumerate(segments, 1):
            part = out_dir / f"{video.stem}{suffix}_part{idx:0{width}d}.mp4"
            if start > 0:
                sub_ass = shift_ass(
                    emote_ass, start,
                    out_dir / f"{emote_ass.stem}_part{idx:0{width}d}.ass",
                    negative_mode=str(emote_cfg.get("negativeTime", "skip")))
            else:
                sub_ass = emote_ass
            ff.encode(video, sub_ass, part, config=encode_cfg,
                      start=start, length=length,
                      progress_cb=ctx.progress_cb, log_cb=ctx.log_cb,
                      cancel_event=ctx.cancel_event, stage="burn")
            outputs.append(str(part))
    else:
        ff.encode(video, emote_ass, out, config=encode_cfg,
                  progress_cb=ctx.progress_cb, log_cb=ctx.log_cb,
                  cancel_event=ctx.cancel_event, stage="burn")
        outputs.append(str(out))
    return {
        "outputs": outputs,
        "segments": [{"start": s, "length": ln} for s, ln in segments],
        "emote_ass": str(emote_ass),
        "video": str(video),
    }


def handle_split(ctx: TaskContext, task: dict) -> dict:
    payload = task.get("payload") or {}
    outputs = list(payload.get("outputs") or [])
    if outputs:
        return {"outputs": outputs, "parts": len(outputs)}
    return {"skipped": True, "reason": "没有可切分的输出"}


def handle_upload(ctx: TaskContext, task: dict) -> dict:
    payload = task.get("payload") or {}
    existing_bv = task.get("external_id") or payload.get("bvid")
    if existing_bv:
        return {"skipped": True, "reason": "already_uploaded",
                "bvid": existing_bv, "external_id": existing_bv}
    if task.get("session_id"):
        for other in repo.list_tasks(ctx.db, session_id=task["session_id"],
                                     step="upload", status="SUCCEEDED"):
            if other["id"] != task["id"] and other.get("external_id"):
                return {"skipped": True, "reason": "already_uploaded",
                        "bvid": other["external_id"],
                        "external_id": other["external_id"]}

    upload_cfg = dict(_profile_section(ctx.profile, "upload"))
    dry_run = bool(upload_cfg.get("dryRun", True))
    method = str(upload_cfg.get("method") or "cookie").lower()
    adapter = ctx.adapters.get("cookie" if method == "cookie" else "biliup")
    if adapter is None:
        raise AdapterError("adapter_missing", f"缺少上传适配器：{method}")
    out_dir = Path(ctx.paths.get("outputs") or ctx.paths.get("root"))
    outputs = [Path(p) for p in (payload.get("outputs") or [])
               if Path(p).is_file()]
    hint = outputs[0] if outputs else None
    cfg = {"upload": upload_cfg, "workspaceDir": str(ctx.paths.get("root", ""))}
    result = adapter.upload(
        out_dir, cfg, dry_run=dry_run, hint=hint,
        progress_cb=ctx.progress_cb, log_cb=ctx.log_cb,
        cancel_event=ctx.cancel_event)
    bvid = result.get("bvid") or ""
    out = dict(result)
    out["external_id"] = bvid
    return out


def handle_backup(ctx: TaskContext, task: dict) -> dict:
    post = _profile_section(ctx.profile, "post")
    backup = post.get("backup") or {}
    if not backup.get("enabled"):
        return {"skipped": True, "reason": "backup disabled"}
    target = str(backup.get("target") or "").strip()
    if not target:
        raise AdapterError("config_invalid", "backup.target 未配置")
    adapter = ctx.adapters.get("rclone")
    if adapter is None:
        raise AdapterError("adapter_missing", "缺少 rclone 适配器")
    out_dir = Path(ctx.paths.get("outputs") or ctx.paths.get("root"))
    return adapter.sync(out_dir, target,
                        dry_run=bool(backup.get("dryRun", False)),
                        log_cb=ctx.log_cb, progress_cb=ctx.progress_cb,
                        cancel_event=ctx.cancel_event)


def handle_cleanup(ctx: TaskContext, task: dict) -> dict:
    payload = task.get("payload") or {}
    post = _profile_section(ctx.profile, "post")
    cleanup = post.get("cleanup") or {}
    mode = str(cleanup.get("mode") or "keep").lower()
    if mode not in ("move_done", "delete"):
        return {"skipped": True, "reason": f"cleanup mode={mode}"}
    outputs = [Path(p) for p in (payload.get("outputs") or [])]
    if not outputs:
        out_dir = Path(ctx.paths.get("outputs") or ctx.paths.get("root"))
        outputs = [p for p in out_dir.glob("*") if p.suffix.lower() in VIDEO_SUFFIXES]
    done_dir = Path(ctx.paths.get("outputs") or ctx.paths.get("root")) / "done"
    changed: list[str] = []
    for p in outputs:
        if not p.is_file():
            continue
        if mode == "move_done":
            done_dir.mkdir(parents=True, exist_ok=True)
            dest = done_dir / p.name
            if dest.exists():
                dest.unlink()
            shutil.move(str(p), str(dest))
            changed.append(str(dest))
        else:
            p.unlink(missing_ok=True)
            changed.append(str(p))
    return {"mode": mode, "changed": changed}


HANDLERS = {
    "align": handle_align,
    "emote_fetch": handle_emote_fetch,
    "make_ass": handle_make_ass,
    "burn": handle_burn,
    "split": handle_split,
    "upload": handle_upload,
    "backup": handle_backup,
    "cleanup": handle_cleanup,
}


class TaskRunner:
    def __init__(self, db, paths: dict, bus: EventBus | None = None,
                 adapters: dict | None = None,
                 handlers: dict | None = None,
                 auto_retry: bool = True):
        self.db = db
        self.paths = paths
        self.bus = bus or EventBus()
        self.adapters = adapters if adapters is not None else default_adapters(paths)
        self.handlers = dict(HANDLERS)
        if handlers:
            self.handlers.update(handlers)
        self.auto_retry = bool(auto_retry)
        self._cancel_events: dict[int, threading.Event] = {}
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def recover(self) -> int:
        count = repo.reset_running_tasks(self.db)
        if count:
            self.bus.publish("system.stats", {
                "recovered_tasks": count, "message": "服务重启，已恢复未完成任务"})
        return count

    def _publish_task(self, task: dict) -> None:
        if task:
            self.bus.publish("task.updated", task)

    def _merge_later_payloads(self, session_id, after_id: int,
                              updates: dict) -> None:
        if not session_id or not updates:
            return
        clean = {k: v for k, v in updates.items()
                 if k in ("xml", "video", "plain_ass", "emote_ass",
                          "outputs", "bvid", "external_id")}
        if not clean:
            return
        for other in repo.list_tasks(self.db, session_id=session_id, limit=1000):
            if other["id"] <= after_id:
                continue
            if other["status"] not in ("PENDING", "RETRY_WAIT", "FAILED",
                                       "CANCELLED"):
                continue
            payload = dict(other.get("payload") or {})
            payload.update(clean)
            repo.update_task(self.db, other["id"], payload=payload)

    def run_task_now(self, task_id: int) -> dict | None:
        task = repo.get_task(self.db, task_id)
        if not task:
            return None
        if task["status"] in ("SUCCEEDED", "SKIPPED", "CANCELLED"):
            return task
        cancel = threading.Event()
        with self._lock:
            self._cancel_events[int(task_id)] = cancel

        log_path = Path(self.paths.get("logs") or self.paths["root"]) / f"task_{task_id}.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_fh = log_path.open("a", encoding="utf-8", errors="replace")
        log_lock = threading.Lock()

        def log_cb(entry):
            if isinstance(entry, dict):
                line = str(entry.get("line") or entry.get("message") or "")
            else:
                line = str(entry)
            with log_lock:
                log_fh.write(f"[{time.strftime('%H:%M:%S')}] {line}\n")
                log_fh.flush()
            self.bus.publish("task.log", {
                "task_id": int(task_id), "step": task["step"], "line": line})

        def progress_cb(event):
            if isinstance(event, ProgressEvent):
                current, total = event.current, event.total
                speed, eta = event.speed, event.eta
                message = event.message
            elif isinstance(event, dict):
                current = float(event.get("current") or 0)
                total = float(event.get("total") or 0)
                speed = float(event.get("speed") or 0)
                eta = float(event.get("eta") or 0)
                message = str(event.get("message") or "")
            else:
                return
            pct = (current / total) if total and total > 0 else 0.0
            pct = max(0.0, min(1.0, pct))
            repo.update_task(
                self.db, task_id, progress_float=pct,
                speed_text=(f"{speed:.2f}x" if speed else ""),
                eta_sec=(eta if eta else None))
            self.bus.publish("task.progress", {
                "task_id": int(task_id), "step": task["step"],
                "progress": pct, "current": current, "total": total,
                "speed": speed, "eta": eta, "message": message})

        attempt = int(task.get("attempt") or 0) + 1
        task = repo.update_task(
            self.db, task_id, status="RUNNING", attempt=attempt,
            started_at=repo.now_iso(), finished_at=None,
            error_code=None, error_msg=None, log_path=str(log_path)) or task
        self._publish_task(task)
        log_cb(f"开始执行步骤 {task['step']}（第 {attempt} 次尝试）")

        try:
            payload = task.get("payload") or {}
            profile = (repo.get_profile(self.db, payload["profile_id"])
                       if payload.get("profile_id") else None)
            if not profile:
                profile = repo.ensure_default_profile(self.db)
            handler = self.handlers.get(task["step"])
            if handler is None:
                raise AdapterError("unknown_step", f"未知步骤：{task['step']}")
            ctx = TaskContext(
                db=self.db, paths=self.paths, bus=self.bus,
                adapters=self.adapters, task=task, profile=profile,
                cancel_event=cancel, log_cb=log_cb, progress_cb=progress_cb)
            result = handler(ctx, task) or {}
            if cancel.is_set():
                raise AdapterError("cancelled", "任务已取消")
            if result.get("skipped"):
                status = "SKIPPED"
            else:
                status = "SUCCEEDED"
            updates = {
                "status": status, "output": result,
                "finished_at": repo.now_iso(),
            }
            if status == "SUCCEEDED":
                updates["progress_float"] = 1.0
            ext = result.get("external_id") or result.get("bvid")
            if ext:
                updates["external_id"] = ext
            updated = repo.update_task(self.db, task_id, **updates) or task
            self._merge_later_payloads(task.get("session_id"), task_id, result)
            log_cb(f"步骤 {task['step']} 完成：{status}")
            self._publish_task(updated)
            return updated
        except AdapterError as exc:
            if exc.code == "cancelled" or cancel.is_set():
                status = "CANCELLED"
                error_code = "cancelled"
            elif exc.code == "disk_low":
                status = "RETRY_WAIT"
                error_code = "disk_low"
            else:
                max_attempts = int(task.get("max_attempts") or 3)
                if self.auto_retry and exc.retryable and attempt < max_attempts:
                    status = "RETRY_WAIT"
                else:
                    status = "FAILED"
                error_code = exc.code
            log_cb(f"步骤 {task['step']} 失败：{exc.code} {exc.message}")
            updated = repo.update_task(
                self.db, task_id, status=status, error_code=error_code,
                error_msg=exc.message,
                finished_at=(repo.now_iso()
                             if status in ("FAILED", "CANCELLED") else None)
            ) or task
            if error_code == "disk_low":
                self.bus.publish("room.alert", {
                    "type": "disk_low", "task_id": int(task_id),
                    "message": exc.message})
            self._publish_task(updated)
            return updated
        except Exception as exc:  # noqa: BLE001
            log_cb(f"步骤 {task['step']} 内部错误：{exc}")
            log_cb(traceback.format_exc())
            updated = repo.update_task(
                self.db, task_id, status="FAILED", error_code="internal_error",
                error_msg=str(exc), finished_at=repo.now_iso()) or task
            self._publish_task(updated)
            return updated
        finally:
            with self._lock:
                self._cancel_events.pop(int(task_id), None)
            try:
                log_fh.close()
            except Exception:  # noqa: BLE001
                pass

    def cancel_task(self, task_id: int) -> dict | None:
        task = repo.get_task(self.db, task_id)
        if not task:
            return None
        with self._lock:
            ev = self._cancel_events.get(int(task_id))
            if ev is not None:
                ev.set()
        if task["status"] in ("PENDING", "RETRY_WAIT"):
            task = repo.update_task(
                self.db, task_id, status="CANCELLED",
                error_code="cancelled", error_msg="用户取消",
                finished_at=repo.now_iso()) or task
            self._publish_task(task)
        return task

    def retry_task(self, task_id: int) -> dict | None:
        task = repo.get_task(self.db, task_id)
        if not task:
            return None
        if task["status"] in ("FAILED", "CANCELLED", "RETRY_WAIT"):
            task = repo.update_task(
                self.db, task_id, status="PENDING", error_code=None,
                error_msg=None, finished_at=None) or task
            self._publish_task(task)
        return task

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._worker_loop,
                                        name="task-runner", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            for ev in self._cancel_events.values():
                ev.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            try:
                task = repo.next_pending_task(self.db)
            except Exception:  # noqa: BLE001
                time.sleep(0.5)
                continue
            if not task:
                self._stop.wait(0.2)
                continue
            try:
                updated = self.run_task_now(task["id"])
            except Exception:  # noqa: BLE001
                time.sleep(0.2)
                continue
            if updated and updated.get("status") == "RETRY_WAIT":
                self._stop.wait(0.5)

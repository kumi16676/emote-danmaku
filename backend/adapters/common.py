"""Shared process helpers and structured adapter errors."""

from __future__ import annotations

import dataclasses
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from emote_danmaku.progress import ProgressEvent, parse_duration, parse_time


@dataclasses.dataclass
class ProcessResult:
    returncode: int
    output: str
    cancelled: bool = False
    tail: list[str] = dataclasses.field(default_factory=list)


class AdapterError(RuntimeError):
    """External tool/API failure with a structured payload."""

    def __init__(self, code: str, message: str, *, retryable: bool = False,
                 raw: str = ""):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = bool(retryable)
        self.raw = raw

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
            "raw": self.raw,
        }


def emit_log(log_cb, stage: str, line: str) -> None:
    if log_cb is None:
        return
    try:
        log_cb({"stage": stage, "line": line})
    except TypeError:
        log_cb(line)


def emit_progress(progress_cb, event: ProgressEvent) -> None:
    if progress_cb is None:
        return
    try:
        progress_cb(event)
    except TypeError:
        progress_cb(dataclasses.asdict(event))


def kill_process_tree(proc: subprocess.Popen) -> None:
    """Terminate a child process and its descendants."""
    if proc.poll() is not None:
        return
    if sys.platform.startswith("win"):
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True, timeout=10)
            return
        except Exception:  # noqa: BLE001
            pass
    else:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            time.sleep(0.2)
            if proc.poll() is None:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            return
        except Exception:  # noqa: BLE001
            pass
    try:
        proc.kill()
    except Exception:  # noqa: BLE001
        pass


def run_process(cmd: list[str], *, stage: str = "", log_cb=None,
                progress_cb=None, cancel_event: threading.Event | None = None,
                cwd: str | Path | None = None,
                env: dict | None = None,
                timeout: float | None = None,
                parse_ffmpeg: bool = False) -> ProcessResult:
    """Run a command, streaming raw log lines and structured progress."""
    run_env = dict(os.environ) if env is None else dict(env)
    run_env.setdefault("PYTHONIOENCODING", "utf-8")
    kwargs: dict = {}
    if sys.platform.startswith("win"):
        kwargs["creationflags"] = getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(
        [str(c) for c in cmd],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
        cwd=str(cwd) if cwd else None, env=run_env, **kwargs)

    import queue as _queue

    started = time.time()
    duration: float | None = None
    tail: list[str] = []
    chunks: list[str] = []
    cancelled = False
    deadline = (time.time() + timeout) if timeout else None
    lines: _queue.Queue = _queue.Queue()

    def _reader() -> None:
        try:
            for raw in proc.stdout:  # type: ignore[union-attr]
                lines.put(raw)
        finally:
            lines.put(None)

    reader = threading.Thread(target=_reader, daemon=True)
    reader.start()

    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                kill_process_tree(proc)
                break
            if deadline is not None and time.time() > deadline:
                cancelled = True
                kill_process_tree(proc)
                break
            try:
                raw = lines.get(timeout=0.2)
            except _queue.Empty:
                continue
            if raw is None:
                break
            chunks.append(raw)
            line = raw.rstrip("\r\n")
            if line.strip():
                tail.append(line)
                if len(tail) > 80:
                    tail.pop(0)
                emit_log(log_cb, stage, line)
            if parse_ffmpeg:
                if duration is None:
                    d = parse_duration(line)
                    if d:
                        duration = d
                        emit_progress(progress_cb, ProgressEvent(
                            stage=stage, current=0.0, total=d,
                            speed=0.0, eta=d, message="duration"))
                t = parse_time(line)
                if t is not None:
                    elapsed = max(time.time() - started, 1e-6)
                    speed = t / elapsed if elapsed > 0.5 else 0.0
                    if duration and duration > 0:
                        remain = ((duration - t) / speed
                                  if speed > 0.05 else 0.0)
                        emit_progress(progress_cb, ProgressEvent(
                            stage=stage, current=t, total=duration,
                            speed=speed, eta=max(0.0, remain)))
                    else:
                        emit_progress(progress_cb, ProgressEvent(
                            stage=stage, current=t, total=0.0,
                            speed=speed, eta=0.0))
        if cancelled:
            try:
                proc.wait(timeout=5)
            except Exception:  # noqa: BLE001
                pass
        else:
            proc.wait()
    finally:
        if cancel_event is not None and cancel_event.is_set() and not cancelled:
            cancelled = True
            kill_process_tree(proc)
            try:
                proc.wait(timeout=5)
            except Exception:  # noqa: BLE001
                pass
        if proc.stdout is not None:
            try:
                proc.stdout.close()
            except Exception:  # noqa: BLE001
                pass

    return ProcessResult(
        returncode=proc.returncode if proc.returncode is not None else -1,
        output="".join(chunks), cancelled=cancelled, tail=tail)

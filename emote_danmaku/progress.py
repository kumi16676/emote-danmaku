"""Progress events and CLI wrappers.

The core runner (:func:`run_ffmpeg_progress`) only parses ffmpeg output and
emits structured :class:`ProgressEvent` objects through a callback.  It never
writes to stdout/stderr or calls ``input()``.  The console-facing helpers
(``ask_yes_no`` / ``pause`` / ``run_with_progress``) live here as the CLI shell.
"""
from __future__ import annotations

import dataclasses
import re
import subprocess
import sys
import time


# --------------------------------------------------------------------------
# structured progress protocol
# --------------------------------------------------------------------------

@dataclasses.dataclass
class ProgressEvent:
    """One progress update emitted by long-running tasks."""
    stage: str = ""
    current: float = 0.0
    total: float = 0.0
    speed: float = 0.0
    eta: float = 0.0
    message: str = ""

    @property
    def percent(self) -> float:
        if self.total and self.total > 0:
            return max(0.0, min(100.0, self.current / self.total * 100.0))
        return 0.0


# --------------------------------------------------------------------------
# prompting (CLI shell)
# --------------------------------------------------------------------------

def ask_yes_no(question: str, default: bool = True) -> bool:
    """Ask a yes/no question on the console; safe when stdin is not a TTY."""
    hint = "Y/n" if default else "y/N"
    try:
        answer = input(f"{question} [{hint}]: ").strip().lower()
    except EOFError:
        return default
    if not answer:
        return default
    return answer in ("y", "yes", "是", "1")


def pause(message: str = "按回车继续...") -> None:
    try:
        input(message)
    except EOFError:
        pass


# --------------------------------------------------------------------------
# ffmpeg progress parsing (pure callback protocol)
# --------------------------------------------------------------------------

_TIME_RE = re.compile(r"time=(\d+):(\d+):(\d+\.?\d*)")
_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+\.?\d*)")


def parse_time(text: str) -> float | None:
    m = _TIME_RE.search(text)
    if not m:
        return None
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))


def parse_duration(text: str) -> float | None:
    m = _DURATION_RE.search(text)
    if not m:
        return None
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))


def _fmt(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


def format_progress(event: ProgressEvent, label: str = "") -> str:
    """Render a progress event as a single console line (no carriage return)."""
    prefix = label or event.stage
    if event.total and event.total > 0:
        return (f"  {prefix} {event.percent:5.1f}%  "
                f"{_fmt(event.current)}/{_fmt(event.total)}  "
                f"速度 {event.speed:4.2f}x  剩余 {_fmt(event.eta)}")
    return f"  {prefix} {_fmt(event.current)}  速度 {event.speed:4.2f}x"


def run_ffmpeg_progress(cmd: list[str], *, stage: str = "压制",
                        on_progress=None, cancel_event=None,
                        min_interval: float = 0.0) -> tuple[int, list[str]]:
    """Run ffmpeg and emit :class:`ProgressEvent` objects via ``on_progress``.

    Returns ``(exit_code, tail_lines)``.  This is the pure callback core: it
    never writes to stdout/stderr and never prompts for input.
    """
    started = time.time()
    proc = subprocess.Popen(
        cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        text=True, errors="replace", bufsize=1)

    duration: float | None = None
    last_emit = 0.0
    last_time = 0.0
    tail: list[str] = []

    def emit(event: ProgressEvent) -> None:
        if on_progress is not None:
            on_progress(event)

    try:
        for raw in proc.stderr:  # type: ignore[union-attr]
            if cancel_event is not None and cancel_event.is_set():
                proc.terminate()
                break
            line = raw.rstrip("\n")
            if duration is None:
                d = parse_duration(line)
                if d:
                    duration = d
                    emit(ProgressEvent(stage=stage, current=0.0, total=d,
                                       speed=0.0, eta=d, message="duration"))
            t = parse_time(line)
            if t is None:
                if line.strip() and not line.startswith(("frame=", "size=")):
                    tail.append(line)
                    if len(tail) > 40:
                        tail.pop(0)
                continue
            now = time.time()
            if min_interval > 0 and now - last_emit < min_interval:
                continue
            last_emit = now
            last_time = t
            elapsed = now - started
            speed = (t / elapsed) if elapsed > 0.5 else 0.0
            if duration and duration > 0:
                remain = (duration - t) / speed if speed > 0.05 else 0.0
                emit(ProgressEvent(stage=stage, current=t, total=duration,
                                   speed=speed, eta=max(0.0, remain)))
            else:
                emit(ProgressEvent(stage=stage, current=t, total=0.0,
                                   speed=speed, eta=0.0))
    finally:
        if cancel_event is not None and cancel_event.is_set():
            try:
                proc.terminate()
            except OSError:
                pass
        code = proc.wait()
        if proc.stderr is not None:
            proc.stderr.close()

    final_current = duration if (duration and last_time >= duration) else last_time
    emit(ProgressEvent(stage=stage, current=final_current,
                       total=duration or 0.0,
                       speed=0.0, eta=0.0,
                       message="cancelled" if (cancel_event is not None
                                               and cancel_event.is_set())
                       else ("done" if code == 0 else "error")))
    return code, tail


# --------------------------------------------------------------------------
# CLI wrapper
# --------------------------------------------------------------------------

def run_with_progress(cmd: list[str], label: str = "压制",
                      log=None, *, on_progress=None,
                      cancel_event=None) -> int:
    """CLI wrapper around :func:`run_ffmpeg_progress`.

    When ``on_progress`` is given, events are forwarded and no console line is
    drawn.  Otherwise a live line is redrawn on stdout (CLI shell behaviour).
    """
    draw_cli = on_progress is None
    last_emit = [0.0]

    def emit(event: ProgressEvent) -> None:
        if on_progress is not None:
            on_progress(event)
            return
        if event.message in ("duration",):
            return
        now = time.time()
        if event.message not in ("done", "error", "cancelled") \
                and now - last_emit[0] < 0.25:
            return
        last_emit[0] = now
        sys.stdout.write("\r" + format_progress(event, label).ljust(78))
        sys.stdout.flush()

    code, tail = run_ffmpeg_progress(
        cmd, stage=label, on_progress=emit, cancel_event=cancel_event,
        min_interval=0.0 if on_progress is not None else 0.25)

    if draw_cli:
        sys.stdout.write("\n")
        sys.stdout.flush()

    if code != 0:
        if log:
            log("ffmpeg 失败，末尾输出：")
            for line in tail[-15:]:
                log("  " + line)
        else:
            for line in tail[-15:]:
                print("  " + line)
    return code

"""Debounced timer used by the BililiveRecorder webhook pipeline."""

from __future__ import annotations

import threading
import time


class WebhookDebouncer:
    """Schedule a callback after a quiet period; rescheduling resets it."""

    def __init__(self, delay: float = 60.0, callback=None):
        self.delay = max(0.0, float(delay))
        self.callback = callback
        self._lock = threading.RLock()
        self._timers: dict[str, threading.Timer] = {}
        self._scheduled_at: dict[str, float] = {}
        self.last_error = ""

    def schedule(self, key, callback=None) -> None:
        cb = callback or self.callback
        with self._lock:
            self.cancel(key)
            timer = threading.Timer(self.delay, self._fire, args=(key, cb))
            timer.daemon = True
            self._timers[key] = timer
            self._scheduled_at[key] = time.time()
            timer.start()

    def _fire(self, key, cb) -> None:
        with self._lock:
            self._timers.pop(key, None)
            self._scheduled_at.pop(key, None)
        if cb is not None:
            try:
                cb(key)
            except Exception as exc:  # noqa: BLE001 callback errors are isolated
                self.last_error = str(exc)

    def cancel(self, key) -> None:
        with self._lock:
            timer = self._timers.pop(key, None)
            self._scheduled_at.pop(key, None)
        if timer is not None:
            timer.cancel()

    def cancel_all(self) -> None:
        with self._lock:
            timers = list(self._timers.values())
            self._timers.clear()
            self._scheduled_at.clear()
        for timer in timers:
            timer.cancel()

    def pending(self, key) -> bool:
        with self._lock:
            timer = self._timers.get(key)
            return timer is not None and timer.is_alive()

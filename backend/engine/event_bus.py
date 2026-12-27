"""Thread-safe in-process event bus for WebSocket/UI updates."""

from __future__ import annotations

import threading
import time
from collections import deque


class EventBus:
    def __init__(self, history_size: int = 300):
        self._subscribers: set = set()
        self._lock = threading.RLock()
        self._history: deque[dict] = deque(maxlen=history_size)

    def subscribe(self, callback):
        with self._lock:
            self._subscribers.add(callback)

        def unsubscribe():
            with self._lock:
                self._subscribers.discard(callback)

        return unsubscribe

    def publish(self, event_type: str, data: dict | None = None) -> dict:
        event = {
            "type": event_type,
            "data": data or {},
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        with self._lock:
            self._history.append(event)
            subs = list(self._subscribers)
        for callback in subs:
            try:
                callback(event)
            except Exception:  # noqa: BLE001 one bad subscriber must not break others
                continue
        return event

    def history(self, limit: int = 100) -> list[dict]:
        with self._lock:
            return list(self._history)[-int(limit):]

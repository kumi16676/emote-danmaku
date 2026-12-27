"""BililiveRecorder HTTP + Webhook adapter."""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .common import AdapterError


class BililiveRecorderAdapter:
    """Talk to an external BililiveRecorder instance; never bundles it."""

    def __init__(self, base_url: str = "http://127.0.0.1:2356",
                 token: str = "", timeout: float = 10.0):
        self.base_url = (base_url or "").rstrip("/")
        self.token = token or ""
        self.timeout = float(timeout)

    def _headers(self) -> dict:
        headers = {"Accept": "application/json",
                   "User-Agent": "emote-danmaku-backend/0.1"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _get_json(self, path: str) -> dict | list:
        url = f"{self.base_url}{path}"
        req = urllib.request.Request(url, headers=self._headers())
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            raise AdapterError(
                "recorder_http_error",
                f"录播姬接口返回 HTTP {exc.code}：{url}",
                retryable=exc.code >= 500, raw=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            raise AdapterError(
                "recorder_unreachable",
                f"无法连接录播姬：{url}（{exc}）",
                retryable=True, raw=str(exc)) from exc
        try:
            return json.loads(raw)
        except ValueError as exc:
            raise AdapterError(
                "recorder_bad_json", f"录播姬返回非 JSON：{raw[:200]}",
                retryable=False, raw=raw[:500]) from exc

    def health(self) -> dict:
        try:
            data = self._get_json("/api/v1/rooms")
            return {"ok": True, "base_url": self.base_url,
                    "rooms": len(self._normalize_rooms(data))}
        except AdapterError as exc:
            return {"ok": False, "base_url": self.base_url,
                    "error": exc.to_dict()}

    @staticmethod
    def _normalize_rooms(data) -> list[dict]:
        items = data
        if isinstance(data, dict):
            for key in ("rooms", "data", "items", "list"):
                if isinstance(data.get(key), list):
                    items = data[key]
                    break
            else:
                items = []
        if not isinstance(items, list):
            return []
        out: list[dict] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            rid = (item.get("room_id") or item.get("roomId")
                   or item.get("roomid") or item.get("id"))
            try:
                rid = int(rid)
            except (TypeError, ValueError):
                continue
            out.append({
                "room_id": rid,
                "name": str(item.get("name") or item.get("uname")
                            or item.get("title") or ""),
                "recording": bool(item.get("recording")
                                  or item.get("isRecording")
                                  or item.get("streaming")),
                "status": str(item.get("status") or ""),
                "raw": item,
            })
        return out

    def list_rooms(self) -> list[dict]:
        return self._normalize_rooms(self._get_json("/api/v1/rooms"))

    def get_room(self, room_id: int) -> dict | None:
        for room in self.list_rooms():
            if room["room_id"] == int(room_id):
                return room
        return None

    @staticmethod
    def session_key(room_id: int, date_text: str | None = None) -> str:
        if date_text:
            digits = re.sub(r"[^0-9]", "", str(date_text))[:8]
            if len(digits) == 8:
                return f"{int(room_id)}_{digits}"
        return f"{int(room_id)}_{time.strftime('%Y%m%d')}"

    @staticmethod
    def normalize_webhook(payload: dict) -> dict:
        """Normalize BililiveRecorder webhook JSON into a stable dict."""
        if not isinstance(payload, dict):
            raise AdapterError("webhook_invalid", "Webhook 负载不是对象")
        data = (payload.get("EventData") or payload.get("eventData")
                or payload.get("data") or payload)
        if not isinstance(data, dict):
            data = {}
        raw_event = (payload.get("EventType") or payload.get("eventType")
                     or payload.get("event") or payload.get("type") or "")
        key = re.sub(r"[^a-z]", "", str(raw_event).lower())
        mapping = {
            "sessionstarted": "SessionStarted",
            "sessionended": "SessionEnded",
            "fileclosed": "FileClosed",
            "fileopening": "FileOpening",
            "fileopened": "FileOpened",
            "filecreated": "FileCreated",
        }
        event = mapping.get(key, str(raw_event))
        rid_raw = (data.get("RoomId") or data.get("roomId")
                   or data.get("room_id") or data.get("roomid"))
        try:
            room_id = int(rid_raw)
        except (TypeError, ValueError):
            room_id = None
        file_path = str(data.get("File") or data.get("file")
                        or data.get("FilePath") or data.get("path") or "")
        session_id = str(data.get("SessionId") or data.get("sessionId")
                         or data.get("session_id") or "")
        name = str(data.get("RoomName") or data.get("roomName")
                   or data.get("name") or "")
        suffix = Path(file_path).suffix.lower() if file_path else ""
        return {
            "event": event,
            "room_id": room_id,
            "room_name": name,
            "session_id": session_id,
            "file": file_path,
            "file_type": suffix,
            "raw": payload,
        }

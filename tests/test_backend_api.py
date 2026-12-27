"""TASK-C4: FastAPI REST + WebSocket integration tests (offline)."""
import base64
import io
import json
import shutil
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.app import create_app  # noqa: E402
from backend.db import repositories as repo  # noqa: E402


class TempDir(unittest.TestCase):
    def setUp(self):
        self.tmp = ROOT / ".test-tmp" / f"c4_{self.__class__.__name__}_{id(self)}"
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.tmp.mkdir(parents=True, exist_ok=True)
        self.ws_dir = self.tmp / "ws"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestWorkspaceAndCrud(TempDir):
    def test_workspace_init_and_switch(self):
        app = create_app(start_worker=False)
        with TestClient(app) as client:
            r = client.get("/api/workspace")
            self.assertEqual(r.status_code, 200)
            self.assertFalse(r.json()["initialized"])
            r = client.post("/api/workspace", json={"path": str(self.ws_dir)})
            self.assertEqual(r.status_code, 200)
            data = r.json()
            self.assertTrue(data["initialized"])
            self.assertEqual(Path(data["path"]), self.ws_dir.resolve())
            self.assertTrue((self.ws_dir / ".emote-app" / "app.db").is_file())
            self.assertTrue((self.ws_dir / ".emote-app" / "temp" / "biliup").is_dir())

    def test_rooms_profiles_sessions_tasks(self):
        app = create_app(workspace=self.ws_dir, start_worker=False)
        with TestClient(app) as client:
            # rooms CRUD
            r = client.post("/api/rooms", json={
                "room_id": 12345, "name": "示例主播",
                "auto_record": True, "auto_pipeline": True})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["name"], "示例主播")
            r = client.put("/api/rooms/12345", json={"name": "改名"})
            self.assertEqual(r.json()["name"], "改名")
            self.assertEqual(len(client.get("/api/rooms").json()), 1)
            self.assertEqual(client.get("/api/rooms/999").status_code, 404)

            # profiles CRUD + preview PNG
            profiles = client.get("/api/profiles").json()
            self.assertEqual(len(profiles), 1)
            pid = profiles[0]["id"]
            r = client.post("/api/profiles", json={
                "name": "新预设", "emote": {"enable_raw_harvest": False},
                "encode": {"encoder": "libx265"}})
            self.assertEqual(r.status_code, 200)
            new_id = r.json()["id"]
            r = client.put(f"/api/profiles/{new_id}", json={"name": "改名预设"})
            self.assertEqual(r.json()["name"], "改名预设")
            r = client.post(f"/api/profiles/{pid}/preview",
                            json={"title": "预览标题"})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.headers["content-type"], "image/png")
            self.assertTrue(r.content.startswith(b"\x89PNG"))
            self.assertEqual(client.delete(f"/api/profiles/{new_id}").status_code,
                             200)

            # manual task
            video = self.tmp / "录制-12345-20261227-100000-1-示例.flv"
            video.write_bytes(b"x")
            xml = video.with_suffix(".xml")
            xml.write_text("<i></i>", encoding="utf-8")
            r = client.post("/api/tasks/manual",
                            json={"video": str(video), "xml": str(xml)})
            self.assertEqual(r.status_code, 200)
            body = r.json()
            self.assertTrue(body["tasks"])
            self.assertEqual(body["tasks"][0]["step"], "align")
            tasks = client.get("/api/tasks").json()
            self.assertEqual(len(tasks), len(body["tasks"]))
            tid = tasks[0]["id"]
            r = client.post(f"/api/tasks/{tid}/cancel")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["status"], "CANCELLED")
            r = client.post(f"/api/tasks/{tid}/retry")
            self.assertEqual(r.json()["status"], "PENDING")
            r = client.get(f"/api/tasks/{tid}/log")
            self.assertEqual(r.status_code, 200)

            # sessions list/detail
            sessions = client.get("/api/sessions").json()
            self.assertEqual(len(sessions), 1)
            detail = client.get(f"/api/sessions/{sessions[0]['id']}").json()
            self.assertIn("tasks", detail)


class TestEmotesAndAccounts(TempDir):
    def setUp(self):
        super().setUp()
        self.app = create_app(workspace=self.ws_dir, start_worker=False)
        self.client = TestClient(self.app)
        self.client.__enter__()
        # make a tiny valid PNG
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGBA", (16, 16), (255, 0, 0, 255)).save(buf, "PNG")
        self.png = buf.getvalue()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        super().tearDown()

    def test_emote_import_list_image_delete(self):
        src = self.tmp / "妙啊.png"
        src.write_bytes(self.png)
        r = self.client.post("/api/emotes/import",
                             json={"paths": [str(src)]})
        self.assertEqual(r.status_code, 200)
        added = r.json()["added"]
        self.assertEqual(len(added), 1)
        eid = added[0]["id"]
        listing = self.client.get("/api/emotes").json()
        self.assertEqual(listing["count"], 1)
        self.assertTrue(listing["emotes"][0]["exists"])
        img = self.client.get(f"/api/emotes/{eid}/image")
        self.assertEqual(img.status_code, 200)
        self.assertTrue(img.content.startswith(b"\x89PNG"))
        self.assertEqual(self.client.delete(f"/api/emotes/{eid}").status_code, 200)
        self.assertEqual(self.client.get("/api/emotes").json()["count"], 0)

    def test_emote_multipart_import(self):
        r = self.client.post(
            "/api/emotes/import",
            files=[("files", ("测试表情.png", self.png, "image/png"))])
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["count"], 1)

    def test_fetch_room_and_missing(self):
        with mock.patch("emote_danmaku.library.EmoteLibrary.fetch_room_pack",
                        return_value={"total": 1, "added": 1,
                                      "updated": 0, "failed": 0}):
            r = self.client.post("/api/emotes/fetch-room",
                                 json={"room_id": 12345})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["added"], 1)

        class FakeReport:
            def to_dict(self):
                return {"added": ["[doge]"], "existed": [],
                        "missing": [], "errors_by_source": {}}

        with mock.patch("emote_danmaku.emote_resolver.EmoteResolver.resolve",
                        return_value=FakeReport()):
            r = self.client.post("/api/emotes/fetch-missing",
                                 json={"tokens": ["[doge]"]})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["added"], ["[doge]"])

    def test_accounts_cookie_masked_and_verify(self):
        cookie = "SESSDATA=supersecret; bili_jct=csrfsecret"
        r = self.client.post("/api/accounts/cookie", json={
            "role": "emote", "cookie": cookie, "mid": "10001"})
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertNotIn("supersecret", json.dumps(body))
        self.assertNotIn("csrfsecret", json.dumps(body))
        self.assertIn("cookie_masked", body)
        secret = self.ws_dir / ".emote-app" / "secrets" / "cookie.txt"
        self.assertTrue(secret.is_file())
        accounts = self.client.get("/api/accounts").json()
        self.assertEqual(len(accounts), 1)
        aid = accounts[0]["id"]
        with mock.patch("backend.api.accounts._verify_cookie",
                        return_value=(True, "验证通过", "示例用户")):
            r = self.client.post(f"/api/accounts/{aid}/verify")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["ok"])
        self.assertEqual(r.json()["uname"], "示例用户")
        qr = self.client.post("/api/accounts/biliup-qr")
        self.assertEqual(qr.status_code, 200)
        self.assertIn("command", qr.json())


class TestSystemAndWebhookAndWs(TempDir):
    def test_system_health_and_probe_lines(self):
        app = create_app(workspace=self.ws_dir, start_worker=False)
        with TestClient(app) as client:
            class FakeHealth:
                def __init__(self, *a, **k):
                    pass
                def health(self):
                    return {"ok": True, "available": True}

            with mock.patch("backend.api.system.FFmpegAdapter", FakeHealth), \
                 mock.patch("backend.api.system.DanmakuFactoryAdapter", FakeHealth), \
                 mock.patch("backend.api.system.BiliupUploader", FakeHealth), \
                 mock.patch("backend.api.system.RcloneAdapter", FakeHealth), \
                 mock.patch("backend.api.system.CookieUploader", FakeHealth):
                r = client.get("/api/system/health")
            self.assertEqual(r.status_code, 200)
            body = r.json()
            self.assertTrue(body["ok"])
            self.assertIn("tools", body)
            self.assertIn("disk", body)

            with mock.patch("backend.api.system._probe_one",
                            side_effect=lambda name, url, timeout: {
                                "line": name, "url": url, "ok": name == "tx",
                                "status": 200 if name == "tx" else 500,
                                "latency_ms": 10.0 if name == "tx" else 30.0,
                                "error": ""}):
                r = client.post("/api/system/probe-lines",
                                json={"lines": ["tx", "bda2"]})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["best"]["line"], "tx")

    def test_webhook_debounce_creates_workflow(self):
        app = create_app(workspace=self.ws_dir, start_worker=False,
                         debounce_delay=0.05)
        with TestClient(app) as client:
            r = client.post("/api/webhooks/bililive", json={
                "EventType": "SessionStarted",
                "EventData": {"RoomId": 12345, "RoomName": "示例主播"}})
            self.assertEqual(r.status_code, 200)
            video = self.tmp / "录制-12345-20261227-100000-1-示例.flv"
            video.write_bytes(b"x")
            xml = video.with_suffix(".xml")
            xml.write_text("<i></i>", encoding="utf-8")
            r = client.post("/api/webhooks/bililive", json={
                "EventType": "FileClosed",
                "EventData": {"RoomId": 12345, "File": str(video)}})
            self.assertEqual(r.status_code, 200)
            r = client.post("/api/webhooks/bililive", json={
                "EventType": "FileClosed",
                "EventData": {"RoomId": 12345, "File": str(xml)}})
            r = client.post("/api/webhooks/bililive", json={
                "EventType": "SessionEnded",
                "EventData": {"RoomId": 12345}})
            self.assertEqual(r.status_code, 200)
            self.assertTrue(r.json()["scheduled"])
            deadline = time.time() + 3.0
            tasks = []
            while time.time() < deadline:
                tasks = client.get("/api/tasks").json()
                if tasks:
                    break
                time.sleep(0.05)
            self.assertTrue(tasks, "防抖期满后应自动生成任务链")
            steps = [t["step"] for t in tasks]
            self.assertEqual(steps[:4], ["align", "emote_fetch", "make_ass", "burn"])

    def test_websocket_receives_events(self):
        app = create_app(workspace=self.ws_dir, start_worker=False)
        state = app.state.app_state
        with TestClient(app) as client:
            with client.websocket_connect("/api/ws/events") as ws:
                timer = threading.Timer(
                    0.1, lambda: state.bus.publish(
                        "task.updated", {"task_id": 7, "status": "RUNNING"}))
                timer.start()
                msg = ws.receive_json()
                self.assertEqual(msg["type"], "task.updated")
                self.assertEqual(msg["data"]["task_id"], 7)

    def test_auth_token_protects_api_and_ws(self):
        app = create_app(workspace=self.ws_dir, start_worker=False,
                         auth_token="secret-token")
        with TestClient(app) as client:
            self.assertEqual(client.get("/api/rooms").status_code, 401)
            r = client.get("/api/rooms",
                           headers={"X-API-Token": "secret-token"})
            self.assertEqual(r.status_code, 200)
            r = client.get("/api/rooms", params={"token": "secret-token"})
            self.assertEqual(r.status_code, 200)


if __name__ == "__main__":
    unittest.main(verbosity=2)

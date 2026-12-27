"""TASK-C2: external tool adapters (offline mocks only)."""
import json
import shutil
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.adapters import (  # noqa: E402
    AdapterError,
    BiliupUploader,
    BililiveRecorderAdapter,
    CookieUploader,
    DanmakuFactoryAdapter,
    FFmpegAdapter,
    ProcessResult,
    RcloneAdapter,
    run_process,
    shift_ass,
)
from emote_danmaku.progress import ProgressEvent  # noqa: E402


class TempDir(unittest.TestCase):
    def setUp(self):
        self.tmp = ROOT / ".test-tmp" / f"c2_{self.__class__.__name__}_{id(self)}"
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.tmp.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestCommon(TempDir):
    def test_adapter_error_payload(self):
        err = AdapterError("x", "failed", retryable=True, raw="raw")
        self.assertEqual(err.to_dict(), {
            "code": "x", "message": "failed",
            "retryable": True, "raw": "raw"})

    def test_run_process_streams_logs_and_progress(self):
        code = ("import sys\n"
                "print('Duration: 00:00:10.00', flush=True)\n"
                "print('frame=1 time=00:00:05.00', flush=True)\n")
        logs, events = [], []
        res = run_process(
            [sys.executable, "-c", code], stage="burn",
            log_cb=logs.append, progress_cb=events.append,
            parse_ffmpeg=True)
        self.assertEqual(res.returncode, 0)
        self.assertFalse(res.cancelled)
        self.assertTrue(logs)
        self.assertTrue(any(isinstance(e, ProgressEvent) for e in events))
        self.assertTrue(any(e.current == 5.0 for e in events))

    def test_run_process_cancel_event(self):
        ev = threading.Event()
        ev.set()
        res = run_process([sys.executable, "-c", "import time; time.sleep(5)"],
                          cancel_event=ev, stage="burn")
        self.assertTrue(res.cancelled)


class TestRecorderAdapter(unittest.TestCase):
    def test_normalize_webhook_variants(self):
        started = BililiveRecorderAdapter.normalize_webhook({
            "EventType": "SessionStarted",
            "EventData": {"RoomId": 12345, "RoomName": "示例主播"},
        })
        self.assertEqual(started["event"], "SessionStarted")
        self.assertEqual(started["room_id"], 12345)
        closed = BililiveRecorderAdapter.normalize_webhook({
            "event": "file_closed",
            "data": {"room_id": "12345", "file": "C:/rec/a.flv"},
        })
        self.assertEqual(closed["event"], "FileClosed")
        self.assertEqual(closed["file_type"], ".flv")
        ended = BililiveRecorderAdapter.normalize_webhook({
            "type": "SessionEnded", "roomId": 12345})
        self.assertEqual(ended["event"], "SessionEnded")

    def test_session_key(self):
        self.assertEqual(
            BililiveRecorderAdapter.session_key(12345, "2026-12-27"),
            "12345_20261227")

    def test_list_rooms_normalized(self):
        adapter = BililiveRecorderAdapter()
        with mock.patch.object(adapter, "_get_json", return_value={
                "rooms": [{"room_id": 1, "uname": "A", "recording": True}]}):
            rooms = adapter.list_rooms()
        self.assertEqual(rooms[0]["room_id"], 1)
        self.assertTrue(rooms[0]["recording"])

    def test_unreachable_returns_structured_error(self):
        adapter = BililiveRecorderAdapter(base_url="http://127.0.0.1:1",
                                          timeout=0.2)
        with self.assertRaises(AdapterError) as ctx:
            adapter.list_rooms()
        self.assertTrue(ctx.exception.code.startswith("recorder_"))
        self.assertIn("retryable", ctx.exception.to_dict())


class TestDanmakuFactoryAdapter(TempDir):
    def test_build_args_always_has_font_size_strict(self):
        args = DanmakuFactoryAdapter.build_args({"fontsize": 40}, "1920x1080")
        self.assertIn("--font-size-strict", args)

    def test_missing_exe_structured_error(self):
        adapter = DanmakuFactoryAdapter()
        adapter.exe = self.tmp / "nope.exe"
        with self.assertRaises(AdapterError) as ctx:
            adapter.convert(self.tmp / "a.xml", self.tmp / "a.ass")
        self.assertEqual(ctx.exception.code, "tool_missing")

    def test_convert_runs_subprocess_and_moves_output(self):
        exe = self.tmp / "DanmakuFactory.exe"
        exe.write_bytes(b"stub")
        xml = self.tmp / "d.xml"
        xml.write_text("<i></i>", encoding="utf-8")
        out = self.tmp / "out.ass"

        def fake_run(cmd, **kw):
            self.assertIn("--font-size-strict", cmd)
            out.write_text("[Script Info]\n", encoding="utf-8")
            return ProcessResult(0, "ok")

        adapter = DanmakuFactoryAdapter(exe=exe)
        with mock.patch("backend.adapters.danmaku_factory.run_process",
                        side_effect=fake_run):
            res = adapter.convert(xml, out, config={"fontsize": 40})
        self.assertTrue(res["ok"])
        self.assertTrue(out.is_file())


class TestFFmpegAdapter(TempDir):
    def test_build_command_and_shift_ass(self):
        exe = self.tmp / "ffmpeg.exe"
        exe.write_bytes(b"stub")
        adapter = FFmpegAdapter(exe=exe, ffprobe=self.tmp / "ffprobe.exe")
        cmd = adapter.build_command(
            "in.flv", "sub.ass", "out.mp4",
            config={"crf": 23, "preset": "medium"}, encoder="libx265")
        self.assertIn("-tag:v", cmd)
        self.assertIn("hvc1", cmd)
        self.assertTrue(any("ass=" in c for c in cmd))

        src = self.tmp / "in.ass"
        src.write_text(
            "[Events]\n"
            "Dialogue: 0,0:00:10.00,0:00:15.00,R2L,,0,0,0,,x\n"
            "Dialogue: 0,0:00:02.00,0:00:04.00,R2L,,0,0,0,,y\n",
            encoding="utf-8")
        dst = self.tmp / "out.ass"
        shift_ass(src, 10.0, dst, negative_mode="skip")
        text = dst.read_text(encoding="utf-8-sig")
        self.assertIn("0:00:00.00,0:00:05.00", text)
        self.assertNotIn("y", text)

    def test_encode_with_mocked_process(self):
        exe = self.tmp / "ffmpeg.exe"
        exe.write_bytes(b"stub")
        adapter = FFmpegAdapter(exe=exe, ffprobe=self.tmp / "ffprobe.exe")
        adapter._encoder_cache["libx264"] = True
        out = self.tmp / "out.mp4"
        events = []

        def fake_run(cmd, **kw):
            out.write_bytes(b"video")
            return ProcessResult(0, "")

        with mock.patch("backend.adapters.ffmpeg.run_process",
                        side_effect=fake_run):
            res = adapter.encode(
                "in.flv", "sub.ass", out, config={"encoder": "libx264"},
                progress_cb=events.append)
        self.assertTrue(res["ok"])
        self.assertEqual(res["encoder"], "libx264")
        self.assertTrue(out.is_file())

    def test_cancel_raises_structured(self):
        exe = self.tmp / "ffmpeg.exe"
        exe.write_bytes(b"stub")
        adapter = FFmpegAdapter(exe=exe, ffprobe=self.tmp / "ffprobe.exe")
        adapter._encoder_cache["libx264"] = True
        with mock.patch("backend.adapters.ffmpeg.run_process",
                        return_value=ProcessResult(-1, "", cancelled=True)):
            with self.assertRaises(AdapterError) as ctx:
                adapter.encode("in.flv", "sub.ass", self.tmp / "o.mp4",
                               config={"encoder": "libx264"})
        self.assertEqual(ctx.exception.code, "cancelled")


class TestUploadAdapters(TempDir):
    def test_biliup_upload_defaults_dry_run(self):
        captured = {}

        def fake_upload(folder, cfg, **kw):
            captured["cfg"] = cfg
            captured["kw"] = kw
            return {"status": "dry_run", "method": "biliup"}

        with mock.patch("emote_danmaku.upload.upload", fake_upload):
            res = BiliupUploader().upload(self.tmp, {"upload": {"enabled": True}})
        self.assertTrue(res["dry_run"])
        self.assertTrue(captured["kw"]["dry_run"])
        self.assertEqual(res["status"], "dry_run")

    def test_cookie_upload_defaults_dry_run_and_cancel(self):
        def fake_upload(folder, cfg, **kw):
            return {"status": "dry_run", "method": "cookie"}

        with mock.patch("emote_danmaku.upload.upload", fake_upload):
            res = CookieUploader().upload(self.tmp, {"upload": {}})
        self.assertTrue(res["dry_run"])
        self.assertEqual(res["method"], "cookie")
        ev = threading.Event()
        ev.set()
        with self.assertRaises(AdapterError) as ctx:
            CookieUploader().upload(self.tmp, {"upload": {}}, cancel_event=ev)
        self.assertEqual(ctx.exception.code, "cancelled")

    def test_cookie_upload_file_maps_progress(self):
        class FakeClient:
            def __init__(self, *a, **k):
                pass

        seen = []

        def fake_upload_file(client, path, **kw):
            kw["on_progress"](10, 100, 5.0, 18.0)
            return {"filename": "obj", "desc": ""}

        with mock.patch("emote_danmaku.cookie_upload.CookieClient", FakeClient):
            with mock.patch("emote_danmaku.cookie_upload.upload_file",
                            side_effect=fake_upload_file):
                CookieUploader().upload_file(
                    self.tmp / "a.mp4", cookie="SESSDATA=x; bili_jct=y",
                    progress_cb=seen.append)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0].stage, "upload")
        self.assertEqual(seen[0].current, 10)
        self.assertEqual(seen[0].total, 100)


class TestRcloneAdapter(TempDir):
    def test_missing_tool_structured(self):
        adapter = RcloneAdapter(exe=self.tmp / "nope.exe")
        with self.assertRaises(AdapterError) as ctx:
            adapter.sync("a", "remote:b", dry_run=True)
        self.assertEqual(ctx.exception.code, "tool_missing")

    def test_sync_dry_run_command(self):
        exe = self.tmp / "rclone.exe"
        exe.write_bytes(b"stub")
        adapter = RcloneAdapter(exe=exe)
        with mock.patch("backend.adapters.rclone.run_process",
                        return_value=ProcessResult(0, "ok")) as m:
            res = adapter.sync("a", "remote:b", dry_run=True)
        self.assertTrue(res["ok"])
        cmd = m.call_args.args[0]
        self.assertIn("--dry-run", cmd)


if __name__ == "__main__":
    unittest.main(verbosity=2)

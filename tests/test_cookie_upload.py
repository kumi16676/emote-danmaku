"""Cookie 直投的测试（不联网，只测逻辑）。"""
import base64
import importlib.util
import json
import re
import shutil
import ssl
import sys
import threading
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest import mock

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from emote_danmaku import cookie_upload as CU
from emote_danmaku import upload as U


class TestCookieClient(unittest.TestCase):
    def test_parses_fields(self):
        c = CU.CookieClient("SESSDATA=abc; bili_jct=def; DedeUserID=123")
        self.assertEqual(c.csrf, "def")
        self.assertEqual(c.fields["SESSDATA"], "abc")

    def test_missing_sessdata_raises(self):
        with self.assertRaises(CU.CookieUploadError) as ctx:
            CU.CookieClient("bili_jct=def")
        self.assertIn("SESSDATA", str(ctx.exception))

    def test_missing_jct_raises(self):
        with self.assertRaises(CU.CookieUploadError) as ctx:
            CU.CookieClient("SESSDATA=abc")
        self.assertIn("bili_jct", str(ctx.exception))

    def test_headers_include_upos_auth(self):
        c = CU.CookieClient("SESSDATA=abc; bili_jct=def")
        h = c._headers(upos_auth="signature")
        self.assertEqual(h["X-Upos-Auth"], "signature")
        self.assertIn("SESSDATA=abc", h["Cookie"])

    def test_headers_without_upos_auth(self):
        c = CU.CookieClient("SESSDATA=abc; bili_jct=def")
        self.assertNotIn("X-Upos-Auth", c._headers())


class TestPickEndpoint(unittest.TestCase):
    def test_prefers_tx(self):
        info = {"endpoints": ["//upos-cs-upcdnbda2.bilivideo.com",
                              "//upos-cs-upcdntx.bilivideo.com"]}
        self.assertIn("upcdntx", CU._pick_endpoint(info, "tx"))

    def test_falls_back_to_first(self):
        info = {"endpoints": ["//a.example.com", "//b.example.com"]}
        self.assertEqual(CU._pick_endpoint(info, "tx"), "//a.example.com")

    def test_uses_endpoint_field(self):
        info = {"endpoint": "//only.example.com", "endpoints": []}
        self.assertEqual(CU._pick_endpoint(info, "tx"), "//only.example.com")


class TestResolveCookieText(unittest.TestCase):
    def test_from_config(self):
        got = U._resolve_cookie_text({"cookie": "SESSDATA=x; bili_jct=y"})
        self.assertIn("SESSDATA=x", got)

    def test_empty_when_nothing(self):
        got = U._resolve_cookie_text({})
        # 项目根可能有 cookies.json，所以只断言类型
        self.assertIsInstance(got, str)


class TestMethodSwitch(unittest.TestCase):
    def test_default_is_cookie(self):
        import inspect
        src = inspect.getsource(U.upload)
        self.assertIn('"cookie"', src)
        self.assertIn("upload_by_cookie", src)


class TestTLS(unittest.TestCase):
    def test_default_verifies_certificates(self):
        ctx = CU._ctx()
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)

    def test_insecure_only_when_requested(self):
        ctx = CU._ctx(True)
        self.assertEqual(ctx.verify_mode, ssl.CERT_NONE)
        self.assertFalse(ctx.check_hostname)

    def test_client_stores_insecure_flag(self):
        c = CU.CookieClient("SESSDATA=a; bili_jct=b", insecure_tls=True)
        self.assertEqual(c._ssl_ctx.verify_mode, ssl.CERT_NONE)


class FakeUPOSClient(CU.CookieClient):
    """离线假客户端：模拟 preupload / init / put / merge / submit。"""

    def __init__(self, *, chunk_size=4, upload_id="up-1", fail_put=None):
        super().__init__("SESSDATA=abc; bili_jct=def", log=lambda *_: None)
        self.chunk_size = chunk_size
        self.upload_id = upload_id
        self.fail_put = fail_put
        self.preupload_urls = []
        self.init_urls = []
        self.put_calls = []
        self.merge_urls = []
        self.cover_forms = []
        self.submit_payloads = []
        self.post_json_response = {
            "code": 0, "data": {"bvid": "BV1xx411c7mD", "aid": 1}}

    def get_json(self, url):
        self.preupload_urls.append(url)
        return {
            "OK": 1,
            "upos_uri": "upos://bucket/obj.mp4",
            "auth": "auth-sign",
            "endpoint": "//upos.example.com",
            "endpoints": ["//upos.example.com"],
            "chunk_size": self.chunk_size,
        }

    def post_form(self, url, form, upos_auth=""):
        if "uploads&output=json" in url:
            self.init_urls.append(url)
            return {"upload_id": self.upload_id, "OK": 1}
        if "/cover/up" in url:
            self.cover_forms.append((url, form))
            return {"code": 0, "data": {"url": "https://i0.hdslb.com/cover.jpg"}}
        self.merge_urls.append(url)
        return {"OK": 1}

    def post_json(self, url, payload):
        self.submit_payloads.append((url, payload))
        return self.post_json_response

    def put_chunk(self, url, data, upos_auth="", retries=5, backoff=0.5,
                  cancel_event=None):
        idx = int(re.search(r"partNumber=(\d+)", url).group(1))
        self.put_calls.append((url, data, upos_auth))
        if self.fail_put is not None:
            exc = self.fail_put(idx, url)
            if exc is not None:
                raise exc
        return 200


class TempDir(unittest.TestCase):
    def setUp(self):
        self.tmp = ROOT / ".test-tmp" / f"cu_{self.__class__.__name__}_{id(self)}"
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.tmp.mkdir(parents=True, exist_ok=True)
        self.ckpt_dir = self.tmp / "chunks"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make_file(self, data=b"0123456789", name="video.mp4"):
        p = self.tmp / name
        p.write_bytes(data)
        return p


class TestChunkURL(TempDir):
    def test_chunk_is_zero_based_and_has_bounds(self):
        path = self.make_file(b"0123456789")
        client = FakeUPOSClient(chunk_size=4)
        CU.upload_file(client, path, chunk_size=4, concurrency=1,
                       checkpoint_dir=self.ckpt_dir)
        self.assertEqual(len(client.put_calls), 3)
        parsed = []
        for url, _data, _auth in client.put_calls:
            q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            parsed.append({k: v[0] for k, v in q.items()})
        self.assertEqual([p["partNumber"] for p in parsed], ["1", "2", "3"])
        self.assertEqual([p["chunk"] for p in parsed], ["0", "1", "2"])
        self.assertEqual([p["chunks"] for p in parsed], ["3", "3", "3"])
        self.assertEqual([p["size"] for p in parsed], ["4", "4", "2"])
        self.assertEqual([p["total"] for p in parsed], ["10", "10", "10"])
        self.assertEqual([p["start"] for p in parsed], ["0", "4", "8"])
        self.assertEqual([p["end"] for p in parsed], ["3", "7", "9"])
        self.assertTrue(all(p["uploadId"] == "up-1" for p in parsed))

    def test_preupload_sends_line_preference(self):
        path = self.make_file(b"x")
        client = FakeUPOSClient(chunk_size=4)
        CU.preupload(client, path.name, 1, line="tx")
        self.assertIn("line=tx", client.preupload_urls[0])

    def test_progress_callback_and_merge(self):
        path = self.make_file(b"0123456789")
        client = FakeUPOSClient(chunk_size=4)
        seen = []
        CU.upload_file(
            client, path, chunk_size=4, concurrency=2,
            checkpoint_dir=self.ckpt_dir,
            on_progress=lambda done, total, speed, eta: seen.append(
                (done, total, speed, eta)))
        self.assertEqual(len(client.merge_urls), 1)
        self.assertEqual(len(seen), 3)
        self.assertEqual(seen[-1][0], 10)
        self.assertEqual(seen[-1][1], 10)
        self.assertGreaterEqual(seen[-1][2], 0)
        self.assertGreaterEqual(seen[-1][3], 0)
        self.assertEqual(list(self.ckpt_dir.glob("*.json")), [])


class TestPutChunkRetry(unittest.TestCase):
    class _Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b""

    def _client(self, failures):
        client = CU.CookieClient("SESSDATA=a; bili_jct=b",
                                 log=lambda *_: None)
        calls = []

        def fake_open(req, timeout):
            calls.append(req.full_url)
            if len(calls) <= failures:
                raise urllib.error.URLError("temporary")
            return self._Resp()

        client._open = fake_open
        return client, calls

    def test_retries_five_times_then_succeeds(self):
        client, calls = self._client(failures=4)
        status = client.put_chunk("https://upos.example/x", b"data",
                                  retries=5, backoff=0)
        self.assertEqual(status, 200)
        self.assertEqual(len(calls), 5)

    def test_fails_after_five_retries(self):
        client, calls = self._client(failures=10)
        with self.assertRaises(CU.CookieUploadError) as ctx:
            client.put_chunk("https://upos.example/x", b"data",
                             retries=5, backoff=0)
        self.assertEqual(len(calls), 5)
        self.assertIn("5", str(ctx.exception))

    def test_http_404_is_session_error_without_retry(self):
        client = CU.CookieClient("SESSDATA=a; bili_jct=b",
                                 log=lambda *_: None)
        calls = []

        def fake_open(req, timeout):
            calls.append(1)
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found",
                                         {}, None)

        client._open = fake_open
        with self.assertRaises(CU.CookieUploadSessionError):
            client.put_chunk("https://upos.example/x", b"data",
                             retries=5, backoff=0)
        self.assertEqual(len(calls), 1)

    def test_cancel_event_interrupts_retry(self):
        client = CU.CookieClient("SESSDATA=a; bili_jct=b",
                                 log=lambda *_: None)
        ev = threading.Event()

        def fake_open(req, timeout):
            ev.set()
            raise urllib.error.URLError("temporary")

        client._open = fake_open
        with self.assertRaises(CU.CookieUploadCancelled):
            client.put_chunk("https://upos.example/x", b"data",
                             retries=5, backoff=0.05, cancel_event=ev)


class TestResumeAndRebuild(TempDir):
    def test_resume_skips_done_chunks(self):
        path = self.make_file(b"0123456789")
        fail_once = {"failed": False}

        def fail_part2(idx, url):
            if idx == 2 and not fail_once["failed"]:
                fail_once["failed"] = True
                return CU.CookieUploadError("part 2 failed")
            return None

        c1 = FakeUPOSClient(chunk_size=4, fail_put=fail_part2)
        with self.assertRaises(CU.CookieUploadError):
            CU.upload_file(c1, path, chunk_size=4, concurrency=1,
                           checkpoint_dir=self.ckpt_dir)
        self.assertEqual(len(c1.put_calls), 2)  # part1 ok, part2 failed
        ckpt_files = list(self.ckpt_dir.glob("*.json"))
        self.assertEqual(len(ckpt_files), 1)
        data = json.loads(ckpt_files[0].read_text(encoding="utf-8"))
        self.assertEqual(data["done_parts"], [1])
        self.assertEqual(data["upload_id"], "up-1")

        c2 = FakeUPOSClient(chunk_size=4)
        CU.upload_file(c2, path, chunk_size=4, concurrency=1,
                       checkpoint_dir=self.ckpt_dir)
        self.assertEqual(c2.preupload_urls, [], "续传不该重新 preupload")
        self.assertEqual(c2.init_urls, [], "续传不该重新初始化上传会话")
        got_parts = [int(re.search(r"partNumber=(\d+)", u).group(1))
                     for u, _, _ in c2.put_calls]
        self.assertEqual(got_parts, [2, 3])
        self.assertEqual(len(c2.merge_urls), 1)
        self.assertEqual(list(self.ckpt_dir.glob("*.json")), [])

    def test_invalid_session_rebuilds_from_scratch(self):
        path = self.make_file(b"0123456789")
        c1 = FakeUPOSClient(
            chunk_size=4,
            fail_put=lambda idx, url: (CU.CookieUploadError("boom")
                                       if idx == 2 else None))
        with self.assertRaises(CU.CookieUploadError):
            CU.upload_file(c1, path, chunk_size=4, concurrency=1,
                           checkpoint_dir=self.ckpt_dir)

        def fail_old_session(idx, url):
            if "uploadId=up-1" in url:
                return CU.CookieUploadSessionError("HTTP 404")
            return None

        c2 = FakeUPOSClient(chunk_size=4, upload_id="up-2",
                            fail_put=fail_old_session)
        CU.upload_file(c2, path, chunk_size=4, concurrency=1,
                       checkpoint_dir=self.ckpt_dir)
        self.assertEqual(len(c2.preupload_urls), 1, "会话失效后应重新 preupload")
        self.assertEqual(len(c2.init_urls), 1, "会话失效后应重新 init")
        got = [urllib.parse.parse_qs(urllib.parse.urlparse(u).query)
               for u, _, _ in c2.put_calls]
        by_id = {}
        for q in got:
            by_id.setdefault(q["uploadId"][0], []).append(
                int(q["partNumber"][0]))
        self.assertEqual(by_id.get("up-2"), [1, 2, 3],
                         "重建后所有分片都要重传")
        self.assertEqual(by_id.get("up-1"), [2],
                         "旧会话只应尝试失败的那一片")
        self.assertEqual(len(c2.merge_urls), 1)
        self.assertEqual(list(self.ckpt_dir.glob("*.json")), [])

    def test_cancel_event_stops_upload(self):
        path = self.make_file(b"0123456789")
        client = FakeUPOSClient(chunk_size=4)
        ev = threading.Event()
        ev.set()
        with self.assertRaises(CU.CookieUploadCancelled):
            CU.upload_file(client, path, chunk_size=4, concurrency=1,
                           cancel_event=ev, checkpoint_dir=self.ckpt_dir)
        self.assertEqual(client.put_calls, [])
        self.assertEqual(client.preupload_urls, [])


class TestSubmitAndCover(TempDir):
    def test_submit_payload_passes_watermark_and_flags(self):
        client = FakeUPOSClient()
        data = CU.submit(
            client, "标题", [{"filename": "obj", "desc": ""}],
            tid=130, tag="标签", desc="简介", source="https://live.example/1",
            cover="https://i0.hdslb.com/cover.jpg", dtime=1797040800,
            no_reprint=1, copyright_=2,
            extra_fields={"watermark": {"state": 0}})
        self.assertEqual(data["bvid"], "BV1xx411c7mD")
        url, payload = client.submit_payloads[0]
        self.assertIn("csrf=def", url)
        self.assertEqual(payload["watermark"]["state"], 0)
        self.assertEqual(payload["copyright"], 2)
        self.assertEqual(payload["no_reprint"], 1)
        self.assertEqual(payload["cover"], "https://i0.hdslb.com/cover.jpg")
        self.assertEqual(payload["dtime"], 1797040800)

    def test_submit_fatal_codes_raise(self):
        for code in (21566, 412, 601, -101):
            with self.subTest(code=code):
                client = FakeUPOSClient()
                client.post_json_response = {"code": code, "message": "x"}
                with self.assertRaises(CU.CookieUploadFatalError) as ctx:
                    CU.submit(client, "标题", [])
                self.assertEqual(ctx.exception.code, code)

    def test_upload_cover_posts_base64_data_url(self):
        img = self.tmp / "cover.png"
        img.write_bytes(b"\x89PNG\r\n\x1a\nfake")
        client = FakeUPOSClient()
        url = CU.upload_cover(client, img)
        self.assertEqual(url, "https://i0.hdslb.com/cover.jpg")
        form_url, form = client.cover_forms[0]
        self.assertIn("csrf=def", form_url)
        self.assertTrue(form["cover"].startswith("data:image/png;base64,"))
        decoded = base64.b64decode(form["cover"].split(",", 1)[1])
        self.assertEqual(decoded, img.read_bytes())


class TestUploadByCookieIntegration(TempDir):
    def _run(self, attrs, opts_kw=None, cover=None):
        video = self.tmp / "录制-1-20261212-100000-1-x_带表情.mp4"
        video.write_bytes(b"x")
        cfg = {"cookie": "SESSDATA=x; bili_jct=y",
               "upload": {"method": "cookie", "enabled": True}}
        opts = U.UploadOptions.from_config({"upload": opts_kw or {}})
        spec = importlib.util.spec_from_file_location(
            "_ed_cookie_upload", ROOT / "emote_danmaku" / "cookie_upload.py")

        class Loader:
            def create_module(self, spec):
                return None

            def exec_module(self, module):
                for k, v in attrs.items():
                    setattr(module, k, v)

        spec.loader = Loader()
        with mock.patch("importlib.util.spec_from_file_location",
                        return_value=spec):
            return U.upload_by_cookie(
                self.tmp, cfg, [video], opts, "标题", cover, None,
                log=lambda *_: None)

    def test_cover_extra_fields_and_flags_are_passed(self):
        submitted = {}

        def fake_upload_file(client, path, **kw):
            return {"filename": "obj", "desc": ""}

        def fake_upload_cover(client, cover):
            return "https://i0.hdslb.com/cover.jpg"

        def fake_submit(client, title, videos, **kw):
            submitted.update(kw)
            return {"bvid": "BV1xx411c7mD", "aid": 2}

        cover = self.tmp / "cover.jpg"
        cover.write_bytes(b"jpg")
        res = self._run(
            {
                "CookieClient": lambda *a, **k: FakeUPOSClient(),
                "CookieUploadError": CU.CookieUploadError,
                "CookieUploadFatalError": CU.CookieUploadFatalError,
                "CookieUploadCancelled": CU.CookieUploadCancelled,
                "upload_file": fake_upload_file,
                "upload_cover": fake_upload_cover,
                "submit": fake_submit,
            },
            opts_kw={"extraFields": {"watermark": {"state": 0}},
                     "copyright": 2, "noReprint": 1},
            cover=cover)
        self.assertEqual(res["bvid"], "BV1xx411c7mD")
        self.assertEqual(submitted["cover"], "https://i0.hdslb.com/cover.jpg")
        self.assertEqual(submitted["extra_fields"]["watermark"]["state"], 0)
        self.assertEqual(submitted["copyright_"], 2)
        self.assertEqual(submitted["no_reprint"], 1)
        self.assertEqual(U.read_marker(self.tmp)["bvid"], "BV1xx411c7mD")

    def test_fatal_error_is_classified_fast(self):
        calls = []

        def fake_upload_file(client, path, **kw):
            calls.append(path)
            raise CU.CookieUploadFatalError("x", code=21566)

        with self.assertRaises(U.UploadError) as ctx:
            self._run({
                "CookieClient": lambda *a, **k: FakeUPOSClient(),
                "CookieUploadError": CU.CookieUploadError,
                "CookieUploadFatalError": CU.CookieUploadFatalError,
                "CookieUploadCancelled": CU.CookieUploadCancelled,
                "upload_file": fake_upload_file,
                "upload_cover": lambda *a, **k: "",
                "submit": lambda *a, **k: {},
            })
        self.assertEqual(len(calls), 1)
        self.assertIn("21566", str(ctx.exception))
        self.assertIsNone(U.read_marker(self.tmp))


if __name__ == "__main__":
    unittest.main(verbosity=2)

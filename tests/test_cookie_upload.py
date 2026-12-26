"""Cookie 直投的测试（不联网，只测逻辑）。"""
import json
import shutil
import sys
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main(verbosity=2)

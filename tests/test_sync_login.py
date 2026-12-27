"""sync_login.py 的测试。"""
import json
import shutil
import sys
import unittest
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import sync_login as S


class TempDir(unittest.TestCase):
    def setUp(self):
        self.tmp = ROOT / ".test-tmp" / f"login_{self.__class__.__name__}_{id(self)}"
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.tmp.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestReadBiliupCookie(TempDir):
    def test_reads_cookie_info(self):
        p = self.tmp / "cookies.json"
        p.write_text(json.dumps({
            "cookie_info": {"cookies": [
                {"name": "SESSDATA", "value": "abc"},
                {"name": "bili_jct", "value": "def"},
            ]},
            "token_info": {"mid": 123, "access_token": "tok"},
            "sso": [],
        }), encoding="utf-8")

        saved = S.ROOT
        S.ROOT = self.tmp
        try:
            cookie, info = S.read_biliup_cookie()
        finally:
            S.ROOT = saved

        self.assertEqual(cookie, "SESSDATA=abc; bili_jct=def")
        self.assertEqual(info["mid"], 123)
        self.assertTrue(info["has_token"])

    def test_missing_file(self):
        saved = S.ROOT
        S.ROOT = self.tmp
        try:
            cookie, info = S.read_biliup_cookie()
        finally:
            S.ROOT = saved
        self.assertEqual(cookie, "")
        self.assertEqual(info, {})


class TestWriteBemCookie(TempDir):
    def test_writes_file(self):
        saved = S.bem_cookie_path
        target = self.tmp / "biliemoji-dd" / "cookie.txt"
        S.bem_cookie_path = lambda: target
        try:
            p = S.write_bem_cookie("SESSDATA=x; bili_jct=y")
            self.assertTrue(p.is_file())
            self.assertIn("SESSDATA=x", p.read_text(encoding="utf-8"))
        finally:
            S.bem_cookie_path = saved

    def test_strips_whitespace(self):
        saved = S.bem_cookie_path
        target = self.tmp / "c.txt"
        S.bem_cookie_path = lambda: target
        try:
            S.write_bem_cookie("  SESSDATA=x  ")
            self.assertEqual(target.read_text(encoding="utf-8"), "SESSDATA=x")
        finally:
            S.bem_cookie_path = saved


class TestSetBemCookieValidation(unittest.TestCase):
    def test_empty_rejected(self):
        self.assertEqual(S.do_set_bem_cookie(""), 2)

    def test_missing_sessdata_rejected(self):
        self.assertEqual(S.do_set_bem_cookie("foo=bar"), 2)


class TestSslContext(unittest.TestCase):
    def test_unverified_context_disables_checking(self):
        """登录态查询故意跳过证书校验（这台机器证书链有问题）。"""
        import ssl
        ctx = S._unverified_context()
        self.assertEqual(ctx.verify_mode, ssl.CERT_NONE)
        self.assertFalse(ctx.check_hostname)

    def test_verify_uses_unverified_context(self):
        import inspect
        src = inspect.getsource(S.verify_cookie)
        self.assertIn("_unverified_context", src)


class TestVerifyCookieEmpty(unittest.TestCase):
    def test_empty_cookie(self):
        ok, uname, why = S.verify_cookie("")
        self.assertFalse(ok)
        self.assertEqual(why, "没有 cookie")


class TestSharedSslHelpers(unittest.TestCase):
    def test_unused_ssl_context_removed(self):
        self.assertFalse(hasattr(S, "_ssl_context"))

    def test_unverified_context_delegates_to_http(self):
        import inspect
        src = inspect.getsource(S._unverified_context)
        self.assertIn("ed_http.ssl_context(True)", src)


if __name__ == "__main__":
    unittest.main(verbosity=2)

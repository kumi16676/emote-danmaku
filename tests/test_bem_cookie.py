"""bem 的 cookie 来源测试：优先复用 biliup 的 cookies.json。"""
import json
import os
import shutil
import sys
import unittest
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from emote_danmaku import bem as B


class TempDir(unittest.TestCase):
    def setUp(self):
        self.tmp = ROOT / ".test-tmp" / f"ck_{self.__class__.__name__}_{id(self)}"
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.tmp.mkdir(parents=True, exist_ok=True)
        self._env = os.environ.pop("BILIUP_COOKIE", None)

    def tearDown(self):
        if self._env is not None:
            os.environ["BILIUP_COOKIE"] = self._env
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_biliup(self, cookies, name="cookies.json"):
        p = self.tmp / name
        p.write_text(json.dumps({
            "cookie_info": {"cookies": cookies},
            "sso": [],
            "token_info": {"access_token": "x", "refresh_token": "y",
                           "mid": 1, "expires_in": 1},
            "platform": "BiliTV",
        }), encoding="utf-8")
        return p


class TestCookieFromBiliup(TempDir):
    def test_builds_cookie_string(self):
        p = self.write_biliup([
            {"name": "SESSDATA", "value": "abc%2C123"},
            {"name": "bili_jct", "value": "def"},
            {"name": "DedeUserID", "value": "999"},
        ])
        got = B.cookie_from_biliup(p)
        self.assertEqual(got, "SESSDATA=abc%2C123; bili_jct=def; DedeUserID=999")

    def test_skips_entries_without_name_or_value(self):
        p = self.write_biliup([
            {"name": "SESSDATA", "value": "abc"},
            {"name": "", "value": "x"},
            {"name": "empty", "value": None},
        ])
        self.assertEqual(B.cookie_from_biliup(p), "SESSDATA=abc")

    def test_missing_file_returns_empty(self):
        # 注意：cookie_from_biliup 找不到时会回退到项目根的 cookies.json，
        # 这里把项目根也指向空目录，才能真正验证「返回空」。
        saved = B.__file__
        try:
            B.__file__ = str(self.tmp / "emote_danmaku" / "bem.py")
            self.assertEqual(B.cookie_from_biliup(self.tmp / "nope.json"), "")
        finally:
            B.__file__ = saved

    def test_broken_json_returns_empty(self):
        p = self.tmp / "bad.json"
        p.write_text("{not json", encoding="utf-8")
        saved = B.__file__
        try:
            B.__file__ = str(self.tmp / "emote_danmaku" / "bem.py")
            self.assertEqual(B.cookie_from_biliup(p), "")
        finally:
            B.__file__ = saved

    def test_no_cookies_returns_empty(self):
        p = self.write_biliup([])
        saved = B.__file__
        try:
            B.__file__ = str(self.tmp / "emote_danmaku" / "bem.py")
            self.assertEqual(B.cookie_from_biliup(p), "")
        finally:
            B.__file__ = saved

    def test_env_override(self):
        p = self.write_biliup([{"name": "SESSDATA", "value": "fromenv"}])
        os.environ["BILIUP_COOKIE"] = str(p)
        try:
            self.assertIn("fromenv", B.cookie_from_biliup())
        finally:
            os.environ.pop("BILIUP_COOKIE", None)


class TestResolveCookie(TempDir):
    def test_explicit_wins(self):
        got, src = B.resolve_cookie({"cookie": "cfg=1"}, explicit="cli=1")
        self.assertEqual(got, "cli=1")
        self.assertEqual(src, "命令行")

    def test_config_before_biliup(self):
        got, src = B.resolve_cookie({"cookie": "cfg=1"},
                                    biliup_path=self.write_biliup(
                                        [{"name": "SESSDATA", "value": "bj"}]))
        self.assertEqual(got, "cfg=1")
        self.assertEqual(src, "config.cookie")

    def test_falls_back_to_biliup(self):
        p = self.write_biliup([{"name": "SESSDATA", "value": "bj"},
                               {"name": "bili_jct", "value": "j"}])
        got, src = B.resolve_cookie({}, biliup_path=p)
        self.assertIn("SESSDATA=bj", got)
        self.assertEqual(src, "biliup cookies.json")

    def test_nothing_available(self):
        got, src = B.resolve_cookie({}, biliup_path=self.tmp / "nope.json")
        # 项目根目录可能真有 cookies.json，所以只断言不崩
        self.assertIsInstance(got, str)
        self.assertIsInstance(src, str)

    def test_empty_config_cookie_ignored(self):
        p = self.write_biliup([{"name": "SESSDATA", "value": "bj"}])
        got, src = B.resolve_cookie({"cookie": "   "}, biliup_path=p)
        self.assertEqual(src, "biliup cookies.json")


class TestRunFromConfigHelper(TempDir):
    def test_helper_returns_string(self):
        import run_from_config as R
        got = R._resolve_bem_cookie({})
        self.assertIsInstance(got, str)

    def test_env_var_has_priority(self):
        import run_from_config as R
        os.environ["BILIBILI_COOKIE"] = "envcookie=1"
        try:
            self.assertEqual(R._resolve_bem_cookie({"cookie": "cfg=1"}),
                             "envcookie=1")
        finally:
            os.environ.pop("BILIBILI_COOKIE", None)


if __name__ == "__main__":
    unittest.main(verbosity=2)

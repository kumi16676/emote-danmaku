"""bem 的 cookie 来源测试：优先复用 biliup 的 cookies.json。"""
import json
import os
import shutil
import sys
import unittest
from pathlib import Path
from unittest import mock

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


class TestHttpCookiePriority(TempDir):
    def setUp(self):
        super().setUp()
        self.cfg = self.tmp / "config.json"
        self.local = self.tmp / "config.local.json"
        self.cfg.write_text(json.dumps({"cookie": "SESSDATA=base"}), "utf-8")
        self.biliup = self.write_biliup(
            [{"name": "SESSDATA", "value": "biliup"}])

    def _resolve(self, **kw):
        from emote_danmaku import http
        env = kw.pop("env", "")
        with mock.patch.dict(os.environ, {"BILIBILI_COOKIE": env}):
            return http.resolve_cookie(**kw)

    def test_local_wins_over_base_config(self):
        self.local.write_text(json.dumps({"cookie": "SESSDATA=local"}), "utf-8")
        got, src = self._resolve(config_path=self.cfg, biliup_path=self.biliup)
        self.assertEqual(got, "SESSDATA=local")
        self.assertEqual(src, "config.local.json")

    def test_env_wins_over_config_files(self):
        self.local.write_text(json.dumps({"cookie": "SESSDATA=local"}), "utf-8")
        got, src = self._resolve(config_path=self.cfg, biliup_path=self.biliup,
                                 env="SESSDATA=env")
        self.assertEqual(got, "SESSDATA=env")
        self.assertIn("环境变量", src)

    def test_explicit_wins_over_env(self):
        got, src = self._resolve(config_path=self.cfg, biliup_path=self.biliup,
                                 explicit="SESSDATA=cli", env="SESSDATA=env")
        self.assertEqual(got, "SESSDATA=cli")
        self.assertEqual(src, "命令行")

    def test_falls_back_to_base_config_then_biliup(self):
        got, src = self._resolve(config_path=self.cfg, biliup_path=self.biliup)
        self.assertEqual(got, "SESSDATA=base")
        self.assertEqual(src, "config.json")
        self.cfg.write_text(json.dumps({"cookie": ""}), "utf-8")
        got, src = self._resolve(config_path=self.cfg, biliup_path=self.biliup)
        self.assertIn("SESSDATA=biliup", got)
        self.assertEqual(src, "biliup cookies.json")

    def test_tls_default_verifies_and_opt_out(self):
        import ssl
        from emote_danmaku import http
        self.assertEqual(http.ssl_context().verify_mode, ssl.CERT_REQUIRED)
        self.assertEqual(http.ssl_context(True).verify_mode, ssl.CERT_NONE)

    def test_error_classification(self):
        from emote_danmaku import http
        self.assertEqual(http.classify_code(-101, "未登录"), "auth_required")
        self.assertEqual(http.classify_code(-412, "请求被拦截"), "risk_control")
        self.assertEqual(http.classify_code(21566, "投稿过于频繁"),
                         "rate_limited")
        self.assertEqual(http.classify_code(None, "EXIT_DEP: 缺少依赖"),
                         "dependency_missing")
        self.assertEqual(http.classify_code(None, "CERTIFICATE_VERIFY_FAILED"),
                         "ssl_error")
        self.assertEqual(http.classify_code(None, "operation timed out"),
                         "timeout")


class TestCliReadsConfigLocal(TempDir):
    def setUp(self):
        super().setUp()
        self.cfg = self.tmp / "config.json"
        self.cfg.write_text(json.dumps({"cookie": ""}), "utf-8")
        (self.tmp / "config.local.json").write_text(
            json.dumps({"cookie": "SESSDATA=local; bili_jct=j"}), "utf-8")

    def test_library_fetch_uses_local_cookie(self):
        from emote_danmaku import cli
        captured = {}

        def fake_fetch(self, room, **kw):
            captured["cookie"] = kw.get("cookie")
            return {"total": 0, "added": 0, "updated": 0, "failed": 0}

        with mock.patch.dict(os.environ, {"BILIBILI_COOKIE": ""}):
            with mock.patch.object(cli, "CONFIG_PATH", self.cfg):
                with mock.patch.object(cli.EmoteLibrary, "fetch_room_pack",
                                       fake_fetch):
                    rc = cli.main(["--library", str(self.tmp / "emotes"),
                                   "library", "fetch", "--room", "123"])
        self.assertEqual(rc, 0)
        self.assertEqual(captured["cookie"], "SESSDATA=local; bili_jct=j")

    def test_library_bem_uses_local_cookie_and_space_tokens(self):
        from emote_danmaku import bem as bem_mod
        from emote_danmaku import cli
        xml = self.tmp / "d.xml"
        xml.write_text(
            '<?xml version="1.0" encoding="utf-8"?><i>'
            '<d p="1,1,25,16777215,0,0,1,0" user="a">[示例 表情]</d></i>',
            "utf-8")
        captured = {}

        def fake_fetch(tokens, library, **kw):
            captured["tokens"] = list(tokens)
            captured["cookie"] = kw.get("cookie")
            return bem_mod.FetchResult()

        with mock.patch.dict(os.environ, {"BILIBILI_COOKIE": ""}):
            with mock.patch.object(cli, "CONFIG_PATH", self.cfg):
                with mock.patch.object(bem_mod, "fetch_missing", fake_fetch):
                    rc = cli.main(["--library", str(self.tmp / "emotes"),
                                   "library", "bem", str(xml)])
        self.assertEqual(rc, 0)
        self.assertEqual(captured["cookie"], "SESSDATA=local; bili_jct=j")
        self.assertIn("[示例 表情]", captured["tokens"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

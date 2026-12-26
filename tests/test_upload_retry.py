"""自动重试逻辑的测试。重点验证不会重复投稿。"""
import sys
import unittest
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from emote_danmaku import upload as U


class TestLooksSuccessful(unittest.TestCase):
    def test_bv_present_means_success(self):
        ok, bv = U._upload_looks_successful(
            "2026-12-13 16:30 INFO biliup: 投稿完成 BV1aYCyz6EYK")
        self.assertTrue(ok)
        self.assertEqual(bv, "BV1aYCyz6EYK")

    def test_submit_message_means_success(self):
        ok, bv = U._upload_looks_successful("APP接口投稿成功")
        self.assertTrue(ok)
        self.assertEqual(bv, "")

    def test_all_uploaded_means_success(self):
        ok, _ = U._upload_looks_successful("All files uploaded successfully")
        self.assertTrue(ok)

    def test_plain_error_is_not_success(self):
        ok, bv = U._upload_looks_successful(
            "Error: 读取上传文件状态失败 (os error 2)")
        self.assertFalse(ok)
        self.assertEqual(bv, "")

    def test_empty_output(self):
        ok, bv = U._upload_looks_successful("")
        self.assertFalse(ok)


class TestRetryOptions(unittest.TestCase):
    def test_defaults(self):
        o = U.UploadOptions.from_config({})
        self.assertEqual(o.retry, 3)
        self.assertEqual(o.retry_wait, 30.0)

    def test_can_disable(self):
        o = U.UploadOptions.from_config({"upload": {"retry": 0}})
        self.assertEqual(o.retry, 0)

    def test_custom_wait(self):
        o = U.UploadOptions.from_config({"upload": {"retryWait": 5}})
        self.assertEqual(o.retry_wait, 5.0)


class TestRetryLoop(unittest.TestCase):
    """用假的 _run_streaming 驱动重试循环。"""

    def setUp(self):
        import shutil
        self.tmp = ROOT / ".test-tmp" / f"retry_{id(self)}"
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.tmp.mkdir(parents=True, exist_ok=True)
        (self.tmp / "录制-1-20261213-100000-1-x_带表情.mp4").write_bytes(b"x")
        self.real_stream = U._run_streaming
        self.real_find_biliup = U.find_biliup
        self.real_find_cookies = U.find_cookies
        self.calls = []

    def tearDown(self):
        import shutil
        U._run_streaming = self.real_stream
        U.find_biliup = self.real_find_biliup
        U.find_cookies = self.real_find_cookies
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _setup(self, results):
        """results: [(退出码, 输出), ...] 依次返回。"""
        U.find_biliup = lambda *a, **k: Path("biliup.exe")
        U.find_cookies = lambda *a, **k: Path("cookies.json")

        def fake(cmd, log, total=0):
            i = len(self.calls)
            self.calls.append(i)
            return results[min(i, len(results) - 1)]
        U._run_streaming = fake

    def _run(self, retry=3, wait=0.0):
        cfg = {"upload": {"enabled": True, "retry": retry, "retryWait": wait,
                          "scheduleHour": None, "method": "biliup"}}
        return U.upload(self.tmp, cfg, force=True, log=lambda *_: None)

    def test_success_first_try(self):
        self._setup([(0, "APP接口投稿成功 BV1xx411c7mD")])
        res = self._run()
        self.assertEqual(res["status"], "uploaded")
        self.assertEqual(len(self.calls), 1)

    def test_retries_on_failure_then_succeeds(self):
        self._setup([(1, "Error: 500"),
                     (1, "Error: 500"),
                     (0, "APP接口投稿成功 BV1yy411c7mD")])
        res = self._run()
        self.assertEqual(res["status"], "uploaded")
        self.assertEqual(res["bvid"], "BV1yy411c7mD")
        self.assertEqual(len(self.calls), 3, "应该重试到第 3 次成功")

    def test_gives_up_after_max_retries(self):
        self._setup([(1, "Error: 500")])
        with self.assertRaises(U.UploadError) as ctx:
            self._run(retry=2)
        self.assertEqual(len(self.calls), 3, "1 次原始 + 2 次重试")
        self.assertIn("已尝试", str(ctx.exception))

    def test_no_retry_when_disabled(self):
        self._setup([(1, "Error: 500")])
        with self.assertRaises(U.UploadError):
            self._run(retry=0)
        self.assertEqual(len(self.calls), 1)

    def test_does_not_retry_if_already_submitted(self):
        """最关键：退出码非 0 但输出显示已投稿成功时，绝不能重试。"""
        self._setup([(1, "All files uploaded successfully BV1zz411c7mD")])
        res = self._run()
        self.assertEqual(len(self.calls), 1, "不能重复投稿")
        self.assertEqual(res["bvid"], "BV1zz411c7mD")

    def test_does_not_retry_when_submit_message_present(self):
        self._setup([(1, "APP接口投稿成功")])
        res = self._run()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(res["status"], "uploaded")

    def test_rate_limit_fails_fast(self):
        """投稿频率限制（21566）重试没用，必须立即停。"""
        msg = 'ResponseData { code: 21566, message: "投稿过于频繁" }'
        self._setup([(1, msg)])
        with self.assertRaises(U.UploadError) as ctx:
            self._run(retry=5)
        self.assertEqual(len(self.calls), 1, "不该重试")
        self.assertIn("21566", str(ctx.exception))

    def test_risk_control_fails_fast(self):
        self._setup([(1, "412 请求被拦截")])
        with self.assertRaises(U.UploadError):
            self._run(retry=5)
        self.assertEqual(len(self.calls), 1)

    def test_writes_marker_on_success(self):
        self._setup([(0, "APP接口投稿成功 BV1aa411c7mD")])
        self._run()
        m = U.read_marker(self.tmp)
        self.assertIsNotNone(m)
        self.assertEqual(m["bvid"], "BV1aa411c7mD")


if __name__ == "__main__":
    unittest.main(verbosity=2)

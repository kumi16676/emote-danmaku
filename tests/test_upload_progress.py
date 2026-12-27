"""上传实时输出的格式化测试。"""
import sys
import unittest
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from emote_danmaku import upload as U


class TestFormatLine(unittest.TestCase):
    def setUp(self):
        U._LAST_LINE_NAME = ""

    def fmt(self, line):
        return U._format_biliup_line(line)

    def test_user_line(self):
        out = self.fmt("2026-12-13 01:06:46  INFO biliup_cli::uploader: user: 示例用户")
        self.assertIn("[01:06]", out)
        self.assertIn("示例用户", out)

    def test_cover_uploaded(self):
        out = self.fmt("2026-12-13 01:06:47  INFO biliup_cli::uploader: "
                       "https://archive.biliimg.com/bfs/archive/x.jpg")
        self.assertIn("封面已上传", out)

    def test_concurrent_futures(self):
        out = self.fmt("2026-12-13 01:06:47  INFO biliup_cli::uploader: "
                       "number of concurrent futures: 6")
        self.assertIn("6 并发", out)

    def test_retry_translated(self):
        """500 重试要翻译成看得懂的话，并保留状态码。"""
        out = self.fmt("2026-12-13 01:10:24  INFO biliup: Retry attempt #1. "
                       "Sleeping 2.32 before the next attempt. "
                       "HTTP status server error (500 Internal Error)")
        self.assertIn("服务端异常", out)
        self.assertIn("重试", out)
        self.assertIn("[01:10]", out)
        self.assertIn("500", out)

    def test_retry_preserves_part_and_line(self):
        out = self.fmt(
            "2026-12-13 01:10:24  INFO biliup: Retry attempt #2. "
            "partNumber=7 line: bda2 HTTP status server error (502 Bad Gateway)")
        self.assertIn("502", out)
        self.assertIn("partNumber=7", out)
        self.assertIn("bda2", out)

    def test_error_preserves_timeout_and_context(self):
        out = self.fmt(
            "2026-12-13 01:10:24 ERROR biliup::uploader: "
            "error sending request for url (https://upos.example/upload): "
            "operation timed out partNumber=3 line: tx")
        self.assertIn("✗", out)
        self.assertIn("timed out", out)
        self.assertIn("partNumber=3", out)
        self.assertIn("tx", out)

    def test_probe_line_remembers_current_line(self):
        """探测行本身不刷屏，但要记住当前线路供后续错误行使用。"""
        self.assertIsNone(self.fmt(
            '2026-12-13 01:06:47  INFO biliup::uploader::line: '
            'Line { os: Upos, line: "bda2", '
            'probe_url: "//upos-cs-upcdnbda2.bilivideo.com/OK", cost: 12 }'))
        out = self.fmt("2026-12-13 01:10:24  WARN biliup: Retry attempt #1. "
                       "HTTP status server error (500 Internal Error)")
        self.assertIn("bda2", out)

    def test_checkpoint_messages(self):
        self.assertIn("无断点记录",
                      self.fmt("2026-12-13 01:06:47  INFO biliup_cli::uploader: "
                               "No checkpoint found, starting fresh upload"))
        self.assertIn("续传",
                      self.fmt("2026-12-13 01:06:47  INFO biliup_cli::uploader: "
                               "Found checkpoint with 3 uploaded files, resuming..."))

    def test_all_uploaded(self):
        out = self.fmt("2026-12-13 01:35:00  INFO biliup: "
                       "All files uploaded successfully, checkpoint saved")
        self.assertIn("✓", out)

    def test_checkpoint_save_failure_is_harmless(self):
        """断点保存失败不影响投稿，提示要说明这点。"""
        out = self.fmt('2026-12-13 01:29:00  INFO biliup: Failed to save checkpoint: '
                       '拒绝访问。 (os error 5) at path "C:/tmp/x"')
        self.assertIn("不影响本次投稿", out)

    def test_noise_filtered(self):
        """pre_upload / Line 这类长 JSON 不该刷屏。"""
        self.assertIsNone(self.fmt(
            '2026-12-13 01:06:47  INFO biliup::uploader::line: '
            'pre_upload: {"build":2140000,"size":12850882798}'))
        self.assertIsNone(self.fmt(
            '2026-12-13 01:06:47  INFO biliup_cli::uploader: '
            'Line { os: Upos, probe_url: "//x/OK", cost: 0 }'))

    def test_ansi_stripped(self):
        out = self.fmt("\x1b[1m2026-12-13 01:35:00  INFO biliup: All files uploaded\x1b[0m")
        self.assertNotIn("\x1b", out)

    def test_blank_returns_none(self):
        self.assertIsNone(self.fmt(""))
        self.assertIsNone(self.fmt("   \n"))

    def test_non_log_line_passed_through(self):
        out = self.fmt("Error: 读取上传文件状态失败")
        self.assertIn("读取上传文件状态失败", out)

    def test_long_line_truncated(self):
        out = self.fmt("x" * 500)
        self.assertLessEqual(len(out), 310)


class TestStreamingSignature(unittest.TestCase):
    def test_run_streaming_exists(self):
        self.assertTrue(callable(getattr(U, "_run_streaming", None)))

    def test_uses_utf8_encoding(self):
        """biliup 输出是 UTF-8，源码里必须显式指定，否则中文乱码。"""
        import inspect
        src = inspect.getsource(U._run_streaming)
        self.assertIn('encoding="utf-8"', src)


if __name__ == "__main__":
    unittest.main(verbosity=2)

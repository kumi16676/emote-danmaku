"""首帧封面 + 同天多文件取最早 的测试（不依赖 ffmpeg，必要时跳过）。"""
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from emote_danmaku import upload as U

HAS_FFMPEG = U._resolve_ffmpeg() is not None


class TempDir(unittest.TestCase):
    def setUp(self):
        self.tmp = ROOT / ".test-tmp" / f"cov_{self.__class__.__name__}_{id(self)}"
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.tmp.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestEarliestVideo(unittest.TestCase):
    def test_picks_earliest_timestamp(self):
        """同一天多个文件时，取文件名时间戳最早的。"""
        vs = [
            Path("录制-12345-20261211-231629-256-示例直播标题.flv"),
            Path("录制-12345-20261211-201146-842-示例标题二.flv"),
            Path("录制-12345-20261211-190000-100-示例直播标题.flv"),
        ]
        self.assertIn("190000", U.earliest_video(vs).name)

    def test_cross_day(self):
        vs = [Path("录制-1-20261212-010000-1-b.flv"),
              Path("录制-1-20261211-230000-1-a.flv")]
        self.assertIn("20261211", U.earliest_video(vs).name)

    def test_order_does_not_matter(self):
        a = Path("录制-1-20261211-090000-1-a.flv")
        b = Path("录制-1-20261211-100000-1-b.flv")
        self.assertEqual(U.earliest_video([a, b]), U.earliest_video([b, a]))

    def test_no_timestamp_falls_back(self):
        vs = [Path("bbb.flv"), Path("aaa.flv")]
        self.assertEqual(U.earliest_video(vs).name, "aaa.flv")

    def test_matched_recording_sorts_before_unmatched(self):
        vs = [Path("aaa.flv"),
              Path("录制-1-20261211-090000-1-a.flv")]
        self.assertEqual(U.earliest_video(vs).name,
                         "录制-1-20261211-090000-1-a.flv")

    def test_order_matches_part_index(self):
        vs = [
            Path("录制-1-20261212-100000-1-a_带表情_part02.mp4"),
            Path("录制-1-20261212-100000-1-a_带表情_part01.mp4"),
            Path("录制-1-20261212-090000-1-b_带表情.mp4"),
            Path("zzz.mp4"),
        ]
        self.assertEqual(U.earliest_video(vs), sorted(vs, key=U._part_index)[0])

    def test_part_index_key_shape(self):
        matched = Path("录制-1-20261212-200000-1-a_part02.mp4")
        self.assertEqual(U._part_index(matched),
                         (0, "20261212200000", 2, matched.name.lower()))
        unmatched = Path("a_part2.mp4")
        self.assertEqual(U._part_index(unmatched),
                         (1, "", 2, unmatched.name.lower()))

    def test_empty_raises(self):
        with self.assertRaises(U.UploadError):
            U.earliest_video([])


class TestFirstFrameCover(TempDir):
    def test_returns_none_without_ffmpeg(self):
        """ffmpeg 不可用时应安静返回 None，而不是抛异常。"""
        fake = self.tmp / "v.flv"
        fake.write_bytes(b"x")
        saved = U._resolve_ffmpeg
        U._resolve_ffmpeg = lambda explicit=None: None
        try:
            self.assertIsNone(U.first_frame_cover(fake))
        finally:
            U._resolve_ffmpeg = saved

    def test_reuses_existing_file(self):
        """已有 firstframe.jpg 时直接复用，不重新解码。"""
        video = self.tmp / "v.flv"
        video.write_bytes(b"x")
        cached = video.with_suffix(".firstframe.jpg")
        cached.write_bytes(b"already-here")
        # 即使 ffmpeg 不可用也应返回缓存
        saved = U._resolve_ffmpeg
        U._resolve_ffmpeg = lambda explicit=None: None
        try:
            got = U.first_frame_cover(video)
            self.assertEqual(got, cached)
        finally:
            U._resolve_ffmpeg = saved

    @unittest.skipUnless(HAS_FFMPEG, "需要 ffmpeg")
    def test_generates_16_9_cover(self):
        """真截一帧，验证输出是 1920x1080 的 JPEG。"""
        video = self.tmp / "clip.mp4"
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=10:duration=3",
             "-c:v", "libx264", "-preset", "ultrafast", str(video)],
            check=True, capture_output=True)
        cover = U.first_frame_cover(video)
        self.assertIsNotNone(cover)
        self.assertTrue(cover.is_file())
        self.assertGreater(cover.stat().st_size, 1000)
        from PIL import Image
        with Image.open(cover) as im:
            self.assertEqual(im.size, (1920, 1080))

    def test_failure_cleans_partial_file(self):
        """截帧失败时不留半成品文件。"""
        video = self.tmp / "bad.flv"
        video.write_bytes(b"not a video")
        cover = U.first_frame_cover(video)
        self.assertIsNone(cover)
        self.assertFalse(video.with_suffix(".firstframe.jpg").exists())


class TestCoverOption(unittest.TestCase):
    def test_default_is_firstframe(self):
        o = U.UploadOptions.from_config({})
        self.assertEqual(o.cover_source, "firstframe")
        self.assertEqual(o.cover_at, 1.0)

    def test_can_switch_to_file(self):
        o = U.UploadOptions.from_config({"upload": {"coverSource": "file"}})
        self.assertEqual(o.cover_source, "file")

    def test_cover_at_configurable(self):
        o = U.UploadOptions.from_config({"upload": {"coverAt": 5.5}})
        self.assertEqual(o.cover_at, 5.5)

    def test_cover_at_zero_preserved(self):
        o = U.UploadOptions.from_config({"upload": {"coverAt": 0}})
        self.assertEqual(o.cover_at, 0.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)

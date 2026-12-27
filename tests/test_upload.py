"""Unit tests for emote_danmaku.upload — offline, no biliup, no network."""
import json
import shutil
import sys
import unittest
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from emote_danmaku import upload as U


class TempDir(unittest.TestCase):
    def setUp(self):
        self.tmp = ROOT / ".test-tmp" / f"up_{self.__class__.__name__}_{id(self)}"
        if self.tmp.exists():
            shutil.rmtree(self.tmp, ignore_errors=True)
        self.tmp.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestSafeTitle(unittest.TestCase):
    def test_short_title_unchanged(self):
        self.assertEqual(U.safe_title("示例直播标题"), "示例直播标题")

    def test_truncated_to_75(self):
        got = U.safe_title("长" * 200)
        self.assertEqual(len(got), 75)
        self.assertTrue(got.endswith("..."))

    def test_counts_characters_not_bytes(self):
        """中文按字符算：75 个汉字应完整保留，而不是被砍到 25 个。"""
        got = U.safe_title("中" * 75)
        self.assertEqual(len(got), 75)
        self.assertFalse(got.endswith("..."))

    def test_newlines_removed(self):
        self.assertEqual(U.safe_title("a\nb\tc"), "a b c")

    def test_empty(self):
        self.assertEqual(U.safe_title(""), "")
        self.assertEqual(U.safe_title(None), "")


class TestCollectVideos(TempDir):
    def _touch(self, *names):
        for n in names:
            (self.tmp / n).write_bytes(b"x")

    def test_numeric_part_order(self):
        """part10 必须排在 part2 之后，否则 B 站上的 P 序会乱。"""
        self._touch("a_part1.mp4", "a_part2.mp4", "a_part10.mp4", "a_part3.mp4")
        names = [p.name for p in U.collect_videos(self.tmp)]
        self.assertEqual(names, ["a_part1.mp4", "a_part2.mp4",
                                 "a_part3.mp4", "a_part10.mp4"])

    def test_prefers_emote_outputs(self):
        self._touch("原始.flv", "录制-1-20261206-示例直播标题_带表情.mp4")
        got = U.collect_videos(self.tmp)
        self.assertEqual(len(got), 1)
        self.assertIn("带表情", got[0].name)

    def test_excludes_flv_when_no_marked_file(self):
        self._touch("a.mp4", "b.flv", "c.mkv")
        names = [p.name for p in U.collect_videos(self.tmp)]
        self.assertNotIn("b.flv", names)
        self.assertIn("a.mp4", names)
        self.assertIn("c.mkv", names)

    def test_pattern_filter(self):
        self._touch("a_带表情.mp4", "a_原版.mp4")
        got = U.collect_videos(self.tmp, pattern="*_带表情*")
        self.assertEqual([p.name for p in got], ["a_带表情.mp4"])

    def test_empty_folder(self):
        self.assertEqual(U.collect_videos(self.tmp), [])


class TestCover(TempDir):
    def test_finds_named_cover(self):
        (self.tmp / "cover.jpg").write_bytes(b"x")
        self.assertEqual(U.find_cover(self.tmp).name, "cover.jpg")

    def test_falls_back_to_any_image(self):
        (self.tmp / "随便.png").write_bytes(b"x")
        self.assertIsNotNone(U.find_cover(self.tmp))

    def test_none_when_no_image(self):
        self.assertIsNone(U.find_cover(self.tmp))

    def test_explicit_relative(self):
        (self.tmp / "my.png").write_bytes(b"x")
        self.assertEqual(U.find_cover(self.tmp, "my.png").name, "my.png")

    def test_emote_video_matches_original_cover(self):
        """_带表情.mp4 应命中录播姬按原文件名保存的 .cover.jpg。"""
        cover = self.tmp / "录制-1-20261212-100000-1-x.cover.jpg"
        cover.write_bytes(b"x")
        video = self.tmp / "录制-1-20261212-100000-1-x_带表情.mp4"
        video.write_bytes(b"x")
        self.assertEqual(U.find_cover(self.tmp, video=video), cover)

    def test_split_emote_video_matches_original_cover(self):
        cover = self.tmp / "录制-1-20261212-100000-1-x.cover.jpg"
        cover.write_bytes(b"x")
        video = self.tmp / "录制-1-20261212-100000-1-x_带表情_part02.mp4"
        video.write_bytes(b"x")
        self.assertEqual(U.find_cover(self.tmp, video=video), cover)


class TestBuildCommand(TempDir):
    def _opts(self, **kw):
        base = {"enabled": True, "line": "tx", "tid": 171, "tags": "直播",
                "source": "https://live.bilibili.com/1", "desc": "简介"}
        base.update(kw)
        return U.UploadOptions.from_config({"upload": base})

    def test_line_is_always_tx(self):
        """线路必须是 tx，不能是 auto/bda2 —— 这是避开限速的关键。"""
        cmd = U.build_command(Path("biliup.exe"), [self.tmp / "a.mp4"],
                              self._opts(), "t", None, None)
        self.assertIn("--line", cmd)
        self.assertEqual(cmd[cmd.index("--line") + 1], "tx")

    def test_copyright_and_reprint(self):
        cmd = U.build_command(Path("biliup.exe"), [self.tmp / "a.mp4"],
                              self._opts(), "t", None, None)
        self.assertEqual(cmd[cmd.index("--copyright") + 1], "1")
        self.assertEqual(cmd[cmd.index("--no-reprint") + 1], "0")

    def test_source_included(self):
        cmd = U.build_command(Path("biliup.exe"), [self.tmp / "a.mp4"],
                              self._opts(), "t", None, None)
        self.assertIn("--source", cmd)
        self.assertIn("https://live.bilibili.com/1", cmd)

    def test_watermark_off_by_default(self):
        """biliup 没有 --watermark，靠 extra-fields 关水印。"""
        opts = self._opts()
        self.assertEqual(opts.extra_fields["watermark"], {"state": 0})
        cmd = U.build_command(Path("biliup.exe"), [self.tmp / "a.mp4"],
                              opts, "t", None, None)
        payload = cmd[cmd.index("--extra-fields") + 1]
        self.assertIn("watermark", payload)
        self.assertEqual(json.loads(payload)["watermark"]["state"], 0)

    def test_cookie_before_subcommand(self):
        """-u 是全局参数，必须放在 upload 之前。"""
        cmd = U.build_command(Path("biliup.exe"), [self.tmp / "a.mp4"],
                              self._opts(), "t", None, Path("c.json"))
        self.assertLess(cmd.index("-u"), cmd.index("upload"))

    def test_all_videos_appended_in_order(self):
        vids = [self.tmp / f"p{i}.mp4" for i in (1, 2, 3)]
        cmd = U.build_command(Path("biliup.exe"), vids, self._opts(), "t", None, None)
        tail = cmd[-3:]
        self.assertEqual(tail, [str(v) for v in vids])

    def test_cover_only_when_present(self):
        cmd = U.build_command(Path("biliup.exe"), [self.tmp / "a.mp4"],
                              self._opts(), "t", None, None)
        self.assertNotIn("--cover", cmd)
        cmd2 = U.build_command(Path("biliup.exe"), [self.tmp / "a.mp4"],
                               self._opts(), "t", Path("c.jpg"), None)
        self.assertIn("--cover", cmd2)


class TestMarker(TempDir):
    def test_roundtrip(self):
        self.assertIsNone(U.read_marker(self.tmp))
        U.write_marker(self.tmp, {"bvid": "BV1xx", "parts": 2})
        m = U.read_marker(self.tmp)
        self.assertEqual(m["bvid"], "BV1xx")
        self.assertIn("finished_at", m)

    def test_corrupt_marker_does_not_crash(self):
        (self.tmp / U.DONE_MARKER).write_text("not json", encoding="utf-8")
        self.assertIn("corrupt", U.read_marker(self.tmp))

    def test_already_uploaded_is_skipped(self):
        """幂等：有标记就跳过，绝不重复投稿。"""
        (self.tmp / "a.mp4").write_bytes(b"x")
        U.write_marker(self.tmp, {"bvid": "BV1done"})
        res = U.upload(self.tmp, {"upload": {"enabled": True}},
                       log=lambda *_: None)
        self.assertEqual(res["status"], "skipped")

    def test_force_bypasses_marker(self):
        (self.tmp / "a.mp4").write_bytes(b"x")
        U.write_marker(self.tmp, {"bvid": "BV1done"})
        res = U.upload(self.tmp, {"upload": {"enabled": True}},
                       dry_run=True, force=True, log=lambda *_: None)
        self.assertEqual(res["status"], "dry_run")

    def test_write_marker_merges_old_files(self):
        """投完 Day 2 不能覆盖丢失 Day 1 的已投文件记录。"""
        U.write_marker(self.tmp, {"bvid": "BV1day1", "files": ["day1.mp4"]})
        U.write_marker(self.tmp, {"bvid": "BV1day2", "files": ["day2.mp4"]})
        m = U.read_marker(self.tmp)
        self.assertEqual(m["files"], ["day1.mp4", "day2.mp4"])
        self.assertEqual(m["bvid"], "BV1day2")

    def test_write_marker_merges_duplicates(self):
        U.write_marker(self.tmp, {"files": ["a.mp4", "b.mp4"]})
        U.write_marker(self.tmp, {"files": ["b.mp4", "c.mp4"]})
        self.assertEqual(U.read_marker(self.tmp)["files"],
                         ["a.mp4", "b.mp4", "c.mp4"])


class TestKeepVideo(TempDir):
    def _opts(self, value):
        return U.UploadOptions.from_config({"upload": {"keepVideo": value}})

    def test_parse_modes(self):
        self.assertEqual(self._opts("keep").keep_video, "keep")
        self.assertEqual(self._opts("move_done").keep_video, "move_done")
        self.assertEqual(self._opts("delete").keep_video, "delete")
        self.assertEqual(self._opts(True).keep_video, "keep")
        self.assertEqual(self._opts(False).keep_video, "delete")
        self.assertEqual(self._opts(None).keep_video, "keep")

    def test_keep_leaves_files(self):
        video = self.tmp / "a.mp4"
        video.write_bytes(b"x")
        U.finalize_uploaded_videos(self.tmp, [video], self._opts("keep"),
                                   log=lambda *_: None)
        self.assertTrue(video.is_file())

    def test_move_done_moves_file(self):
        video = self.tmp / "a.mp4"
        video.write_bytes(b"x")
        U.finalize_uploaded_videos(self.tmp, [video],
                                   self._opts("move_done"),
                                   log=lambda *_: None)
        self.assertFalse(video.exists())
        self.assertTrue((self.tmp / "done" / "a.mp4").is_file())

    def test_delete_removes_file(self):
        video = self.tmp / "a.mp4"
        video.write_bytes(b"x")
        U.finalize_uploaded_videos(self.tmp, [video], self._opts("delete"),
                                   log=lambda *_: None)
        self.assertFalse(video.exists())


class TestUploadGuards(TempDir):
    def test_empty_folder_raises(self):
        with self.assertRaises(U.UploadError):
            U.upload(self.tmp, {"upload": {"enabled": True}}, log=lambda *_: None)

    def test_missing_biliup_raises_helpfully(self):
        """找不到 biliup 时要给出可操作的提示。

        注意：find_biliup 在显式路径不存在时还会回退到 tools/biliup.exe，
        所以这里必须临时把「项目 tools 目录」也屏蔽掉，才能真正模拟缺失。
        """
        (self.tmp / "a.mp4").write_bytes(b"x")
        real_find = U.find_biliup

        def always_fail(explicit=None):
            raise U.UploadError(
                "找不到 biliup。请从 https://github.com/biliup/biliup/releases 下载")

        U.find_biliup = always_fail
        try:
            with self.assertRaises(U.UploadError) as ctx:
                U.upload(self.tmp, {"upload": {"enabled": True,
                                               "method": "biliup"}},
                         log=lambda *_: None)
            self.assertIn("biliup", str(ctx.exception))
        finally:
            U.find_biliup = real_find

    def test_disabled_returns_none(self):
        self.assertIsNone(U.upload_after_burn(self.tmp, {"upload": {"enabled": False}},
                                              log=lambda *_: None))


class TestOptions(unittest.TestCase):
    def test_defaults(self):
        o = U.UploadOptions.from_config({})
        self.assertFalse(o.enabled)
        self.assertEqual(o.line, "tx")
        self.assertEqual(o.tid, 171)

    def test_extra_fields_string_parsed(self):
        o = U.UploadOptions.from_config(
            {"upload": {"extraFields": '{"watermark": {"state": 0}}'}})
        self.assertEqual(o.extra_fields["watermark"], {"state": 0})

    def test_broken_extra_fields_falls_back(self):
        o = U.UploadOptions.from_config({"upload": {"extraFields": "{bad"}})
        self.assertEqual(o.extra_fields["watermark"], {"state": 0})


if __name__ == "__main__":
    unittest.main(verbosity=2)

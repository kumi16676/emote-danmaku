"""Tests for 标题模板 / 定时发布 / 并发数 —— 与参考脚本对齐的投稿配置。"""
import datetime
import sys
import unittest
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from emote_danmaku import upload as U

VIDEO = Path("D:/rec/录制-12345-20261211-231629-256-示例直播标题.flv")


class TestParseRecordingName(unittest.TestCase):
    def test_full_name(self):
        info = U.parse_recording_name(VIDEO)
        self.assertEqual(info["room"], "12345")
        self.assertEqual(info["date"], "2026-12-11")
        self.assertEqual(info["date_raw"], "20261211")
        self.assertEqual(info["time"], "231629")
        self.assertEqual(info["title"], "示例直播标题")

    def test_without_ms(self):
        p = Path("录制-123-20261206-示例直播标题.flv")
        info = U.parse_recording_name(p)
        self.assertEqual(info["date"], "2026-12-06")
        self.assertEqual(info["title"], "示例直播标题")

    def test_strips_emote_suffix(self):
        p = Path("录制-1-20261206-231629-256-示例直播标题_带表情_part2.mp4")
        info = U.parse_recording_name(p)
        self.assertEqual(info["title"], "示例直播标题")

    def test_unparsable_falls_back_to_stem(self):
        info = U.parse_recording_name(Path("随便一个名字.mp4"))
        self.assertEqual(info["date"], "")
        self.assertEqual(info["title"], "随便一个名字")


class TestRenderTitle(unittest.TestCase):
    TPL = "【录播-带弹幕】示例主播-{date}-{title}"

    def _render(self, template=None, video=VIDEO):
        info = U.parse_recording_name(video)
        return U.render_title(template or self.TPL, info, video.parent, [video])

    def test_matches_reference_format(self):
        """和参考脚本一样的格式：【录播-带弹幕】示例主播-2026-12-11-示例直播标题"""
        self.assertEqual(self._render(), "【录播-带弹幕】示例主播-2026-12-11-示例直播标题")

    def test_title_truncated_to_75(self):
        long_video = Path("录制-1-20261206-231629-256-" + "长" * 100 + ".flv")
        got = self._render(video=long_video)
        self.assertLessEqual(len(got), 75)
        self.assertTrue(got.endswith("..."))

    def test_unknown_placeholder_kept(self):
        got = self._render("A-{date}-{nope}-B")
        self.assertIn("{nope}", got)

    def test_empty_template_uses_video_name(self):
        info = U.parse_recording_name(VIDEO)
        got = U.render_title("", info, VIDEO.parent, [VIDEO])
        self.assertEqual(got, "示例直播标题")

    def test_room_and_folder_placeholders(self):
        info = U.parse_recording_name(VIDEO)
        got = U.render_title("{room}/{folder}", info, Path("D:/rec/某个目录"), [VIDEO])
        self.assertIn("12345", got)
        self.assertIn("某个目录", got)


class TestSchedule(unittest.TestCase):
    def test_next_day_10am(self):
        """录制日期 +1 天的上午 10 点。"""
        info = U.parse_recording_name(VIDEO)
        ts = U.schedule_timestamp(info, 10, 1)
        self.assertIsNotNone(ts)
        dt = datetime.datetime.fromtimestamp(ts)
        self.assertEqual((dt.year, dt.month, dt.day), (2026, 12, 12))
        self.assertEqual((dt.hour, dt.minute, dt.second), (10, 0, 0))

    def test_custom_days(self):
        info = U.parse_recording_name(VIDEO)
        ts = U.schedule_timestamp(info, 18, 3)
        dt = datetime.datetime.fromtimestamp(ts)
        self.assertEqual((dt.month, dt.day, dt.hour), (12, 14, 18))

    def test_midnight_hour(self):
        info = U.parse_recording_name(VIDEO)
        dt = datetime.datetime.fromtimestamp(U.schedule_timestamp(info, 0, 1))
        self.assertEqual(dt.hour, 0)

    def test_no_date_returns_none(self):
        self.assertIsNone(U.schedule_timestamp({"date_raw": ""}, 10, 1))
        self.assertIsNone(U.schedule_timestamp({"date_raw": "abc"}, 10, 1))

    def test_invalid_date_returns_none(self):
        self.assertIsNone(U.schedule_timestamp({"date_raw": "20261345"}, 10, 1))


class TestCommandWithSchedule(unittest.TestCase):
    def _opts(self, **kw):
        base = {
            "enabled": True, "line": "tx", "submit": "app", "tid": 130,
            "tags": "录播,直播回放,示例主播,示例主播,音乐",
            "source": "https://live.bilibili.com/12345",
            "desc": "第一行\n第二行",
            "titleTemplate": "【录播-带弹幕】示例主播-{date}-{title}",
            "scheduleHour": 10, "scheduleDays": 1, "limit": 6,
        }
        base.update(kw)
        return U.UploadOptions.from_config({"upload": base})

    def test_limit_and_dtime_present(self):
        cmd = U.build_command(Path("biliup.exe"), [VIDEO], self._opts(),
                              "t", None, None, dtime=1797040800)
        self.assertIn("--limit", cmd)
        self.assertEqual(cmd[cmd.index("--limit") + 1], "6")
        self.assertIn("--dtime", cmd)
        self.assertEqual(cmd[cmd.index("--dtime") + 1], "1797040800")

    def test_no_dtime_when_none(self):
        cmd = U.build_command(Path("biliup.exe"), [VIDEO], self._opts(),
                              "t", None, None, dtime=None)
        self.assertNotIn("--dtime", cmd)

    def test_tid_from_config(self):
        cmd = U.build_command(Path("biliup.exe"), [VIDEO], self._opts(),
                              "t", None, None)
        self.assertEqual(cmd[cmd.index("--tid") + 1], "130")

    def test_multiline_desc_preserved(self):
        cmd = U.build_command(Path("biliup.exe"), [VIDEO], self._opts(),
                              "t", None, None)
        desc = cmd[cmd.index("--desc") + 1]
        self.assertEqual(desc, "第一行\n第二行")

    def test_schedule_disabled_when_hour_missing(self):
        opts = self._opts(scheduleHour=None)
        self.assertIsNone(opts.schedule_hour)


class TestConfigDefaults(unittest.TestCase):
    def test_schedule_fields_parse(self):
        o = U.UploadOptions.from_config({"upload": {"scheduleHour": 10,
                                                    "scheduleDays": 2}})
        self.assertEqual(o.schedule_hour, 10)
        self.assertEqual(o.schedule_days, 2)

    def test_null_schedule_hour(self):
        o = U.UploadOptions.from_config({"upload": {"scheduleHour": None}})
        self.assertIsNone(o.schedule_hour)

    def test_limit_default(self):
        self.assertEqual(U.UploadOptions.from_config({}).limit, 6)

    def test_schedule_days_zero_preserved(self):
        o = U.UploadOptions.from_config({"upload": {"scheduleDays": 0}})
        self.assertEqual(o.schedule_days, 0)

    def test_cover_at_zero_preserved(self):
        o = U.UploadOptions.from_config({"upload": {"coverAt": 0}})
        self.assertEqual(o.cover_at, 0.0)


class TestDtimeValidation(unittest.TestCase):
    def test_expired_dtime_falls_back_with_warning(self):
        now = 1_800_000_000
        logs = []
        got = U.validate_dtime(now + 4 * 3600 + 300, now=now,
                               log=logs.append)
        self.assertIsNone(got)
        self.assertTrue(any("警告" in x for x in logs))

    def test_future_dtime_kept(self):
        now = 1_800_000_000
        target = now + 4 * 3600 + 301
        self.assertEqual(U.validate_dtime(target, now=now), target)

    def test_upload_dry_run_drops_expired_dtime(self):
        import shutil
        tmp = ROOT / ".test-tmp" / f"dtime_{id(self)}"
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True, exist_ok=True)
        try:
            (tmp / "录制-1-20200101-100000-1-x_带表情.mp4").write_bytes(b"x")
            logs = []
            res = U.upload(
                tmp,
                {"upload": {"enabled": True, "method": "biliup",
                            "scheduleHour": 10, "scheduleDays": 1},
                 "workspaceDir": str(tmp / "ws")},
                dry_run=True, force=True, log=logs.append)
            self.assertIsNone(res["dtime"])
            self.assertNotIn("--dtime", res["command"])
            self.assertTrue(any("定时发布时间过早" in x for x in logs))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)

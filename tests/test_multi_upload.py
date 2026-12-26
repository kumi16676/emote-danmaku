"""多文件 / 切分多 P / 同一天多段录制 的测试。

核心规则：
  同一天（按文件名里的日期）的所有录制算同一个稿件，
  按「录制开始时刻 → 切分 part 序号」升序排 P1、P2、P3。
"""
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
        self.tmp = ROOT / ".test-tmp" / f"daily_{self.__class__.__name__}_{id(self)}"
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.tmp.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def touch(self, *names):
        for n in names:
            (self.tmp / n).write_bytes(b"x")
        return U.collect_videos(self.tmp)


class TestDailyGrouping(TempDir):
    def test_same_day_same_key(self):
        """同一天不同时刻的录制，session_key 相同。"""
        a = Path("录制-12345-20261212-231629-256-示例直播标题_带表情.mp4")
        b = Path("录制-12345-20261212-200000-000-示例直播标题_带表情.mp4")
        self.assertEqual(U.session_key(a), U.session_key(b))

    def test_different_day_different_key(self):
        a = Path("录制-1-20261212-231629-1-a_带表情.mp4")
        b = Path("录制-1-20261213-100000-1-b_带表情.mp4")
        self.assertNotEqual(U.session_key(a), U.session_key(b))

    def test_parts_share_key_with_parent(self):
        a = Path("录制-1-20261212-231629-1-a_带表情.mp4")
        b = Path("录制-1-20261212-231629-1-a_带表情_part03.mp4")
        self.assertEqual(U.session_key(a), U.session_key(b))


class TestPartOrder(TempDir):
    def test_earlier_recording_is_p1(self):
        """同一天两段录制，开始时刻早的排 P1。"""
        v = self.touch("录制-1-20261212-231629-256-示例直播标题_带表情.mp4",
                       "录制-1-20261212-200000-000-示例直播标题_带表情.mp4")
        self.assertIn("200000", v[0].name)
        self.assertIn("231629", v[1].name)

    def test_recording_time_before_part_index(self):
        """先按录制时刻分组，再按 part 序号。"""
        v = self.touch(
            "录制-1-20261212-231629-256-x_带表情_part02.mp4",
            "录制-1-20261212-200000-000-x_带表情.mp4",
            "录制-1-20261212-231629-256-x_带表情_part01.mp4",
        )
        self.assertIn("200000", v[0].name)
        self.assertTrue(v[1].name.endswith("part01.mp4"))
        self.assertTrue(v[2].name.endswith("part02.mp4"))

    def test_three_sessions_with_parts(self):
        v = self.touch(
            "录制-1-20261212-100000-1-a_带表情_part02.mp4",
            "录制-1-20261212-100000-1-a_带表情_part01.mp4",
            "录制-1-20261212-200000-2-b_带表情.mp4",
            "录制-1-20261212-231629-3-c_带表情.mp4",
        )
        expect = ["100000-1-a_带表情_part01", "100000-1-a_带表情_part02",
                  "200000-2-b", "231629-3-c"]
        for i, key in enumerate(expect):
            self.assertIn(key, v[i].name, f"P{i + 1} 应为 {key}")

    def test_part_numeric_order_within_session(self):
        v = self.touch("录制-1-20261212-100000-1-x_带表情_part10.mp4",
                       "录制-1-20261212-100000-1-x_带表情_part2.mp4",
                       "录制-1-20261212-100000-1-x_带表情_part1.mp4")
        self.assertEqual([p.name.split("part")[-1] for p in v],
                         ["1.mp4", "2.mp4", "10.mp4"])


class TestSessionPick(TempDir):
    def test_one_day_keeps_all(self):
        """同一天的多段录制要全部保留，不能被筛掉。"""
        v = self.touch("录制-1-20261212-200000-1-a_带表情.mp4",
                       "录制-1-20261212-231629-2-b_带表情.mp4")
        picked = U.pick_session(v)
        self.assertEqual(len(picked), 2)

    def test_two_days_picks_earliest(self):
        v = self.touch("录制-1-20261213-100000-1-b_带表情.mp4",
                       "录制-1-20261212-231629-1-a_带表情.mp4")
        picked = U.pick_session(v)
        self.assertEqual(len(picked), 1)
        self.assertIn("20261212", picked[0].name)

    def test_hint_brings_whole_day(self):
        """拖入某一段，应带出同一天的全部录制。"""
        v = self.touch("录制-1-20261212-200000-1-a_带表情.mp4",
                       "录制-1-20261212-231629-2-b_带表情.mp4",
                       "录制-1-20261213-100000-3-c_带表情.mp4")
        hint = self.tmp / "录制-1-20261212-231629-2-b_带表情.mp4"
        picked = U.pick_session(v, hint=hint)
        self.assertEqual(len(picked), 2)
        self.assertTrue(all("20261212" in p.name for p in picked))

    def test_hint_other_day(self):
        v = self.touch("录制-1-20261212-200000-1-a_带表情.mp4",
                       "录制-1-20261213-100000-2-b_带表情.mp4")
        hint = self.tmp / "录制-1-20261213-100000-2-b_带表情.mp4"
        picked = U.pick_session(v, hint=hint)
        self.assertEqual(len(picked), 1)
        self.assertIn("20261213", picked[0].name)

    def test_group_by_session(self):
        v = self.touch("录制-1-20261212-100000-1-a_带表情_part01.mp4",
                       "录制-1-20261212-100000-1-a_带表情_part02.mp4",
                       "录制-1-20261212-200000-2-b_带表情.mp4",
                       "录制-1-20261213-100000-3-c_带表情.mp4")
        groups = U.group_by_session(v)
        self.assertEqual(len(groups), 2)
        self.assertEqual(sorted(len(x) for x in groups.values()), [1, 3])


class TestUploadUsesDay(TempDir):
    def test_same_day_all_uploaded(self):
        """upload() 同一天的多段应一次投成多 P。"""
        self.touch("录制-1-20261212-200000-1-a_带表情.mp4",
                   "录制-1-20261212-231629-2-b_带表情.mp4")
        res = U.upload(self.tmp, {"upload": {"enabled": True, "method": "biliup"}},
                       dry_run=True, force=True, log=lambda *_: None)
        self.assertEqual(len(res["videos"]), 2)

    def test_other_day_excluded(self):
        self.touch("录制-1-20261212-200000-1-a_带表情.mp4",
                   "录制-1-20261213-100000-2-b_带表情.mp4")
        res = U.upload(self.tmp, {"upload": {"enabled": True, "method": "biliup"}},
                       dry_run=True, force=True, log=lambda *_: None)
        vids = [Path(v).name for v in res["videos"]]
        self.assertEqual(len(vids), 1)
        self.assertIn("20261212", vids[0])


if __name__ == "__main__":
    unittest.main(verbosity=2)

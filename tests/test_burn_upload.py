"""「一键出片并投稿」场景：压制后投稿的 hint 与幂等行为。"""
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
        self.tmp = ROOT / ".test-tmp" / f"burn_{self.__class__.__name__}_{id(self)}"
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.tmp.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def touch(self, *names):
        out = []
        for n in names:
            p = self.tmp / n
            p.write_bytes(b"x")
            out.append(p)
        return out

    def run_upload(self, hint=None, force=True):
        return U.upload(self.tmp, {"upload": {"enabled": True,
                                              "method": "biliup"}},
                        dry_run=True, force=force, hint=hint,
                        log=lambda *_: None)


class TestBurnHint(TempDir):
    """压制完投稿必须投「刚压的那天」，而不是目录里最早那天。"""

    def test_hint_selects_just_burned_day(self):
        self.touch("录制-1-20261212-200000-1-a_带表情.mp4")
        just = self.touch("录制-1-20261213-100000-1-b_带表情.mp4")[0]
        res = self.run_upload(hint=just)
        vids = [Path(v).name for v in res["videos"]]
        self.assertEqual(len(vids), 1)
        self.assertIn("20261213", vids[0])

    def test_hint_keeps_whole_day_with_old_output(self):
        """同一天有旧产物 + 新压的 part 时，全部按序投。"""
        self.touch("录制-1-20261212-200000-1-a_带表情.mp4")
        self.touch("录制-1-20261213-100000-2-c_带表情.mp4")
        p1, p2 = self.touch(
            "录制-1-20261212-231629-2-b_带表情_part01.mp4",
            "录制-1-20261212-231629-2-b_带表情_part02.mp4")
        res = self.run_upload(hint=p1)
        vids = [Path(v).name for v in res["videos"]]
        self.assertEqual(len(vids), 3)
        self.assertIn("200000", vids[0])
        self.assertTrue(vids[1].endswith("part01.mp4"))
        self.assertTrue(vids[2].endswith("part02.mp4"))
        self.assertFalse(any("20261213" in v for v in vids))

    def test_no_hint_falls_back_to_earliest_day(self):
        self.touch("录制-1-20261213-100000-1-b_带表情.mp4",
                   "录制-1-20261212-200000-1-a_带表情.mp4")
        res = self.run_upload(hint=None)
        self.assertIn("20261212", Path(res["videos"][0]).name)


class TestIdempotencyByFile(TempDir):
    """幂等判断要按文件比对，新压出来的 part 不能被旧标记挡住。"""

    def test_new_part_not_blocked_by_old_marker(self):
        old = self.touch("录制-1-20261212-200000-1-a_带表情.mp4")[0]
        U.write_marker(self.tmp, {"bvid": "BV1OLD", "files": [old.name]})
        self.touch("录制-1-20261212-231629-2-b_带表情_part01.mp4",
                   "录制-1-20261212-231629-2-b_带表情_part02.mp4")
        res = self.run_upload(force=False)
        self.assertNotEqual(res["status"], "skipped")
        self.assertEqual(len(res["videos"]), 3)

    def test_all_done_skips(self):
        p = self.touch("录制-1-20261212-200000-1-a_带表情.mp4")[0]
        U.write_marker(self.tmp, {"bvid": "BV1DONE", "files": [p.name]})
        res = self.run_upload(force=False)
        self.assertEqual(res["status"], "skipped")

    def test_force_ignores_marker(self):
        p = self.touch("录制-1-20261212-200000-1-a_带表情.mp4")[0]
        U.write_marker(self.tmp, {"bvid": "BV1DONE", "files": [p.name]})
        res = self.run_upload(force=True)
        self.assertEqual(res["status"], "dry_run")

    def test_marker_without_files_field(self):
        """旧版标记没有 files 字段时，保守地认为全部投过。"""
        self.touch("录制-1-20261212-200000-1-a_带表情.mp4")
        U.write_marker(self.tmp, {"bvid": "BV1OLD"})
        res = self.run_upload(force=False)
        self.assertEqual(res["status"], "skipped")


class TestUploadAfterBurnSignature(TempDir):
    def test_accepts_hint(self):
        """upload_after_burn 必须接受 hint 参数（do_burn 会传）。"""
        import inspect
        sig = inspect.signature(U.upload_after_burn)
        self.assertIn("hint", sig.parameters)

    def test_disabled_returns_none(self):
        self.assertIsNone(U.upload_after_burn(
            self.tmp, {"upload": {"enabled": False}}, hint=None,
            log=lambda *_: None))


if __name__ == "__main__":
    unittest.main(verbosity=2)

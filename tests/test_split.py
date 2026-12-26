"""Unit tests for the 16GB submission-limit split feature (offline only)."""
import sys
import unittest
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import run_from_config as R


class TestSizeParsing(unittest.TestCase):
    def test_units(self):
        self.assertEqual(R.parse_size("16GB"), 16 * R.GB)
        self.assertEqual(R.parse_size("16G"), 16 * R.GB)
        self.assertEqual(R.parse_size("15000MB"), 15000 * R.MB)
        self.assertEqual(R.parse_size("2TB"), 2 * 1024 * R.GB)
        self.assertEqual(R.parse_size("1024"), 1024)
        self.assertEqual(R.parse_size(2048), 2048)

    def test_empty_and_bad(self):
        self.assertEqual(R.parse_size(""), 0)
        self.assertEqual(R.parse_size(None), 0)
        self.assertEqual(R.parse_size("abc"), 0)

    def test_format(self):
        self.assertEqual(R.format_size(R.GB), "1.00 GB")
        self.assertEqual(R.format_size(R.MB), "1.0 MB")


class TestSplitSettings(unittest.TestCase):
    def test_disabled_by_default(self):
        s = R.split_settings({})
        self.assertFalse(s["enabled"])
        self.assertEqual(s["mode"], "size")
        self.assertEqual(s["max_size"], 16 * R.GB)

    def test_margin_applied(self):
        s = R.split_settings({"split": {"enabled": True, "maxSize": "10GB",
                                        "safetyMargin": 0.9}})
        self.assertAlmostEqual(s["target_size"] / R.GB, 9.0, places=1)

    def test_bad_mode_falls_back_to_size(self):
        s = R.split_settings({"split": {"mode": "nonsense"}})
        self.assertEqual(s["mode"], "size")

    def test_duration_mode(self):
        s = R.split_settings({"split": {"enabled": True, "mode": "duration",
                                        "duration": 600}})
        self.assertEqual(s["mode"], "duration")
        self.assertEqual(s["duration"], 600)


class TestPlanSplit(unittest.TestCase):
    def _opts(self, **kw):
        base = {"enabled": True, "mode": "size", "max_size": 16 * R.GB,
                "target_size": 16 * R.GB, "duration": 1800,
                "probe_seconds": 30, "margin": 0.95}
        base.update(kw)
        return base

    def test_disabled_returns_empty(self):
        segs = R.plan_split({}, "ffmpeg", Path("x.mp4"), "hevc_nvenc",
                            7200, self._opts(enabled=False))
        self.assertEqual(segs, [])

    def test_duration_mode_splits_evenly(self):
        segs = R.plan_split({}, "ffmpeg", Path("x.mp4"), "hevc_nvenc",
                            3600, self._opts(mode="duration", duration=900))
        self.assertEqual(len(segs), 4)
        self.assertEqual([round(s[0]) for s in segs], [0, 900, 1800, 2700])
        self.assertTrue(all(abs(s[1] - 900) < 1e-6 for s in segs))

    def test_duration_mode_covers_tail(self):
        segs = R.plan_split({}, "ffmpeg", Path("x.mp4"), "hevc_nvenc",
                            1000, self._opts(mode="duration", duration=400))
        self.assertEqual(len(segs), 3)
        self.assertAlmostEqual(sum(s[1] for s in segs), 1000, places=3)

    def test_zero_duration_is_skipped(self):
        self.assertEqual(
            R.plan_split({}, "ffmpeg", Path("x.mp4"), "hevc_nvenc", 0,
                         self._opts()), [])


class TestAssShift(unittest.TestCase):
    def test_shift_moves_timestamps_and_drops_old_events(self):
        src = Path(self._tmp() / "in.ass")
        src.write_text(
            "[Events]\n"
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:00:05.00,0:00:10.00,R2L,,0,0,0,,early\n"
            "Dialogue: 0,0:01:00.00,0:01:10.00,R2L,,0,0,0,,middle\n"
            "Dialogue: 0,0:02:00.00,0:02:10.00,R2L,,0,0,0,,late\n",
            encoding="utf-8-sig")
        out = Path(self._tmp() / "out.ass")
        R.shifted_ass(src, 60.0, out)
        text = out.read_text(encoding="utf-8-sig")
        self.assertNotIn("early", text, "完全落在本段之前的事件应被丢弃")
        self.assertIn("middle", text)
        self.assertIn("0:00:00.00", text)
        self.assertIn("late", text)
        self.assertIn("0:01:00.00", text)

    def _tmp(self):
        d = ROOT / ".test-tmp" / f"ass_{id(self)}"
        d.mkdir(parents=True, exist_ok=True)
        return d


if __name__ == "__main__":
    unittest.main(verbosity=2)

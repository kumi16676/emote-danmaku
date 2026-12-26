"""Tests for gift/guard/sc timestamp shifting and negative-time filtering."""
import re
import sys
import unittest
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import run_from_config as R
import shift_xml as S

SAMPLE = """<?xml version="1.0" encoding="utf-8"?>
<i>
  <d p="10.500,1,25,16777215,1690000000000,0,1001,0" user="A">弹幕一</d>
  <gift ts="20.250" user="B" uid="2" giftname="灯牌" giftcount="1" />
  <sc ts="30.000" user="C" uid="3" price="50" time="120">SC内容</sc>
  <d p="70.000,1,25,16777215,1690000000060,0,1002,0" user="D">弹幕二</d>
</i>
"""


class TestGiftScShift(unittest.TestCase):
    def _ts(self, text, tag):
        return [float(x) for x in
                re.findall(rf'<{tag}\b[^>]*\bts="([-\d.]+)"', text)]

    def test_gift_and_sc_shift_with_danmaku(self):
        out, st = S.shift_xml(SAMPLE, 60)
        self.assertEqual(st["danmaku"], 2)
        self.assertEqual(st["ts_items"], 2)
        self.assertEqual([round(t, 3) for t in self._ts(out, "gift")], [80.25])
        self.assertEqual([round(t, 3) for t in self._ts(out, "sc")], [90.0])

    def test_backward_shift_clamps_gift(self):
        out, _ = S.shift_xml(SAMPLE, -25)
        self.assertEqual([round(t, 3) for t in self._ts(out, "gift")], [0.0])
        self.assertEqual([round(t, 3) for t in self._ts(out, "sc")], [5.0])

    def test_drop_negative_removes_gift(self):
        # 偏移 -25：弹幕一(10.5) 和 gift(20.25) 都变负，sc(30.0) 剩 5 秒
        out, st = S.shift_xml(SAMPLE, -25, drop_negative=True)
        self.assertEqual(st["dropped_negative"], 2)
        self.assertNotIn('giftname="灯牌"', out)
        self.assertIn("SC内容", out)

    def test_crop_applies_to_gift(self):
        out, _ = S.shift_xml(SAMPLE, 0, crop=(15.0, 40.0))
        self.assertEqual([round(t, 3) for t in self._ts(out, "gift")], [5.25])
        self.assertEqual([round(t, 3) for t in self._ts(out, "sc")], [15.0])
        self.assertNotIn("弹幕一", out)

    def test_selfclosing_gift_stays_valid(self):
        out, _ = S.shift_xml(SAMPLE, 5)
        self.assertIn("/>", out)
        import xml.etree.ElementTree as ET
        ET.fromstring(out)          # 必须仍是合法 XML

    def test_other_attrs_untouched(self):
        out, _ = S.shift_xml(SAMPLE, 60)
        self.assertIn('giftname="灯牌"', out)
        self.assertIn('price="50"', out)
        self.assertIn('time="120"', out)


class TestNegativeTimeModes(unittest.TestCase):
    """压制前把负时间戳条目剔掉（DanmakuFactory 会把它们夹到 0）。"""

    def test_drops_negative_danmaku_gift_sc(self):
        xml = ('<i>'
               '<d p="-5.0,1,25,0,0,0,1,0">负</d>'
               '<d p="0.5,1,25,0,0,0,2,0">正</d>'
               '<gift ts="-2.5" user="a" />'
               '<gift ts="30.0" user="b" />'
               '<sc ts="-1.0" user="c">x</sc>'
               '</i>')
        out, n = R.handle_negative_entries(xml)
        self.assertEqual(n, 3)
        self.assertNotIn("负</d>", out)
        self.assertIn("正</d>", out)
        self.assertNotIn('ts="-2.5"', out)
        self.assertIn('ts="30.0"', out)
        self.assertNotIn('ts="-1.0"', out)

    def test_zero_is_kept(self):
        xml = '<i><d p="0.000,1,25,0,0,0,1,0">零</d></i>'
        out, n = R.handle_negative_entries(xml)
        self.assertEqual(n, 0)
        self.assertIn("零", out)

    def test_output_stays_valid_xml(self):
        xml = ('<i><d p="-5.0,1,25,0,0,0,1,0">负</d>'
               '<d p="9.0,1,25,0,0,0,2,0">正</d></i>')
        out, n = R.handle_negative_entries(xml)
        import xml.etree.ElementTree as ET
        root = ET.fromstring(out)
        self.assertEqual(len(list(root.iter("d"))), 1)

    def test_clamp_mode_keeps_entries_at_zero(self):
        """negativeTime=clamp 时负时间归零，内容保留。"""
        xml = ('<i><d p="-5.0,1,25,0,0,0,1,0">负</d>'
               '<gift ts="-2.5" user="a" /></i>')
        out, n = R.handle_negative_entries(xml, "clamp")
        self.assertEqual(n, 2)
        self.assertIn("负", out)
        self.assertIn('p="0.000,', out)
        self.assertIn('ts="0.000"', out)

    def test_unknown_mode_falls_back_to_skip(self):
        xml = '<i><d p="-5.0,1,25,0,0,0,1,0">负</d></i>'
        out, n = R.handle_negative_entries(xml, "nonsense")
        self.assertEqual(n, 1)
        self.assertNotIn("负", out)

    def test_no_change_when_all_positive(self):
        xml = '<i><d p="1.0,1,25,0,0,0,1,0">a</d></i>'
        out, n = R.handle_negative_entries(xml)
        self.assertEqual(n, 0)
        self.assertEqual(out, xml)


class TestShiftedAssDropsNegative(unittest.TestCase):
    def test_events_before_zero_are_dropped_not_clamped(self):
        d = ROOT / ".test-tmp" / "assneg"
        d.mkdir(parents=True, exist_ok=True)
        src = d / "in.ass"
        src.write_text(
            "[Events]\n"
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:00:02.00,0:00:12.00,R2L,,0,0,0,,早\n"
            "Dialogue: 0,0:00:30.00,0:00:40.00,R2L,,0,0,0,,中\n"
            "Dialogue: 0,0:01:00.00,0:01:10.00,R2L,,0,0,0,,晚\n",
            encoding="utf-8-sig")
        out = d / "out.ass"
        stats = {}
        R.shifted_ass(src, 20.0, out, stats)
        text = out.read_text(encoding="utf-8-sig")
        self.assertNotIn("早", text, "起点为负的事件应被丢弃而不是夹到 0")
        self.assertIn("中", text)
        self.assertIn("晚", text)
        self.assertEqual(stats["dropped_negative"], 1)
        self.assertEqual(stats["kept"], 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)

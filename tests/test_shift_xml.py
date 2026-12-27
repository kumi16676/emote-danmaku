"""Unit tests for shift_xml.py — stdlib only, no network, no ffmpeg."""
import re
import sys
import unittest
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import shift_xml as S
from emote_danmaku import xmlfile as X

SAMPLE = """<?xml version="1.0" encoding="utf-8"?>
<i>
  <chatserver>chat.bilibili.com</chatserver>
  <d p="10.500,1,25,16777215,1690000000000,0,1001,0" user="A">弹幕一</d>
  <d p="70.250,1,25,16777215,1690000000060,0,1002,0" user="B">弹幕二</d>
  <d p="130.000,5,25,16777215,1690000000120,0,1003,0" user="C">弹幕三</d>
</i>
"""


class TestParseTime(unittest.TestCase):
    def test_plain_seconds(self):
        self.assertAlmostEqual(S.parse_time("90"), 90.0)
        self.assertAlmostEqual(S.parse_time("0"), 0.0)
        self.assertAlmostEqual(S.parse_time("12.5"), 12.5)

    def test_mm_ss(self):
        self.assertAlmostEqual(S.parse_time("1:30"), 90.0)
        self.assertAlmostEqual(S.parse_time("2:00"), 120.0)

    def test_hh_mm_ss(self):
        self.assertAlmostEqual(S.parse_time("0:01:30"), 90.0)
        self.assertAlmostEqual(S.parse_time("1:00:00"), 3600.0)
        self.assertAlmostEqual(S.parse_time("1:02:03.5"), 3723.5)

    def test_negative(self):
        self.assertAlmostEqual(S.parse_time("-90"), -90.0)
        self.assertAlmostEqual(S.parse_time("-0:05:00"), -300.0)

    def test_rejects_garbage(self):
        for bad in ("", "abc", "1:2:3:4"):
            with self.assertRaises(ValueError):
                S.parse_time(bad)


class TestShift(unittest.TestCase):
    def _times(self, text):
        out = []
        for m in S.ELEMENT_RE.finditer(text):
            pm = S.P_ATTR_RE.search(m.group("attrs") or "")
            if pm:
                out.append(float(pm.group("p").split(",")[0]))
        return out

    def test_forward_shift(self):
        out, st = S.shift_xml(SAMPLE, 60)
        self.assertEqual(st["shifted"], 3)
        self.assertEqual([round(t, 3) for t in self._times(out)],
                         [70.5, 130.25, 190.0])

    def test_backward_shift_clamps_at_zero(self):
        out, st = S.shift_xml(SAMPLE, -20)
        self.assertEqual([round(t, 3) for t in self._times(out)],
                         [0.0, 50.25, 110.0])

    def test_drop_negative(self):
        out, st = S.shift_xml(SAMPLE, -20, drop_negative=True)
        self.assertEqual(st["dropped_negative"], 1)
        self.assertEqual([round(t, 3) for t in self._times(out)],
                         [50.25, 110.0])
        self.assertNotIn("弹幕一", out)

    def test_crop_keeps_window_and_rebases(self):
        out, st = S.shift_xml(SAMPLE, 0, crop=(60.0, 140.0))
        self.assertEqual(st["dropped_crop"], 1)
        self.assertEqual([round(t, 3) for t in self._times(out)],
                         [10.25, 70.0])

    def test_crop_then_offset(self):
        out, _ = S.shift_xml(SAMPLE, 5, crop=(60.0, 140.0))
        self.assertEqual([round(t, 3) for t in self._times(out)],
                         [15.25, 75.0])

    def test_non_time_content_untouched(self):
        out, _ = S.shift_xml(SAMPLE, 30)
        strip = lambda t: re.sub(r'\bp="[^"]*"', 'p="X"', t)
        self.assertEqual(strip(out), strip(SAMPLE))

    def test_millisecond_stamp_follows(self):
        out, _ = S.shift_xml(SAMPLE, -10)
        el = S.ELEMENT_RE.search(out)
        first = S.P_ATTR_RE.search(el.group("attrs")).group("p").split(",")
        self.assertEqual(first[4], "1689999990000")

    def test_unparsable_time_left_alone(self):
        broken = '<i><d p="oops,1,25,0,0,0,1,0">x</d></i>'
        out, st = S.shift_xml(broken, 60)
        self.assertEqual(st["unparsed"], 1)
        self.assertIn('p="oops,1,25,0,0,0,1,0"', out)


class TestFormatTime(unittest.TestCase):
    def test_formats(self):
        self.assertEqual(S.format_time(90), "1:30")
        self.assertEqual(S.format_time(3661), "1:01:01")
        self.assertEqual(S.format_time(-90), "-1:30")


class TestSharedRegexes(unittest.TestCase):
    def test_shared_with_xmlfile(self):
        self.assertIs(S.INVALID_XML, X.INVALID_XML)
        self.assertIs(S.ELEMENT_RE, X.ELEMENT_RE)
        self.assertIs(S.P_ATTR_RE, X.P_ATTR_RE)
        self.assertIs(S.TS_ATTR_RE, X.TS_ATTR_RE)

    def test_is_bottom_only_mode_4(self):
        self.assertTrue(X.Danmaku(0, 4, 25, 0, "", "").is_bottom)
        self.assertFalse(X.Danmaku(0, 5, 25, 0, "", "").is_bottom)


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""视频/弹幕文件名时间戳不一致时的自动配对与偏移。"""
import re
import shutil
import sys
import unittest
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import run_from_config as R

VIDEO = "录制-12345-20260102-101112-345-示例直播标题.flv"
XML = "录制-12345-20260102-101106-488-示例直播标题.xml"

XML_BODY = (
    '<?xml version="1.0" encoding="utf-8"?>\n<i>\n'
    '<d p="10.000,1,25,16777215,1690000000000,0,1,0" user="A">一</d>\n'
    '<d p="30.000,1,25,16777215,1690000003000,0,2,0" user="B">二</d>\n'
    '</i>\n'
)


class TempDir(unittest.TestCase):
    def setUp(self):
        self.tmp = ROOT / ".test-tmp" / f"pair_{self.__class__.__name__}_{id(self)}"
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.tmp.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestParseStamp(unittest.TestCase):
    def test_parses_video_name(self):
        info = R.parse_record_stamp(Path(VIDEO))
        self.assertEqual(info["room"], "12345")
        self.assertEqual(info["date"], "20260102")
        self.assertEqual(info["time"], "101112")
        self.assertEqual(info["ms"], "345")
        self.assertEqual(info["title"], "示例直播标题")

    def test_seconds_include_ms(self):
        info = R.parse_record_stamp(Path(VIDEO))
        expected = 10 * 3600 + 11 * 60 + 12 + 0.345
        self.assertAlmostEqual(info["seconds"], expected, places=3)

    def test_non_matching_name(self):
        self.assertIsNone(R.parse_record_stamp(Path("随便.mp4")))


class TestMatching(TempDir):
    def _make(self, *names, xml_body=XML_BODY):
        for n in names:
            if n.endswith(".xml"):
                (self.tmp / n).write_text(xml_body, encoding="utf-8")
            else:
                (self.tmp / n).write_bytes(b"v")

    def test_exact_match_no_offset(self):
        self._make(VIDEO, VIDEO.replace(".flv", ".xml"))
        xml, delta = R.find_matching_xml(self.tmp / VIDEO)
        self.assertIsNotNone(xml)
        self.assertEqual(delta, 0.0)

    def test_timestamp_mismatch_computes_offset(self):
        """示例：视频 10:11:12.345，弹幕 10:11:06.488。"""
        self._make(VIDEO, XML)
        xml, delta = R.find_matching_xml(self.tmp / VIDEO)
        self.assertEqual(xml.name, XML)
        self.assertAlmostEqual(delta, 5.857, places=3)

    def test_same_day_picks_closest(self):
        """同一天多个 xml 时选时间戳最接近的。"""
        self._make(VIDEO,
                   "录制-12345-20260102-090000-000-示例直播标题.xml",
                   XML)
        xml, delta = R.find_matching_xml(self.tmp / VIDEO)
        self.assertEqual(xml.name, XML)
        self.assertAlmostEqual(delta, 5.857, places=3)

    def test_exact_match_wins_when_both_exist(self):
        """同名 xml 也在时，差值为 0，自然胜出。"""
        self._make(VIDEO, XML, VIDEO.replace(".flv", ".xml"))
        xml, delta = R.find_matching_xml(self.tmp / VIDEO)
        self.assertEqual(xml.name, VIDEO.replace(".flv", ".xml"))
        self.assertEqual(delta, 0.0)

    def test_different_title_not_paired(self):
        """标题不同说明是别的场次，不能配。"""
        self._make(VIDEO, "录制-12345-20260102-101106-488-别的标题.xml")
        xml, _ = R.find_matching_xml(self.tmp / VIDEO)
        self.assertIsNone(xml)

    def test_different_date_not_paired(self):
        self._make(VIDEO, "录制-12345-20260101-101106-488-示例直播标题.xml")
        xml, _ = R.find_matching_xml(self.tmp / VIDEO)
        self.assertIsNone(xml)

    def test_picks_closest_when_multiple(self):
        self._make(VIDEO,
                   "录制-12345-20260102-090000-000-示例直播标题.xml",
                   XML)
        xml, delta = R.find_matching_xml(self.tmp / VIDEO)
        self.assertEqual(xml.name, XML)
        self.assertAlmostEqual(delta, 5.857, places=3)


class TestPrepareXml(TempDir):
    def test_shifted_file_created(self):
        (self.tmp / VIDEO).write_bytes(b"v")
        (self.tmp / XML).write_text(XML_BODY, encoding="utf-8")
        out = R.prepare_xml(self.tmp / VIDEO, log=lambda *_: None)
        self.assertTrue(out.is_file())
        self.assertTrue(out.name.endswith(".aligned.xml"))

        ts = [float(m) for m in
              re.findall(r'p="([\d.]+),', out.read_text(encoding="utf-8-sig"))]
        self.assertAlmostEqual(ts[0], 15.857, places=3)
        self.assertAlmostEqual(ts[1], 35.857, places=3)

    def test_original_not_modified(self):
        (self.tmp / VIDEO).write_bytes(b"v")
        (self.tmp / XML).write_text(XML_BODY, encoding="utf-8")
        R.prepare_xml(self.tmp / VIDEO, log=lambda *_: None)
        # 原 xml 的弹幕时间不该变
        ts = [float(m) for m in
              re.findall(r'p="([\d.]+),', (self.tmp / XML).read_text(encoding="utf-8"))]
        self.assertEqual(ts, [10.0, 30.0])

    def test_exact_match_returns_original(self):
        (self.tmp / VIDEO).write_bytes(b"v")
        (self.tmp / VIDEO.replace(".flv", ".xml")).write_text(
            XML_BODY, encoding="utf-8")
        out = R.prepare_xml(self.tmp / VIDEO, log=lambda *_: None)
        self.assertFalse(out.name.endswith(".aligned.xml"))

    def test_missing_xml_raises(self):
        (self.tmp / VIDEO).write_bytes(b"v")
        with self.assertRaises(SystemExit):
            R.prepare_xml(self.tmp / VIDEO, log=lambda *_: None)


if __name__ == "__main__":
    unittest.main(verbosity=2)

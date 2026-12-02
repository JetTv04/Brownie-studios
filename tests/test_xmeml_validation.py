import tempfile
import unittest
from pathlib import Path
from xml.dom import minidom
import ordenar
from premiere_tools.timeline import build_summary_xml


class XmemlValidationTests(unittest.TestCase):
    def test_generated_xmeml_passes_preflight_validation(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "video #1.mp4"
            src.write_bytes(b"video")
            out = root / "sequence.xml"
            probe = lambda p: {"fps_num": 30000, "fps_den": 1001, "duration": 60,
                               "width": 1920, "height": 1080, "has_video": True, "has_audio": True}
            build_summary_xml([{"source": src, "start": 1, "end": 8}], out, probe)
            self.assertEqual(ordenar.validate_xmeml(out), [])

    def test_validator_reports_bad_clip_frame_range(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "video.mp4"
            src.write_bytes(b"video")
            out = root / "sequence.xml"
            probe = lambda p: {"fps_num": 25, "fps_den": 1, "duration": 60,
                               "width": 1280, "height": 720, "has_video": True, "has_audio": True}
            build_summary_xml([{"source": src, "start": 0, "end": 5}], out, probe)
            dom = minidom.parse(str(out))
            dom.getElementsByTagName("out")[0].firstChild.nodeValue = "-1"
            out.write_bytes(dom.toxml(encoding="utf-8"))
            self.assertTrue(any("Rango inválido" in x for x in ordenar.validate_xmeml(out)))


if __name__ == "__main__":
    unittest.main()

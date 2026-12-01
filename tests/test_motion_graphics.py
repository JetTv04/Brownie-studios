import tempfile, unittest
from pathlib import Path
from xml.dom import minidom
from premiere_tools.motion_graphics import build_motion_graphics_xml

class MotionGraphicsTests(unittest.TestCase):
    def test_standalone_sequence_has_text_generators(self):
        with tempfile.TemporaryDirectory() as td:
            out=Path(td)/"graphics.xml"
            build_motion_graphics_xml([{"text":"Hola Premiere", "start":0, "duration":4}], out)
            dom=minidom.parse(str(out))
            self.assertEqual(len(dom.getElementsByTagName("generatoritem")),1)
            self.assertEqual(dom.getElementsByTagName("pathurl").length,0)
            self.assertGreater(dom.getElementsByTagName("keyframe").length,0)

if __name__ == "__main__": unittest.main()

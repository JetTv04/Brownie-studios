import tempfile
import unittest
from pathlib import Path
from xml.dom import minidom
from premiere_tools.timeline import build_summary_xml


class TimelineTests(unittest.TestCase):
    def test_builds_single_sequence_with_consecutive_multisource_clips(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            a = root / "a.mp4"; b = root / "b.mp4"
            a.write_bytes(b"a"); b.write_bytes(b"b")
            def probe(path):
                return {"fps_num": 30, "fps_den": 1, "duration": 120,
                        "width": 1920, "height": 1080, "has_audio": path.name == "a.mp4"}
            out = root / "summary.xml"
            build_summary_xml([
                {"source": a, "start": 10, "end": 20},
                {"source": b, "start": 30, "end": 40},
            ], out, probe)
            dom = minidom.parse(str(out))
            tracks = dom.getElementsByTagName("track")
            self.assertEqual(len(tracks), 2)
            self.assertEqual(len(tracks[0].getElementsByTagName("clipitem")), 2)
            self.assertEqual(len(tracks[1].getElementsByTagName("clipitem")), 1)
            clips = tracks[0].getElementsByTagName("clipitem")
            self.assertEqual(clips[0].getElementsByTagName("start")[0].firstChild.nodeValue, "0")
            self.assertEqual(clips[1].getElementsByTagName("start")[0].firstChild.nodeValue, "300")


    def test_reuses_source_file_id_and_escapes_uri(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "vídeo con espacios #1.mp4"
            source.write_bytes(b"video")
            def probe(path):
                return {"fps_num": 30, "fps_den": 1, "duration": 120,
                        "width": 1920, "height": 1080, "has_audio": True, "has_video": True}
            out = root / "summary.xml"
            build_summary_xml([{"source": source, "start": 0, "end": 5},
                               {"source": source, "start": 10, "end": 15}], out, probe)
            dom = minidom.parse(str(out))
            files = dom.getElementsByTagName("file")
            definitions = [f for f in files if f.getElementsByTagName("pathurl")]
            self.assertEqual(len(definitions), 1)
            self.assertEqual(len({f.getAttribute("id") for f in files}), 1)
            uri = definitions[0].getElementsByTagName("pathurl")[0].firstChild.nodeValue
            self.assertIn("%20", uri)
            self.assertIn("%23", uri)

    def test_missing_source_fails_before_xml_write(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            out = root / "missing.xml"
            with self.assertRaises(FileNotFoundError):
                build_summary_xml([{"source": root / "no.mp4", "start": 0, "end": 3}], out,
                                  lambda p: {})
            self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()

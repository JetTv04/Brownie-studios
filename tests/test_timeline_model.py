import tempfile
import unittest
from pathlib import Path
from premiere_tools.timeline import build_timeline_model, build_summary_xml, atomic_write


class TimelineModelTests(unittest.TestCase):
    def test_mixed_source_fps_uses_seconds_not_equal_frame_counts(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td) / "base25.mp4"
            src = Path(td) / "clip30.mp4"
            base.write_bytes(b"fake"); src.write_bytes(b"fake")
            def probe(path):
                fps = 25 if path.name == "base25.mp4" else 30
                return {"fps_num": fps, "fps_den": 1, "duration": 30,
                        "width": 1280, "height": 720, "has_video": True, "has_audio": True}
            model = build_timeline_model([{"source": base, "start": 0, "end": 1},
                                          {"source": src, "start": 2, "end": 7}], probe)
            self.assertEqual(model.video_tracks[0].clips[1].source_range.duration, 150)
            self.assertEqual(model.video_tracks[0].clips[1].timeline_range.duration, 125)
            self.assertEqual(model.validate(), [])

    def test_fractional_fps_rounding_in_multisource_summary_is_tolerated(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td) / "base23976.mp4"
            src = Path(td) / "clip2997.mp4"
            base.write_bytes(b"fake"); src.write_bytes(b"fake")
            def probe(path):
                num, den = (24000, 1001) if path.name == "base23976.mp4" else (30000, 1001)
                return {"fps_num": num, "fps_den": den, "duration": 60.0,
                        "width": 1920, "height": 1080, "has_video": True, "has_audio": True}
            # Los extremos se redondean en dos timebases diferentes. La
            # diferencia sub-frame no debe abortar un resumen multipista.
            model = build_timeline_model([
                {"source": base, "start": 0.013, "end": 7.987},
                {"source": src, "start": 11.017, "end": 18.991}], probe)
            self.assertEqual(model.validate(), [])
            self.assertEqual(len(model.video_tracks[0].clips), 2)
            self.assertGreater(model.video_tracks[0].clips[1].source_info["fps_den"], 1)

    def test_rejects_invalid_motion_keyframe_and_transition(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "clip.mp4"
            src.write_bytes(b"fake")
            probe = lambda p: {"fps_num": 25, "fps_den": 1, "duration": 30,
                               "width": 1280, "height": 720, "has_video": True, "has_audio": True}
            with self.assertRaises(ValueError):
                build_timeline_model([{"source": src, "start": 0, "end": 2,
                                       "motion": [{"when": 100, "scale": 1.2}],
                                       "transitions": [{"duration": 60}]}], probe)

    def test_serializes_motion_and_transition_from_internal_model(self):
        from xml.dom import minidom
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "clip.mp4"
            src.write_bytes(b"fake")
            probe = lambda p: {"fps_num": 25, "fps_den": 1, "duration": 30,
                               "width": 1280, "height": 720, "has_video": True, "has_audio": True}
            out = Path(td) / "motion.xml"
            build_summary_xml([{"source": src, "start": 0, "end": 4,
                                "motion": [{"when": 0, "scale": 1.0, "shift": (0, 0)},
                                           {"when": 50, "scale": 1.1, "shift": (0.1, -0.1)}],
                                "transitions": [{"duration": 10, "alignment": "start-black"}]}],
                              out, probe)
            dom = minidom.parse(str(out))
            self.assertGreater(dom.getElementsByTagName("keyframe").length, 0)
            self.assertEqual(dom.getElementsByTagName("transitionitem").length, 1)

    def test_atomic_write_keeps_backup(self):
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "settings.json"
            target.write_text('{"v":1}', encoding="utf-8")
            atomic_write(target, b'{"v":2}')
            self.assertEqual(target.read_text(encoding="utf-8"), '{"v":2}')
            self.assertEqual(Path(str(target) + ".bak").read_text(encoding="utf-8"), '{"v":1}')


if __name__ == "__main__":
    unittest.main()

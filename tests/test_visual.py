import unittest
from premiere_tools.visual import analyze_visual, visual_bins, select_scene_cut_points


class VisualTests(unittest.TestCase):
    def test_missing_video_falls_back_without_crashing(self):
        result = analyze_visual("not-a-real-video.mp4", 10)
        self.assertFalse(result["available"])
        activity, scenes = visual_bins(result, 10)
        self.assertEqual(len(activity), 10)
        self.assertEqual(sum(scenes), 0)

    def test_scene_cuts_snap_to_phrase_boundaries_and_respect_spacing(self):
        words = [
            ("inicio", 0.0, 0.5), ("de", 0.6, 0.8), ("frase.", 1.0, 2.0),
            ("otra", 9.0, 9.8), ("idea.", 10.1, 10.8),
            ("siguiente", 21.0, 21.7), ("tema.", 22.1, 22.8),
        ]
        cuts = select_scene_cut_points([10.0, 11.0, 22.0], 0.0, 30.0, words,
                                       min_segment=4.0, min_spacing=7.0,
                                       snap_tolerance=1.25)
        self.assertEqual(len(cuts), 2)
        self.assertAlmostEqual(cuts[0], 9.8)
        self.assertAlmostEqual(cuts[1], 21.7)

    def test_scene_cuts_without_transcript_keep_clean_visual_fallback(self):
        cuts = select_scene_cut_points([2.0, 10.0, 11.0, 22.0], 0.0, 30.0,
                                       words=[], min_segment=4.0, min_spacing=7.0)
        self.assertEqual(cuts, [10.0, 22.0])


if __name__ == "__main__":
    unittest.main()

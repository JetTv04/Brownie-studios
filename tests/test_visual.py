import unittest
from premiere_tools.visual import analyze_visual, visual_bins


class VisualTests(unittest.TestCase):
    def test_missing_video_falls_back_without_crashing(self):
        result = analyze_visual("not-a-real-video.mp4", 10)
        self.assertFalse(result["available"])
        activity, scenes = visual_bins(result, 10)
        self.assertEqual(len(activity), 10)
        self.assertEqual(sum(scenes), 0)


if __name__ == "__main__":
    unittest.main()

import tempfile, unittest
from pathlib import Path
from premiere_tools.subtitles import parse_srt, clean_text, write_montage_srt

class SubtitleTests(unittest.TestCase):
    def test_parse_and_remap_has_real_newlines(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); source=root/"source.srt"
            source.write_text("1\n00:00:01,000 --> 00:00:02,000\nHola mundo\n\n", encoding="utf-8")
            out=root/"final.srt"
            write_montage_srt([{"source": root/"v.mp4", "start": 1.0, "end": 2.0}], out, lambda _: source)
            text=out.read_text(encoding="utf-8-sig")
            self.assertIn("\n00:00:00,000 --> 00:00:01,000\n", text)
            self.assertNotIn("\\n", text)

    def test_clean_filler_phrase(self):
        self.assertEqual(clean_text("Este es, eh, un ejemplo.", ["este", "eh"]), "es, un ejemplo.")

if __name__ == "__main__": unittest.main()

import tempfile, unittest
from pathlib import Path
from premiere_tools.cache import fingerprint, restore, store

class CacheTests(unittest.TestCase):
    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); src=root/'video.mp4'; src.write_bytes(b'video')
            srt=root/'a.srt'; srt.write_text('caption',encoding='utf-8')
            key=fingerprint(src, {'model':'small'})
            cache=root/'cache'; store(cache,key,srt)
            out=root/'b.srt'
            self.assertTrue(restore(cache,key,out))
            self.assertEqual(out.read_text(encoding='utf-8'),'caption')

if __name__ == '__main__': unittest.main()

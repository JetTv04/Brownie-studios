import unittest
from premiere_tools.config import validate_config

class ConfigTests(unittest.TestCase):
    def test_valid_minimal_shape_reports_missing_sections(self):
        errors = validate_config({"rutas": {"base_dir": "x"}})
        self.assertTrue(any("herramientas" in e for e in errors))

    def test_rejects_invalid_short_dimensions(self):
        cfg = {"rutas":{"base_dir":"x"},"herramientas":{"ffmpeg":"ffmpeg","ffprobe":"ffprobe"},
               "whisper":{"word_timestamps":True},"shorts":{"cantidad":0,"duracion":20,"ancho":1080,"alto":1920},
               "seguimiento":{},"estilos_subtitulos":{}}
        self.assertTrue(any("shorts.cantidad" in e for e in validate_config(cfg)))

if __name__ == '__main__': unittest.main()

import unittest
from premiere_tools.intro import detect_intro_end

class IntroTests(unittest.TestCase):
    def test_llm_end_is_snapped_to_word_end(self):
        data={"words":[{"t":"Hola", "s":0.0, "e":0.4}, {"t":"a", "s":0.5, "e":0.6},
                       {"t":"todos.", "s":0.7, "e":1.1}, {"t":"jugamos", "s":2.0, "e":2.6}]}
        result, reason=detect_intro_end(data, lambda *_a, **_k:'{"intro_end":1.0,"reason":"saludo"}',
                                        {"intro":{"activo":True,"max_analisis_seg":10}})
        self.assertAlmostEqual(result,1.1)

    def test_safe_fallback_keeps_intro_when_no_sentence_end(self):
        data={"words":[{"t":"Hola", "s":0.0, "e":0.4}, {"t":"chicos", "s":0.5, "e":0.9}]}
        result, reason=detect_intro_end(data, lambda *_a, **_k:None,
                                        {"intro":{"activo":True,"max_analisis_seg":10,"frases_saludo":["hola"]}})
        self.assertEqual(result,0.0)
        self.assertIn("conservada",reason)

if __name__ == '__main__': unittest.main()

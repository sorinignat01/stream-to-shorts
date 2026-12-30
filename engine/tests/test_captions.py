"""Sottotitoli una parola alla volta: parole intere, niente balbettii, parole lunghe sempre dentro CAP_MAXW, due colori.
Uso: .venv/bin/python -m unittest discover -s engine/tests"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import editor  # noqa: E402
import diarize  # noqa: E402


def W(w, s, e):
    return {"w": w, "s": s, "e": e}


class WordMerge(unittest.TestCase):
    def test_fragments_glued(self):
        ws = [W("io", 0, .2), W("sono", .2, .4), W("d", .4, .5), W("'ao", .5, .6), W("non", .7, .8), W("c", .8, .9),
              W("'era", .9, 1.0), W("short", 1.1, 1.3), W("-time,", 1.3, 1.5), W("ok", 1.6, 1.7), W("...", 1.7, 1.75)]
        out = editor.clean_caption_words(ws)
        self.assertEqual([w["w"] for w in out], ["io", "sono", "d'ao", "non", "c'era", "short-time,", "ok..."])
        self.assertEqual(out[2]["s"], .4)
        self.assertEqual(out[2]["e"], .6)

    def test_stutter_dropped(self):
        ws = [W("è", 3.34, 3.76), W("è", 3.76, 3.92), W("gradito", 3.92, 4.3), W("no", 4.56, 4.72), W("no", 4.72, 4.82),
              W("No,", 4.82, 4.94), W("no", 4.94, 5.06), W("io", 5.06, 5.18)]
        out = editor.clean_caption_words(ws)
        self.assertEqual([w["w"] for w in out], ["è", "gradito", "no,", "io"])
        self.assertAlmostEqual(out[0]["e"], 3.92)
        self.assertAlmostEqual(out[2]["e"], 5.06)   # il sopravvissuto copre tutte le ripetizioni

    def test_repeat_after_pause_kept(self):
        out = editor.clean_caption_words([W("run", 0, .3), W("run", 2.0, 2.3)])
        self.assertEqual(len(out), 2)

    def test_idempotent_and_no_mutation(self):
        ws = [W("d", 0, .1), W("'ao", .1, .2), W("yo", .3, .4), W("yo", .4, .5)]
        once = editor.clean_caption_words(ws)
        self.assertEqual(editor.clean_caption_words(once), once)
        self.assertEqual(ws[0]["w"], "d")


class AutoShrink(unittest.TestCase):
    def _ink_width(self, png):
        from PIL import Image
        a = Image.open(png).getchannel("A").point(lambda v: 255 if v > 200 else 0)   # ombra (alfa 160) esclusa
        box = a.getbbox()
        return box, a.size

    def test_long_words_fit(self):
        with tempfile.TemporaryDirectory() as d:
            for word in ("INCREDIBILMENTE", "PRECIPITEVOLISSIMEVOLMENTE", "MMMMMMMMMMMM", "OK"):
                for size in (editor.WORD_SIZE, int(editor.WORD_SIZE * 1.15)):
                    for sc in (1.0, 1.1, 1.25):
                        p = Path(d) / "w.png"
                        editor._draw_word(word, (255, 230, 0), p, size=size, scale=sc)
                        box, (cw, ch) = self._ink_width(p)
                        self.assertLessEqual(box[2] - box[0], editor.CAP_MAXW, (word, size, sc))
                        self.assertGreater(box[1], 0, (word, size, sc))           # non tagliata in alto
                        self.assertLess(box[3], ch, (word, size, sc))             # ne' in basso

    def test_short_word_keeps_full_size(self):
        from PIL import Image, ImageDraw
        d = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
        size, sw = editor._fit_word(d, "OK", editor.WORD_SIZE, editor.WORD_STROKE, editor.CAP_MAXW, 240)
        self.assertEqual((size, sw), (editor.WORD_SIZE, editor.WORD_STROKE))
        size, sw = editor._fit_word(d, "PRECIPITEVOLISSIMEVOLMENTE", editor.WORD_SIZE, editor.WORD_STROKE,
                                    editor.CAP_MAXW, 240)
        self.assertLess(size, editor.WORD_SIZE)
        self.assertLess(sw, editor.WORD_STROKE + 1)


class SpeakerColours(unittest.TestCase):
    def test_two_colours(self):
        y, c = editor._spk_color({"spk": 0}), editor._spk_color({"spk": 1})
        self.assertNotEqual(y, c)
        self.assertEqual(editor._spk_color({"spk": 2}), c)     # tutte le altre voci sono ciano, mai di nuovo giallo
        self.assertEqual(editor._spk_color({"spk": 0, "voice": True}), editor.VOICE_COLOR)

    def test_speech_runs_short(self):
        ws = [W(f"w{i}", i * 0.3, i * 0.3 + 0.3) for i in range(30)]     # 9 s di parole attaccate
        runs = editor.speech_runs(ws)
        self.assertTrue(all(ws[b - 1]["e"] - ws[a]["s"] <= 2.9 for a, b in runs))


class DiarizeLogic(unittest.TestCase):
    def setUp(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest("numpy mancante")
        self.np = np
        rng = np.random.default_rng(0)
        a, b = rng.normal(size=8), rng.normal(size=8)
        self.A, self.B = a / np.linalg.norm(a), b / np.linalg.norm(b)

    def test_pick_loud_over_dominant(self):
        st, how, _ = diarize.pick_streamer([self.A, self.B], [21.0, 17.0], [-23.1, -21.1])
        self.assertEqual((st, how), ({1}, "loud"))
        st, how, _ = diarize.pick_streamer([self.A, self.B], [21.0, 5.0], [-25.0, -20.0])   # troppo poco parlato
        self.assertEqual((st, how), ({0}, "dominant"))

    def test_pick_by_profile(self):
        st, how, _ = diarize.pick_streamer([self.A, self.B], [21.0, 5.0], [-25.0, -25.0], ref=list(self.B))
        self.assertEqual((st, how), ({1}, "ref"))

    def test_two_way_and_smoothing(self):
        e = [self.A, self.A, self.B, self.A, self.B, self.B]
        durs = [2.0, 2.0, 0.5, 2.0, 2.0, 2.0]
        segs = [(0, 2), (2.1, 4.1), (4.2, 4.7), (4.8, 6.8), (8, 10), (10.1, 12.1)]
        lab, _ = diarize.two_way(e, durs, segs, [0, 0, 1, 0, 1, 1], [self.A, self.B], {0})
        self.assertEqual(lab, [0, 0, 0, 0, 1, 1])     # il tratto corto isolato non fa saltare il colore

    def test_gate(self):
        self.assertIsNotNone(diarize.gate([0, 0, 1], [5.0, 5.0, 0.4], 0.6))           # altre voci quasi assenti
        self.assertIsNotNone(diarize.gate([0, 1], [5.0, 5.0], 0.9))                   # voci troppo simili
        self.assertIsNotNone(diarize.gate([0, 1] * 4, [2.0] * 8, 0.6))                # etichette instabili
        self.assertIsNone(diarize.gate([0, 0, 1, 1], [3.0, 3.0, 3.0, 3.0], 0.7))


if __name__ == "__main__":
    unittest.main()

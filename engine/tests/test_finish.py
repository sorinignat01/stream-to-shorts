"""Rifiniture del video finale: titolo in 2 righe, musica per mood, fascia dei sottotitoli del gioco, miniatura.
Uso: .venv/bin/python -m unittest discover -s engine/tests"""
import json
import random
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import editor  # noqa: E402
import sfx  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402


class TitleLayout(unittest.TestCase):
    def setUp(self):
        self.d = ImageDraw.Draw(Image.new("RGBA", (10, 10)))

    def check(self, title):
        size, font, lines = editor.title_layout(self.d, title)
        self.assertLessEqual(len(lines), 2, lines)
        self.assertEqual(" ".join(lines).split(), title.split())          # nessuna parola tagliata o persa
        for ln in lines:
            self.assertLessEqual(self.d.textlength(ln, font=font), editor.TITLE_MAXW)
        return size, lines

    def test_short_title_stays_big(self):
        size, lines = self.check("Freestyling in GTA 6 until THIS happens")
        self.assertGreaterEqual(size, 60)

    def test_eight_long_words(self):
        size, _ = self.check("Nessuno immaginava quest'inseguimento spettacolare dentro l'aeroporto")
        self.assertLess(size, 68)

    def test_absurd_length_never_cuts_words(self):
        t = "Incredibilmente nessuno immaginava quest'inseguimento spettacolare dentro l'aeroporto internazionale"
        size, font, lines = editor.title_layout(self.d, t)
        self.assertEqual(" ".join(lines).split(), t.split())             # mai parole tagliate
        self.assertLessEqual(len(lines), 2)

    def test_single_long_word_shrinks(self):
        self.check("SUPERCALIFRAGILISTICHESPIRALIDOSOOOO")

    def test_png_height(self):
        with tempfile.TemporaryDirectory() as td:
            h = editor.make_title_png("This GTA 6 yacht is unreal and nobody expected the ending", Path(td) / "t.png")
            self.assertLess(h, 260)                                       # 2 righe al massimo
            self.assertEqual(editor.make_title_png("  ", Path(td) / "e.png"), 2)


class MusicMood(unittest.TestCase):
    def test_every_mood_has_two_safe_tracks(self):
        music = [x for x in sfx.catalog() if x["cat"] == "music" and x.get("safe", True)]
        if not music:
            self.skipTest("catalogo musica vuoto")
        for m in sfx.MOODS:
            self.assertGreaterEqual(sum(m in sfx.moods_of(x) for x in music), 2, m)

    def test_pick_respects_mood_and_varies(self):
        if not any(x["cat"] == "music" for x in sfx.catalog()):
            self.skipTest("catalogo musica vuoto")
        ids = set()
        for seed in range(20):
            it = sfx.pick_item("music", random.Random(seed), mood="tense")
            self.assertIn("tense", sfx.moods_of(it))
            self.assertTrue(it.get("safe", True))
            ids.add(it["id"])
        self.assertGreater(len(ids), 1)                                  # a caso dentro al mood

    def test_legacy_mood_fallback(self):
        self.assertEqual(sfx.moods_of({"id": "music/nuova", "mood": "hype"}), ["epic", "funny"])

    def test_plan_mood(self):
        self.assertEqual(editor.plan_mood({"mood": "sad"}), "sad")
        self.assertEqual(editor.plan_mood({"mood": "boh", "sfx": [{"kind": "win"}, {"kind": "win"}, {"kind": "fail"}]}),
                         "epic")
        self.assertIsNone(editor.plan_mood({"sfx": []}))
        p = editor.sanitize_plan({"segments": [{"start": 0, "end": 5}], "mood": "weird"}, {"words": []}, 10)
        self.assertNotIn("mood", p)
        self.assertIn("mood", editor.PLAN_SCHEMA["properties"])
        self.assertNotIn("mood", editor.PLAN_SCHEMA["required"])


class GameSubBand(unittest.TestCase):
    def test_windows_need_two_samples_and_map_to_output(self):
        segs = [[10.0, 13.0], [20.0, 23.0]]
        times = [10.3, 10.9, 11.5, 12.1, 12.7, 20.3, 20.9, 21.5, 22.1, 22.7]
        on = [True, True, False, False, True, False, False, True, True, True]
        w = editor.sub_windows(on, times, segs, 0.6, pad=0.3, gap=0.5)
        # 10.3-10.9 -> uscita 0.3-0.9; 12.7 da solo non conta; 21.5-22.7 -> uscita 4.5-5.7
        self.assertEqual(w, [(0.0, 1.5), (3.9, 6.3)])
        self.assertEqual(editor.sub_windows(None, times, segs, 0.6), [])

    def test_band_rows(self):
        # sorgente 720p senza tagli, gioco alto 900: fascia ~0.745-0.975 dell'altezza
        y0, y1 = editor.sub_band_rows(720, 0, 720, 900)
        self.assertAlmostEqual(y0, 670, delta=4)
        self.assertAlmostEqual(y1, 878, delta=4)
        self.assertEqual(y0 % 2, 0)
        # taglio che esclude la fascia: niente copertura
        self.assertIsNone(editor.sub_band_rows(720, 0, 500, 900))


class Thumb(unittest.TestCase):
    def test_peak_sources(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "final.mp4"
            self.assertEqual(editor._thumb_peak({"funny_peak": 4.2, "zooms": [9]}, out), (4.2, "funny_peak"))
            self.assertEqual(editor._thumb_peak({"zooms": [9]}, out), (9.0, "zoom"))
            (Path(td) / "clip.json").write_text(json.dumps({"peak": 1048.0, "source_start": 1008.0}))
            self.assertEqual(editor._thumb_peak({"zooms": [9]}, out), (40.0, "clip.json"))
            (Path(td) / "clip.json").write_text(json.dumps({"peak": 1048.0, "parts_spec": []}))
            self.assertEqual(editor._thumb_peak({}, out), (None, None))

    def test_scores_prefer_sharp_and_lit(self):
        import numpy as np
        rng = np.random.default_rng(0)
        sharp = rng.integers(0, 255, (360, 640, 3), dtype=np.uint8)
        flat = np.full((360, 640, 3), 120, np.uint8)
        dark = (sharp // 12).astype(np.uint8)
        s = editor.thumb_scores([flat, sharp, dark])
        self.assertEqual(max(range(3), key=lambda i: s[i]), 1)

    def test_make_thumb_size(self):
        with tempfile.TemporaryDirectory() as td:
            Image.new("RGB", (editor.W, editor.H), (40, 60, 80)).save(Path(td) / "f.png")
            editor.make_thumb(Path(td) / "f.png", "Freestyling in GTA 6 until THIS happens", Path(td) / "final.jpg")
            self.assertEqual(Image.open(Path(td) / "final.jpg").size, (1080, 1920))


if __name__ == "__main__":
    unittest.main()

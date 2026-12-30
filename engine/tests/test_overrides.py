"""Ritocchi a mano dell'editor (overrides): tagli, parole e colori dei sottotitoli, riquadri webcam/gioco, rimontaggio
su file temporaneo. Uso: .venv/bin/python -m unittest discover -s engine/tests"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import editor  # noqa: E402
import engine  # noqa: E402


def W(w, s, e, spk=0):
    return {"w": w, "s": s, "e": e, "spk": spk}


class Segments(unittest.TestCase):
    def test_clamped_and_ordered_as_given(self):
        self.assertEqual(engine.clean_segments([[30, 50], [-1, 5]], duration=46), [[30.0, 46.0], [0.0, 5.0]])

    def test_overlap_and_short_rejected(self):
        with self.assertRaises(ValueError):
            engine.clean_segments([[0, 10], [9, 12]])
        with self.assertRaises(ValueError):
            engine.clean_segments([[3, 3.1]])
        with self.assertRaises(ValueError):
            engine.clean_segments([])

    def test_touching_ok(self):
        self.assertEqual(engine.clean_segments([[5, 8], [0, 5]]), [[5.0, 8.0], [0.0, 5.0]])

    def test_plan_copy_untouched(self):
        plan = {"segments": [[1, 2]], "title": "x"}
        p2 = engine.plan_with_overrides(plan, {"segments": [[3, 9]]}, 20)
        self.assertEqual(p2["segments"], [[3.0, 9.0]])
        self.assertEqual(plan["segments"], [[1, 2]])
        self.assertIs(engine.plan_with_overrides(plan, {}, 20)["segments"], plan["segments"])

    def test_reordered_map_time(self):
        # tratti scambiati: map_time segue l'ordine di visione
        segs = [[10, 15], [0, 5]]
        self.assertAlmostEqual(editor.map_time(12, segs), 2)
        self.assertAlmostEqual(editor.map_time(1, segs), 6)
        self.assertIsNone(editor.map_time(7, segs))

    def test_merge_none_clears(self):
        ov = engine.merge_overrides({"layout": "split", "segments": [[0, 1]], "style": "story"},
                                    {"segments": None, "layout": "face"})
        self.assertEqual(ov, {"layout": "face", "style": "story"})


class Captions(unittest.TestCase):
    words = [W("te", 0.0, 0.0), W("la", 0.0, 0.1), W("prendo", 0.1, 0.24, 1), W("ciao", 2.0, 2.3)]

    def test_text_keeps_timing(self):
        out = editor.apply_caption_edits(self.words, [{"s": 0.1, "from": "prendo", "w": "rendo"}])
        self.assertEqual([w["w"] for w in out], ["te", "la", "rendo", "ciao"])
        self.assertEqual((out[2]["s"], out[2]["e"], out[2]["spk"]), (0.1, 0.24, 1))
        self.assertEqual(self.words[2]["w"], "prendo")        # niente modifiche sull'originale

    def test_same_start_disambiguated(self):
        out = editor.apply_caption_edits(self.words, [{"s": 0.0, "from": "la", "i": 1, "w": "LA!"}])
        self.assertEqual([w["w"] for w in out][:2], ["te", "LA!"])
        out = editor.apply_caption_edits(self.words, [{"s": 0.0, "i": 0, "w": "TU"}])
        self.assertEqual([w["w"] for w in out][:2], ["TU", "la"])

    def test_speaker_flip_and_drop(self):
        out = editor.apply_caption_edits(self.words, [{"s": 2.0, "spk": 1}, {"s": 0.1, "w": ""}])
        self.assertEqual([w["w"] for w in out], ["te", "la", "ciao"])
        self.assertEqual(out[-1]["spk"], 1)
        self.assertEqual(editor._spk_color(out[-1]), editor.SPK_COLORS[1])

    def test_unknown_edit_ignored(self):
        out = editor.apply_caption_edits(self.words, [{"s": 9.0, "w": "x"}, {"w": "no s"}, "junk"])
        self.assertEqual([w["w"] for w in out], [w["w"] for w in self.words])

    def test_edits_reach_output_words(self):
        segs = [[0, 3]]
        out = editor.output_words(editor.apply_caption_edits(self.words, [{"s": 2.0, "w": "hey", "spk": 1}]), segs, [])
        self.assertEqual((out[-1]["w"], out[-1]["spk"], out[-1]["s"]), ("HEY", 1, 2.0))


class Boxes(unittest.TestCase):
    def test_fit_aspect_inside(self):
        x, y, w, h = editor.fit_box([1800, 1000, 400, 400], 1080 / 640, 1920, 1080)
        self.assertAlmostEqual(w / h, 1080 / 640, delta=0.03)
        self.assertLessEqual(x + w, 1920)
        self.assertLessEqual(y + h, 1080)
        self.assertEqual((x % 2, y % 2, w % 2, h % 2), (0, 0, 0, 0))

    def test_too_big_shrinks(self):
        x, y, w, h = editor.fit_box([0, 0, 1920, 1080], 1080 / 1920, 1920, 1080)
        self.assertLessEqual(h, 1080)
        self.assertAlmostEqual(w / h, 9 / 16, delta=0.02)

    def test_invalid(self):
        self.assertIsNone(editor.fit_box([0, 0, 4, 4], 1, 100, 100))
        self.assertIsNone(editor.fit_box(["a", 0, 10, 10], 1, 100, 100))

    def test_manual_layout(self):
        info = {"w": 1920, "h": 1080}
        self.assertIsNone(editor.manual_layout("split", "story", {}, info))
        self.assertIsNone(editor.manual_layout("full", "story", {"cam_box": [0, 0, 300, 200]}, info))
        lay, cam, cam_h = editor.manual_layout("split", "story", {"cam_box": [0, 0, 340, 200]}, info)
        self.assertEqual((lay, cam_h), ("split", editor.STACK_CAM_MAX["story"]))
        self.assertAlmostEqual(cam[2] / cam[3], 340 / 200, delta=0.03)      # Diviso: la webcam scelta resta intera
        lay, cam, cam_h = editor.manual_layout("split", "reaction", {"cam_box": [0, 0, 340, 340]}, info)
        self.assertEqual(cam_h, editor.STACK_CAM_MAX["reaction"])
        self.assertAlmostEqual(cam[2] / cam[3], 1.0, delta=0.03)
        self.assertIsNone(editor.manual_layout("face", "story", {"cam_box": [100, 0, 600, 1080]}, info))

    def test_game_crop(self):
        x, y, w, h = editor.manual_game_crop({"game_box": [200, 100, 1600, 900]}, 1280, 1920, 1080)
        self.assertAlmostEqual(w / h, 1080 / 1280, delta=0.02)
        self.assertIsNone(editor.manual_game_crop({}, 1280, 1920, 1080))
        x, y, w, h = editor.manual_game_crop({"game_box": [200, 100, 1600, 900]}, 468, 1920, 1080, out_w=832)
        self.assertAlmostEqual(w / h, 832 / 468, delta=0.02)


class Rerender(unittest.TestCase):
    """run_rerender con editor.render finto: overrides passati, file temporaneo che prende il posto di final.mp4."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = (Path(self.tmp.name) / "clips" / "c1").resolve()
        self.d.mkdir(parents=True)
        (self.d / "raw.mp4").write_bytes(b"raw")
        (self.d / "final.mp4").write_bytes(b"old")
        rec = {"id": "c1", "dir": str(self.d), "streamer": "pippo", "plan": {"title": "t", "segments": [[1, 5]]},
               "tx": {"words": [W("ciao", 2.0, 2.3)]}, "overrides": {"layout": "split"}}
        (self.d / "clip.json").write_text(json.dumps(rec))
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def fake_render(self, raw, plan, tx, cfg, out, **kw):
        self.calls.append((plan, kw["overrides"], Path(out)))
        Path(out).write_bytes(b"new")
        Path(out).with_suffix(".jpg").write_bytes(b"jpg")
        return {"file": str(out), "thumb": str(Path(out).with_suffix(".jpg")), "duration": 4.0, "layout": "split"}

    def run_rr(self, ov, render=None):
        with mock.patch.object(editor, "render", render or self.fake_render), \
             mock.patch.object(editor, "probe", lambda p: {"duration": 46.0, "w": 1920, "h": 1080}), \
             mock.patch.object(editor, "forget_cam") as fc, mock.patch.object(engine, "emit"):
            rec = engine.run_rerender(str(self.d), {}, self.tmp.name, overrides=json.dumps(ov))
        return rec, fc

    def test_swap_and_overrides(self):
        ov = {"segments": [[10, 20], [0, 4]], "captions": [{"s": 2.0, "w": "hey"}], "cam_box": [0, 0, 340, 200]}
        rec, fc = self.run_rr(ov)
        plan, rov, out = self.calls[0]
        self.assertEqual(out.name, "final.next.mp4")
        self.assertEqual(plan["segments"], [[10.0, 20.0], [0.0, 4.0]])
        self.assertEqual(rov["captions"], ov["captions"])
        self.assertEqual(rov["rng_seed"], str(self.d / "final.mp4"))      # stessa musica del file vero
        self.assertEqual((self.d / "final.mp4").read_bytes(), b"new")
        self.assertFalse((self.d / "final.next.mp4").exists())
        self.assertEqual(rec["file"], str(self.d / "final.mp4"))
        self.assertEqual(rec["thumb"], str(self.d / "final.jpg"))
        saved = json.loads((self.d / "clip.json").read_text())
        self.assertEqual(saved["plan"]["segments"], [[1, 5]])               # il piano originale resta
        self.assertEqual(saved["overrides"]["layout"], "split")
        self.assertIn("rng_seed", rov)
        self.assertNotIn("rng_seed", saved["overrides"])
        fc.assert_called_once()

    def test_failure_keeps_old_video(self):
        def boom(raw, plan, tx, cfg, out, **kw):
            Path(out).write_bytes(b"half")
            raise RuntimeError("ffmpeg ko")
        with self.assertRaises(RuntimeError):
            self.run_rr({"layout": "face"}, render=boom)
        self.assertEqual((self.d / "final.mp4").read_bytes(), b"old")
        self.assertFalse((self.d / "final.next.mp4").exists())
        self.assertEqual(json.loads((self.d / "clip.json").read_text())["overrides"], {"layout": "split"})

    def test_stale_temp_removed_and_bad_segments(self):
        (self.d / "final.next.mp4").write_bytes(b"stale")
        with self.assertRaises(ValueError):
            self.run_rr({"segments": [[0, 10], [5, 12]]})
        self.assertFalse((self.d / "final.next.mp4").exists())
        self.assertEqual((self.d / "final.mp4").read_bytes(), b"old")

    def test_editinfo_words_with_cache(self):
        (self.d / "raw.mp4.spk.json").write_text(json.dumps({"v": editor.SPK_VERSION, "segs": [[2.0, 2.3]], "labels": [1]}))
        with mock.patch.object(editor, "probe", lambda p: {"duration": 46.0, "w": 1920, "h": 1080, "fps": 60}), \
             mock.patch.object(engine, "emit"):
            info = engine.run_editinfo(str(self.d), self.tmp.name)
        self.assertTrue(info["editable"])
        self.assertEqual(info["words"], [{"i": 0, "s": 2.0, "e": 2.3, "w": "ciao", "spk": 1}])


if __name__ == "__main__":
    unittest.main()

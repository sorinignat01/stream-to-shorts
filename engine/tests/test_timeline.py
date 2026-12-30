"""Timeline del montaggio (editor.build_timeline e compagni): apertura sul momento, replay al rallentatore, fermo
immagine, sottotitoli ed effetti sul tempo del video finale. Niente ffmpeg: solo funzioni pure."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editor  # noqa: E402

SEGS = [[10.0, 14.0], [20.0, 30.0]]


def W(w, s, e):
    return {"w": w, "s": s, "e": e}


class OldPlans(unittest.TestCase):
    """Piani senza campi nuovi: tutto come prima."""

    def test_trivial_timeline(self):
        tl = editor.build_timeline({"segments": SEGS, "zooms": [12.0]}, SEGS, 60, 60)
        self.assertTrue(editor.tl_trivial(tl))
        self.assertEqual([(p["a"], p["b"]) for p in tl], [tuple(s) for s in SEGS])
        self.assertEqual(editor.tl_total(tl), 14.0)
        self.assertEqual(editor.tl_shots(tl), [(0.0, 4.0), (4.0, 14.0)])
        self.assertEqual(editor.tl_flat(tl), [(10.0, 14.0), (20.0, 30.0)])
        self.assertEqual(editor.tl_warp(tl, 6.5), 6.5)

    def test_map_time_pairs_unchanged(self):
        self.assertEqual(editor.map_time(12, SEGS), 2)
        self.assertEqual(editor.map_time(25, SEGS), 9)
        self.assertIsNone(editor.map_time(16, SEGS))
        self.assertIsNone(editor.map_time(None, SEGS))

    def test_video_graph_same_as_before(self):
        tl = editor.build_timeline({}, SEGS, 60, 60)
        f = editor.tl_video("0:v", tl, 0.5 / 60, 60, 1 / 60, "v", "vc")
        old = [f"[0:v]trim=start={max(0.0, a - 0.5 / 60):.6f}:end={b - 0.5 / 60:.6f},setpts=PTS-STARTPTS,fps=60[v{i}]"
               for i, (a, b) in enumerate(SEGS)] + ["[v0][v1]concat=n=2:v=1:a=0[vc]"]
        self.assertEqual(f, old)

    def test_single_segment_audio_same_as_before(self):
        tl = editor.build_timeline({}, [[1.0, 5.0]], 60, 60)
        self.assertEqual(editor.tl_audio("0:a", tl),
                         ["[0:a]atrim=start=1.000:end=5.000,asetpts=PTS-STARTPTS,aresample=48000,"
                          "aformat=channel_layouts=stereo[a0]"])

    def test_plain_zooms_stay_floats(self):
        z = editor.plan_zooms({"zooms": [12.0, 25.0, 50.0]}, SEGS)
        self.assertEqual(z, [2.0, 9.0])
        a = editor.zoom_filter([(0, 4), (4, 14)], z, (100, 100))
        self.assertIn("0.200*min(1,", a)          # punch-in di sempre (1.20)


class ColdOpen(unittest.TestCase):
    plan = {"cold_open": {"start": 25.0, "end": 26.2}}

    def setUp(self):
        self.tl = editor.build_timeline(self.plan, SEGS, 60, 60)

    def test_first_piece_and_total(self):
        self.assertEqual(self.tl[0]["kind"], "cold")
        self.assertAlmostEqual(self.tl[0]["dur"], 1.2)
        self.assertAlmostEqual(editor.tl_total(self.tl), 15.2)

    def test_map_time_main_vs_all(self):
        # effetti e zoom vanno sul momento vero (dopo l'apertura), i sottotitoli in entrambi
        self.assertAlmostEqual(editor.map_time(25.5, self.tl), 1.2 + 4 + 5.5)
        self.assertEqual([round(x, 3) for x in editor.map_times(25.5, self.tl)], [0.5, 10.7])
        self.assertAlmostEqual(editor.map_time(11.0, self.tl), 2.2)

    def test_words_in_cold_open_and_in_place(self):
        out = editor.output_words([W("hey", 25.4, 25.7), W("ok", 11.0, 11.3)], self.tl, [])
        self.assertEqual([(w["w"], round(w["s"], 2)) for w in out], [("HEY", 0.4), ("OK", 2.2), ("HEY", 10.6)])

    def test_cut_after_cold_open(self):
        self.assertIn(1.2, [round(c, 3) for c in editor.tl_cuts(self.tl)])

    def test_cold_open_outside_segments_skipped(self):
        tl = editor.build_timeline({"cold_open": {"start": 16.0, "end": 17.0}}, SEGS, 60, 60)
        self.assertTrue(editor.tl_trivial(tl))


class Replay(unittest.TestCase):
    plan = {"replay": {"start": 11.0, "end": 12.8, "speed": 0.45}}

    def setUp(self):
        self.tl = editor.build_timeline(self.plan, SEGS, 60, 60)

    def test_inserted_after_range(self):
        kinds = [(p["kind"], p["a"], p["b"]) for p in self.tl]
        self.assertEqual(kinds, [("seg", 10.0, 12.8), ("replay", 11.0, 12.8), ("seg", 12.8, 14.0), ("seg", 20.0, 30.0)])

    def test_slow_duration_and_mapping(self):
        rp = self.tl[1]
        self.assertAlmostEqual(rp["dur"], round(1.8 / 0.45 * 60) / 60)
        # dopo il replay tutto e' spostato di 4 s
        self.assertAlmostEqual(editor.map_time(13.0, self.tl), 2.8 + 4.0 + 0.2)
        # il secondo del raw nel ralenti (solo con kinds esplicito)
        self.assertAlmostEqual(editor.map_times(12.0, self.tl, ("replay",))[0], 2.8 + 1.0 / 0.45)
        # i sottotitoli non si ripetono nel ralenti
        self.assertEqual(len(editor.output_words([W("boom", 12.0, 12.3)], self.tl, [])), 1)

    def test_speed_filters(self):
        f = editor.tl_video("0:v", self.tl, 0.0, 30, 1 / 30, "v", "vc")
        self.assertIn("setpts=(PTS-STARTPTS)/0.4500", f[1])
        self.assertIn(f"trim=end_frame={round(4.0 * 30)}", f[1])
        a = editor.tl_audio("0:a", self.tl)
        self.assertIn("atempo=0.5,atempo=0.9000", a[1])      # sotto 0.5: due passi
        self.assertIn(f"atrim=end_sample={round(self.tl[1]['dur'] * 48000)}", a[1])

    def test_warp_of_analysis_times(self):
        # tempo piatto: [10,12.8] + [11,12.8] a velocita' 1 + ...
        self.assertAlmostEqual(editor.tl_warp(self.tl, 2.8 + 0.9), 2.8 + 0.9 / 0.45)
        self.assertAlmostEqual(editor.tl_warp(self.tl, 2.8 + 1.8 + 0.5), 2.8 + 4.0 + 0.5)

    def test_speed_clamped(self):
        tl = editor.build_timeline({"replay": {"start": 11.0, "end": 12.0, "speed": 0.1}}, SEGS, 60, 60)
        self.assertEqual(tl[1]["speed"], 0.4)


class Freeze(unittest.TestCase):
    plan = {"freeze": {"t": 12.0, "text": "OH NO", "dur": 0.6}}

    def setUp(self):
        self.tl = editor.build_timeline(self.plan, SEGS, 60, 30)

    def test_split_and_hold(self):
        self.assertEqual([p["kind"] for p in self.tl], ["seg", "freeze", "seg", "seg"])
        fr = self.tl[1]
        self.assertEqual((fr["a"], fr["b"], fr["text"]), (12.0, 12.0, "OH NO"))
        self.assertAlmostEqual(fr["dur"], 0.6)
        self.assertAlmostEqual(editor.tl_total(self.tl), 14.6)

    def test_mapping_around_freeze(self):
        self.assertAlmostEqual(editor.map_time(11.0, self.tl), 1.0)
        self.assertAlmostEqual(editor.map_time(12.5, self.tl), 2.0 + 0.6 + 0.5)
        self.assertAlmostEqual(editor.map_time(25.0, self.tl), 4.6 + 5.0)

    def test_not_a_cut(self):
        # niente cambio d'inquadratura dello zoom ne' dissolvenza tra i due pezzi dello stesso tratto
        self.assertEqual([tuple(round(x, 3) for x in s) for s in editor.tl_shots(self.tl)], [(0.0, 4.6), (4.6, 14.6)])
        self.assertEqual([round(c, 3) for c in editor.tl_cuts(self.tl)], [4.6])

    def test_freeze_filters(self):
        f = editor.tl_video("0:v", self.tl, 0.0, 30, 1 / 60, "v", "vc")
        self.assertIn("tpad=stop_mode=clone", f[1])
        self.assertIn("trim=end_frame=18", f[1])           # 0.6 s a 30 fps
        a = editor.tl_audio("0:a", self.tl)
        self.assertTrue(a[1].startswith("aevalsrc=0|0:s=48000:d=0.600000"))
        self.assertIn("afade=t=out", a[0])                # silenzio: dissolvenza prima e dopo
        self.assertIn("afade=t=in", a[2])

    def test_word_on_split_point_once(self):
        # parola che comincia esattamente sul punto del fermo immagine: un sottotitolo solo, dopo il fermo
        ws = editor.output_words([W("boom", 12.0, 12.3)], self.tl, [])
        self.assertEqual([round(w["s"], 3) for w in ws], [2.6])
        rp = editor.build_timeline({"replay": {"start": 11.0, "end": 12.0}}, SEGS, 60, 30)
        self.assertEqual(len(editor.output_words([W("boom", 12.0, 12.3)], rp, [])), 1)

    def test_freeze_clamped_and_outside_skipped(self):
        tl = editor.build_timeline({"freeze": {"t": 12.0, "dur": 3}}, SEGS, 60, 30)
        self.assertAlmostEqual(tl[1]["dur"], 0.8)
        self.assertTrue(editor.tl_trivial(editor.build_timeline({"freeze": {"t": 17.0}}, SEGS, 60, 30)))


@unittest.skipUnless(__import__("shutil").which("ffmpeg"), "serve ffmpeg")
class FrameCounts(unittest.TestCase):
    """Regressione: con la base dei tempi 1/fps (webcam scontornata dopo fps=) il fermo immagine restava vuoto e il
    ralenti usciva corto (mancava fps dopo setpts): la webcam andava fuori sincrono dopo il primo effetto."""

    def _frames(self, graph):
        import subprocess
        r = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=64x36:r=30:d=7",
                            "-filter_complex", ";".join(graph), "-map", "[vc]", "-f", "framemd5", "-"],
                           capture_output=True, text=True, timeout=60)
        return len([ln for ln in r.stdout.splitlines() if ln and not ln.startswith("#")])

    def test_exact_frames_both_paths(self):
        tl = editor.build_timeline({"replay": {"start": 1.0, "end": 3.0, "speed": 0.45},
                                    "freeze": {"t": 4.0, "dur": 0.6}, "cold_open": {"start": 4.5, "end": 5.5}},
                                   [[0.0, 6.0]], 60, 60)
        want = round(editor.tl_total(tl) * 60)
        main = ["[0:v]settb=1/90000[s0]"] + editor.tl_video("s0", tl, 0.5 / 60, 60, 1 / 60, "v", "vc")
        self.assertEqual(self._frames(main), want)
        cut = ([f"[0:v]fps=60,split={len(tl)}" + "".join(f"[cs{i}]" for i in range(len(tl)))]
               + editor.tl_video("cs{i}", tl, 0.5 / 60, 60, 1 / 60, "ct", "vc", with_fps=False))
        self.assertEqual(self._frames(cut), want)


class Overlays(unittest.TestCase):
    def test_context_only_emoji_skipped(self):
        # regressione: un contesto di sole emoji (sanitize lo lascia passare) faceva fallire tutto il render
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(editor.make_context_png("\U0001F525\U0001F525", Path(d) / "c.png"))
            self.assertGreater(editor.make_context_png("tre giorni dopo la rapina", Path(d) / "c.png"), 0)


class AllTogether(unittest.TestCase):
    def test_cold_replay_freeze(self):
        plan = {"cold_open": {"start": 25.0, "end": 26.0}, "replay": {"start": 11.0, "end": 12.5, "speed": 0.5},
                "freeze": {"t": 12.0, "dur": 0.5}}
        tl = editor.build_timeline(plan, SEGS, 60, 60)
        self.assertEqual([p["kind"] for p in tl], ["cold", "seg", "freeze", "seg", "replay", "seg", "seg"])
        total = 1.0 + 4.0 + 0.5 + 3.0 + 10.0
        self.assertAlmostEqual(editor.tl_total(tl), total)
        # la parola nell'ultimo secondo del video finale resta in sincrono (nessuna deriva dopo i pezzi nuovi)
        self.assertAlmostEqual(editor.map_time(29.5, tl), total - 0.5)
        self.assertEqual(len(editor.tl_audio("0:a", tl)), len(tl))

    def test_fades_only_on_real_cuts(self):
        tl = editor.build_timeline({}, [[0.0, 2.0], [2.0, 4.0], [6.0, 8.0]], 60, 60)
        a = editor.tl_audio("0:a", tl)
        self.assertNotIn("afade", a[0])                       # 0-2 continua in 2-4: nessuno stacco
        self.assertEqual((a[1].count("afade=t=in"), a[1].count("afade=t=out")), (0, 1))
        self.assertIn("afade=t=in:d=0.030", a[2])


class SfxPlacement(unittest.TestCase):
    def test_planned_cue_kept_without_gap(self):
        speech = [(0.0, 10.0)]          # parlato continuo: nessuna pausa
        got = editor._place_sfx([(5.0, "impact", 0.0, 3, False), (6.0, "pop", -2.0, 1, False)], speech, 12.0, 3)
        self.assertEqual(got, [(5.0, "impact", 0.0)])     # il piano resta, l'automatico senza pausa no

    def test_planned_not_limited_by_budget(self):
        fx = [(t, "meme", 0.0, 3, False) for t in (1.0, 3.0, 5.0, 7.0)]
        self.assertEqual(len(editor._place_sfx(fx, [], 10.0, 1)), 4)

    def test_auto_budget_and_spacing(self):
        fx = [(t, "pop", 0.0, 1, False) for t in (1.0, 2.0, 5.0, 9.0)]
        got = editor._place_sfx(fx, [], 12.0, 2)
        self.assertEqual([round(t, 2) for t, *_ in got], [1.0, 5.0])

    def test_none_and_end_dropped(self):
        self.assertEqual(editor._place_sfx([(None, "pop", 0, 3, False), (9.9, "pop", 0, 3, False)], [], 10.0, 5), [])

    def test_sfx_mapped_on_output_timeline(self):
        tl = editor.build_timeline({"cold_open": {"start": 25.0, "end": 26.0}}, SEGS, 60, 60)
        t = editor.map_time(22.0, tl)          # effetto del piano a 22 s del raw
        self.assertAlmostEqual(t, 1.0 + 4.0 + 2.0)


class RichZooms(unittest.TestCase):
    def test_kinds(self):
        plan = {"zooms": [12.0, 25.0], "zoom_fx": [{"t": 12.0, "kind": "crash", "amount": 1.25, "hold": 0.5},
                                                   {"t": 25.0, "kind": "smooth", "amount": 1.12, "hold": 1.0}]}
        z = editor.plan_zooms(plan, SEGS)
        self.assertEqual([(round(x["t"], 3), x["kind"]) for x in z], [(2.0, "crash"), (9.0, "smooth")])
        f = editor.zoom_filter([(0, 4), (4, 14)], z, (100, 100))
        self.assertIn("min(0.250,", f)
        self.assertIn("0.120*(", f)
        self.assertIn("0.5-0.5*cos(PI*", f)              # entrata morbida dello smooth

    def test_missing_fx_entry_is_snap(self):
        z = editor.plan_zooms({"zooms": [12.0], "zoom_fx": []}, SEGS)
        self.assertEqual(z[0]["kind"], "snap")


class Memes(unittest.TestCase):
    def test_meme_file_lookup(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "memes").mkdir()
            (d / "memes" / "bruh.mp4").write_bytes(b"x")
            out = d / "clips" / "c1" / "final.mp4"
            self.assertEqual(editor._meme_file("bruh", out, {}), d / "memes" / "bruh.mp4")
            self.assertIsNone(editor._meme_file("nope", out, {}))
            self.assertIsNone(editor._meme_file("../bruh", out, {}))
            self.assertIsNone(editor._meme_file("a/b", out, {}))


class GameSubs(unittest.TestCase):
    def test_sample_in_cold_open_covers_both(self):
        tl = editor.build_timeline({"cold_open": {"start": 25.0, "end": 26.2}}, SEGS, 60, 60)
        times = [24.7, 25.3, 25.9]
        win = editor.sub_windows([True, True, True], times, tl, 0.6, pad=0.0, gap=0.5)
        self.assertEqual(len(win), 2)                 # nell'apertura e al suo posto
        self.assertLess(win[0][0], 1.2)
        self.assertGreater(win[1][0], 5.0)

    def test_replay_and_freeze_covered(self):
        tl = editor.build_timeline({"replay": {"start": 11.0, "end": 12.8, "speed": 0.5},
                                    "freeze": {"t": 12.0, "dur": 0.6}}, SEGS, 60, 60)
        win = editor.sub_windows([True, True], [11.7, 12.3], tl, 0.6, pad=0.0, gap=0.2)
        total = sum(b - a for a, b in win)
        self.assertGreater(total, 1.2 + 0.6 + 2.4 - 0.05)   # tratto + fermo + ralenti (2x)

    def test_pairs_unchanged(self):
        self.assertEqual(editor.sub_windows([True, True], [11.0, 11.6], SEGS, 0.6), [(0.4, 2.2)])


if __name__ == "__main__":
    unittest.main()

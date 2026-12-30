"""Critica finale (review.py), ritmo delle clip singole e costo per clip (engine.py). Claude e il render sono sempre
finti. Uso: .venv/bin/python -m unittest discover -s engine/tests"""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import editor  # noqa: E402
import engine  # noqa: E402
import review  # noqa: E402

EBUR = """[Parsed_ebur128_1 @ 0x1] t: 0.1      TARGET:-23 LUFS    M:-120.7 S:-120.7     I: -70.0 LUFS       LRA:   0.0 LU  FTPK: -inf dBFS  TPK: -inf dBFS
[Parsed_ebur128_1 @ 0x1] t: 7.9      TARGET:-23 LUFS    M: -20.1 S: -21.0     I: -21.9 LUFS       LRA:   3.0 LU  FTPK: -17.7 dBFS  TPK: -17.7 dBFS
[Parsed_ebur128_1 @ 0x1] Summary:

  Integrated loudness:
    I:         -13.6 LUFS
    Threshold: -23.8 LUFS

  Loudness range:
    LRA:         4.2 LU
    Threshold: -33.8 LUFS
    LRA low:   -16.1 LUFS
    LRA high:  -11.9 LUFS

  True peak:
    Peak:       -0.2 dBFS
"""
BLACK = """[blackdetect @ 0x2] black_start:0 black_end:0.4 black_duration:0.4
[blackdetect @ 0x2] black_start:12.5 black_end:12.9 black_duration:0.4
"""
SILENCE = """[silencedetect @ 0x3] silence_start: 3.21
[silencedetect @ 0x3] silence_end: 4.5 | silence_duration: 1.29
[silencedetect @ 0x3] silence_start: 19.6
"""


def W(w, s, e):
    return {"w": w, "s": s, "e": e}


def words_every(a, b, step=0.5, dur=0.35):
    out, t = [], a
    while t + dur <= b:
        out.append(W("x", round(t, 3), round(t + dur, 3)))
        t += step
    return out


class Parsers(unittest.TestCase):
    def test_ebur128_summary_only(self):
        self.assertEqual(review.parse_ebur128(EBUR), {"I": -13.6, "LRA": 4.2, "TP": -0.2})
        self.assertEqual(review.parse_ebur128("niente"), {"I": None, "LRA": None, "TP": None})

    def test_ebur128_silent_video(self):
        s = EBUR.replace("-13.6 LUFS", "-70.0 LUFS").replace("Peak:       -0.2", "Peak:       -inf")
        self.assertIsNone(review.parse_ebur128(s)["TP"])

    def test_black_and_silence(self):
        self.assertEqual(review.parse_blackdetect(BLACK), [[0.0, 0.4], [12.5, 12.9]])
        self.assertEqual(review.parse_silencedetect(SILENCE, 20.0), [[3.21, 4.5], [19.6, 20.0]])
        self.assertEqual(review.parse_silencedetect(SILENCE), [[3.21, 4.5]])

    def test_issues(self):
        c = {"loudness": review.parse_ebur128(EBUR), "black": review.parse_blackdetect(BLACK),
             "silence": review.parse_silencedetect(SILENCE, 20.0), "face_caption": {"hits": 3, "frames": 6}}
        p = review.check_issues(c, 20.0)
        self.assertTrue(any("peaks" in x for x in p))           # -0.2 dBTP > -0.5
        self.assertFalse(any("average volume" in x for x in p))    # -13.6 sta nei +-2
        self.assertEqual(sum("black" in x for x in p), 2)
        self.assertTrue(any("silence from 3.2" in x for x in p))
        self.assertFalse(any("19.6" in x for x in p))            # la coda muta dopo la fine non conta
        self.assertTrue(any("face" in x for x in p))

    def test_caption_band(self):
        self.assertEqual(review.caption_band({"cap_y": 900}), (965, 1095))
        y0, y1 = review.caption_band({})
        self.assertEqual(y1, editor.SAFE_CAP_Y + 130 + editor.CAP_BAND // 2)


class Sanitize(unittest.TestCase):
    def test_limits_and_bad_patches(self):
        r = {"funziona": "  Si'   ride ", "da_tenere": "la reazione",
             "problemi": [{"t": 1, "cosa": "a", "correzione": "x"}] * 5 + [{"t": 1, "cosa": ""}],
             "patch": [{"tipo": "boh"}, {"tipo": "sposta_fine"}, {"tipo": "togli_effetto", "effetto": "laser"},
                       {"tipo": "sposta_fine", "delta": "-2"}, {"tipo": "togli_effetto", "effetto": "zoom", "indice": 1},
                       {"tipo": "sposta_zoom", "indice": 0, "delta": 0.5}]}
        c = review.sanitize_review(r)
        self.assertEqual(c["funziona"], "Si' ride")
        self.assertEqual(len(c["problemi"]), 3)
        self.assertEqual(c["patch"], [{"tipo": "sposta_fine", "delta": -2.0},
                                      {"tipo": "togli_effetto", "indice": 1, "effetto": "zoom"}])
        self.assertEqual(review.sanitize_review(r, patchable=False)["patch"], [])
        self.assertEqual(review.sanitize_review(None)["problemi"], [])


def rich_plan():
    return {"segments": [[2.0, 10.0], [12.0, 20.0]], "zooms": [8.0, 15.0],
            "zoom_fx": [{"t": 8.0, "kind": "crash", "amount": 1.25, "hold": 0.8},
                        {"t": 15.0, "kind": "snap", "amount": 1.15, "hold": 0.8}],
            "labels": [{"t": 18.5, "text": "no"}], "sfx": [{"t": 16.0, "kind": "impact"}],
            "replay": {"start": 13.0, "end": 14.5, "speed": 0.45}, "cold_open": {"start": 8.0, "end": 9.0},
            "shake": [{"t": 16.0}], "style": "story"}


class Patch(unittest.TestCase):
    tx = {"words": [W("ha", 17.9, 18.4), W("fine", 19.0, 19.5)]}

    def test_move_end_never_before_peak(self):
        # il critico non puo' tagliare la risata: la fine resta 0.3 s dopo end_after_peak
        p = {"segments": [[0.0, 10.0], [12.0, 30.0]], "end_after_peak": 26.0}
        p2, done = review.apply_patch(p, [{"tipo": "sposta_fine", "delta": -6}], {"words": []}, 40.0)
        self.assertEqual(p2["segments"], [[0.0, 10.0], [12.0, 26.3]])
        self.assertEqual(p2["end_after_peak"], 26.0)
        # picco quasi alla fine: la correzione non si applica
        p = {"segments": [[0.0, 10.0], [12.0, 30.0]], "end_after_peak": 29.8}
        p2, done = review.apply_patch(p, [{"tipo": "sposta_fine", "delta": -3}], {"words": []}, 40.0)
        self.assertEqual(done, [])
        # picco all'inizio dell'ultimo pezzo: il pezzo resta
        p = {"segments": [[0.0, 10.0], [12.0, 20.0], [25.0, 30.0]], "end_after_peak": 25.2}
        p2, _ = review.apply_patch(p, [{"tipo": "sposta_fine", "delta": -6}], {"words": []}, 40.0)
        self.assertEqual(p2["segments"][-1], [25.0, 25.8])

    def test_move_end_earlier_snaps_and_prunes(self):
        p = rich_plan()
        p2, done = review.apply_patch(p, [{"tipo": "sposta_fine", "delta": -1.8}], self.tx, 30.0)
        self.assertEqual(p2["segments"][-1], [12.0, 18.45])      # 18.2 cadeva dentro "ha": si finisce dopo la parola
        self.assertEqual(p2["labels"], [])                       # 18.5 e' fuori
        self.assertEqual(p2["zooms"], [8.0, 15.0])
        self.assertEqual(len(done), 1)
        self.assertEqual(p, rich_plan())                         # l'originale non cambia

    def test_move_end_drops_segment_and_respects_min(self):
        p2, _ = review.apply_patch(rich_plan(), [{"tipo": "sposta_fine", "delta": -7.5}], {"words": []}, 30.0)
        self.assertIsNone(p2)                                    # sarebbe sotto i 12 s: non si applica
        p = rich_plan()
        p["segments"] = [[0.0, 14.0], [16.0, 17.0], [18.0, 24.0]]
        p2, _ = review.apply_patch(p, [{"tipo": "sposta_fine", "delta": -6}], {"words": []}, 30.0)
        self.assertEqual(p2["segments"], [[0.0, 14.0], [16.0, 17.0]])    # il pezzo dopo la nuova fine sparisce
        self.assertNotIn("replay", p2)                           # 13-14.5 non sta piu' in un taglio
        self.assertEqual(p2["sfx"], [{"t": 16.0, "kind": "impact"}])

    def test_move_end_later(self):
        p2, _ = review.apply_patch(rich_plan(), [{"tipo": "sposta_fine", "delta": 9}], {"words": []}, 21.0)
        self.assertEqual(p2["segments"][-1], [12.0, 21.0])       # delta max +3, poi la fine del raw

    def test_remove_zoom_keeps_fx_in_sync(self):
        p2, done = review.apply_patch(rich_plan(), [{"tipo": "togli_effetto", "effetto": "zoom", "indice": 0}],
                                      self.tx, 30.0)
        self.assertEqual(p2["zooms"], [15.0])
        self.assertEqual([f["t"] for f in p2["zoom_fx"]], [15.0])
        self.assertEqual(done, ["removed the zoom 0"])

    def test_remove_single_and_list_effects(self):
        p2, done = review.apply_patch(rich_plan(), [{"tipo": "togli_effetto", "effetto": "cold_open"},
                                                    {"tipo": "togli_effetto", "effetto": "label", "indice": 0}],
                                      self.tx, 30.0)
        self.assertNotIn("cold_open", p2)
        self.assertEqual(p2["labels"], [])
        self.assertEqual(len(done), 2)
        self.assertEqual(review.apply_patch(rich_plan(), [{"tipo": "togli_effetto", "effetto": "meme"},
                                                          {"tipo": "togli_effetto", "effetto": "emoji", "indice": 3}],
                                            self.tx, 30.0), (None, []))

    def test_shift_zoom(self):
        p2, _ = review.apply_patch(rich_plan(), [{"tipo": "sposta_zoom", "indice": 1, "delta": 0.6}], self.tx, 30.0)
        self.assertEqual(p2["zooms"], [8.0, 15.6])
        self.assertEqual(p2["zoom_fx"][1]["t"], 15.6)
        self.assertEqual(p2["zoom_fx"][1]["kind"], "snap")
        # fuori dai tagli (10-12 e' tagliato) o troppo vicino a un altro zoom: niente
        p = rich_plan()
        p["zooms"], p["zoom_fx"] = [9.0, 15.0], []
        self.assertIsNone(review.apply_patch(p, [{"tipo": "sposta_zoom", "indice": 0, "delta": 3}], self.tx, 30.0)[0])
        p = rich_plan()
        p["zooms"], p["zoom_fx"] = [8.0, 9.6], []
        self.assertIsNone(review.apply_patch(p, [{"tipo": "sposta_zoom", "indice": 1, "delta": -1}], self.tx, 30.0)[0])

    def test_old_plan_without_zoom_fx(self):
        p = {"segments": [[0.0, 20.0]], "zooms": [5.0, 12.0]}
        p2, _ = review.apply_patch(p, [{"tipo": "togli_effetto", "effetto": "zoom", "indice": 1}], self.tx, 30.0)
        self.assertEqual(p2, {"segments": [[0.0, 20.0]], "zooms": [5.0]})


class Prompt(unittest.TestCase):
    def test_effect_lines_and_offsets(self):
        p = rich_plan()
        rows = review.out_offsets(p)
        self.assertEqual(rows[0], (2.0, 10.0, 1.0))              # dopo il cold open di 1 s
        self.assertAlmostEqual(rows[1][2], 9.0)
        lines = review.effect_lines(p)
        self.assertTrue(lines[0].startswith("zoom 0: video 7.0 s (crash x1.25)"))
        self.assertTrue(any(x.startswith("shake 0") for x in lines))
        # replay e apertura sul tempo del video finito (come il foglio), non del raw
        self.assertIn("replay: video 11.5-14.8 s (raw 13.0-14.5 s) at speed 0.45", lines)
        self.assertIn("cold_open: video 0.0-1.0 s (raw 8.0-9.0 s)", lines)
        tl = [{"a": 8.0, "b": 9.0, "speed": 1.0, "kind": "cold", "dur": 1.0},
              {"a": 2.0, "b": 10.0, "speed": 1.0, "kind": "seg", "dur": 8.0},
              {"a": 12.0, "b": 14.5, "speed": 1.0, "kind": "seg", "dur": 2.5},
              {"a": 13.0, "b": 14.5, "speed": 0.45, "kind": "replay", "dur": 1.5 / 0.45}]
        self.assertTrue(any(x.startswith("replay: video 11.5-14.8 s") for x in review.effect_lines(p, tl)))
        prompt = review.build_prompt(p, {"segments": [{"s": 3, "e": 4, "text": "ciao"}]}, 20.0,
                                     {"problemi": ["silence from 1.0 to 2.0 s"]}, [1.0, 3.0], {})
        self.assertIn("sposta_fine", prompt)
        self.assertIn("[2.5] ciao", prompt)
        self.assertIn("silence from 1.0", prompt)
        self.assertNotIn("sposta_fine", review.build_prompt(p, None, 20.0, {}, [], {}, patchable=False))

    def test_review_video_mocked(self):
        resp = {"funziona": "si'", "problemi": [{"t": 3, "cosa": "finale lungo", "correzione": "chiudi prima"}],
                "da_tenere": "la risata", "patch": [{"tipo": "sposta_fine", "delta": -1}]}
        with mock.patch.object(review, "run_checks", return_value={"problemi": ["x"], "loudness": {"I": -14.0}}), \
                mock.patch.object(review, "contact_sheet", side_effect=RuntimeError("no")), \
                mock.patch.object(editor, "ask_claude", return_value=resp) as ask:
            c = review.review_video("v.mp4", rich_plan(), None, {}, res={"duration": 20.0})
        self.assertEqual(ask.call_args.kwargs["step"], "review")
        self.assertIsNone(ask.call_args.kwargs["images"])
        self.assertEqual(c["patch"], [{"tipo": "sposta_fine", "delta": -1.0}])
        self.assertEqual(c["controlli"]["problemi"], ["x"])
        self.assertEqual(editor.STEP_DEFAULTS["review"], "sonnet")
        self.assertEqual(editor.EFFORT_DEFAULTS["review"], "low")


class Critic(unittest.TestCase):
    def rec(self):
        return {"id": "c1", "file": "f.mp4", "plan": rich_plan(), "tx": {"words": []}, "duration": 18.0}

    def test_failure_never_breaks_the_clip(self):
        rec = self.rec()
        with mock.patch.object(engine, "emit"), \
                mock.patch.object(review, "review_video", side_effect=RuntimeError("claude giu'")):
            self.assertIsNone(engine.run_critic(rec, {}, rerender=lambda p: 1 / 0))
        self.assertEqual(rec, self.rec())

    def test_off(self):
        with mock.patch.object(review, "review_video") as rv:
            self.assertIsNone(engine.run_critic(self.rec(), {"critic": False}))
        rv.assert_not_called()

    def test_patch_applied_and_rendered_once(self):
        rec = self.rec()
        crit = {"funziona": "ok", "problemi": [], "da_tenere": "", "patch": [{"tipo": "togli_effetto", "effetto": "zoom",
                                                                               "indice": 1}]}
        calls = []

        def again(p):
            calls.append(p)
            return {"file": "f2.mp4", "duration": 17.0}
        with mock.patch.object(engine, "emit") as em, mock.patch.object(review, "review_video", return_value=crit) as rv, \
                mock.patch.object(review, "run_checks", return_value={"problemi": []}):
            c = engine.run_critic(rec, {}, rerender=again, duration=30.0)
        self.assertEqual(rv.call_count, 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(rec["plan"]["zooms"], [8.0])
        self.assertEqual(rec["file"], "f2.mp4")
        self.assertEqual(c["corretto"], ["removed the zoom 1"])
        self.assertIs(rec["critique"], c)
        self.assertTrue(any(x.args[0] == "critique" for x in em.call_args_list))

    def test_rerender_failure_keeps_first_video(self):
        rec = self.rec()
        crit = {"funziona": "ok", "problemi": [], "da_tenere": "", "patch": [{"tipo": "sposta_fine", "delta": -1}]}
        with mock.patch.object(engine, "emit"), mock.patch.object(review, "review_video", return_value=crit):
            c = engine.run_critic(rec, {}, rerender=mock.Mock(side_effect=RuntimeError("ffmpeg")), duration=30.0)
        self.assertEqual(rec["plan"], rich_plan())
        self.assertEqual(rec["file"], "f.mp4")
        self.assertEqual(c["corretto"], [])
        self.assertIn("ffmpeg", c["errore_correzione"])

    def test_no_patch_without_rerender(self):
        rec = self.rec()
        crit = {"funziona": "ok", "problemi": [], "da_tenere": "", "patch": []}
        with mock.patch.object(engine, "emit"), mock.patch.object(review, "review_video", return_value=crit) as rv:
            engine.run_critic(rec, {}, parts=["a 3.0 s"])
        self.assertFalse(rv.call_args.kwargs["patchable"])
        self.assertEqual(rec["critique"]["corretto"], [])

    def test_rerender_never_reviews(self):
        with tempfile.TemporaryDirectory() as data:
            d = Path(data) / "clips" / "c1"
            d.mkdir(parents=True)
            (d / "raw.mp4").write_bytes(b"")
            rec = {"id": "c1", "dir": str(d), "streamer": "s", "plan": rich_plan(), "tx": {"words": []}}
            (d / "clip.json").write_text(json.dumps(rec))
            with mock.patch.object(engine, "emit"), mock.patch.object(editor, "probe", return_value={"duration": 30}), \
                    mock.patch.object(engine, "do_render", return_value={"file": str(d / "final.next.mp4"),
                                                                         "duration": 18.0}), \
                    mock.patch.object(review, "review_video") as rv, mock.patch.object(editor, "ask_claude") as ask:
                engine.run_rerender("c1", {}, data)
            rv.assert_not_called()
            ask.assert_not_called()


class Cost(unittest.TestCase):
    def test_sums_usage_in_this_thread(self):
        old = editor.on_event
        try:
            editor.on_event = None
            with mock.patch.object(engine, "emit") as em:
                with engine.cost_meter() as m:
                    editor._claude_usage({"total_cost_usd": 0.12, "usage": {}}, "plan", "opus", 1.0)
                    editor._claude_usage({"total_cost_usd": 0.03, "usage": {}}, "review", "sonnet", 1.0)
                editor._claude_usage({"total_cost_usd": 5.0, "usage": {}}, "scout", "opus", 1.0)    # fuori: non conta
            self.assertAlmostEqual(m["usd"], 0.15)
            self.assertEqual(m["calls"], 2)
            self.assertEqual(sum(c.args[0] == "claude_usage" for c in em.call_args_list), 3)   # l'evento passa sempre
        finally:
            editor.on_event = old


def energy(length, loud=(), hop=0.05, quiet_db=-60.0, voice_db=-20.0, words=()):
    """Livello finto: voce sulle parole, silenzio altrove, tratti 'loud' (risate) alla voce."""
    db = np.full(int(length / hop) + 1, quiet_db)
    for a, b in list(loud) + [(w["s"], w["e"]) for w in words]:
        db[int(a / hop):int(b / hop) + 1] = voice_db
    return db, hop


class Pacing(unittest.TestCase):
    def setUp(self):
        # parlato fitto 0-6 s, pausa 6-7.5, parlato 7.5-12, pausa 12-13, parlato 13-20
        self.words = words_every(0, 6.0) + words_every(7.5, 12.0) + words_every(13.0, 20.0)

    def test_quiet_gaps_are_cut_with_padding(self):
        segs = engine.pace_segments([[0.0, 20.0]], self.words, [], energy(20, words=self.words), min_total=12)
        self.assertGreater(len(segs), 1)
        last_word_before = max(w["e"] for w in self.words if w["e"] <= 6.0)
        self.assertAlmostEqual(segs[0][1], round(last_word_before + engine.PAD_OUT, 3))
        self.assertAlmostEqual(segs[1][0], round(7.5 - engine.PAD_IN, 3))
        self.assertTrue(all(b - a >= engine.MIN_PIECE for a, b in segs))

    def test_laugh_in_gap_is_kept(self):
        segs = engine.pace_segments([[0.0, 20.0]], self.words, [],
                                    energy(20, loud=[(6.1, 7.4), (12.0, 13.0)], words=self.words), min_total=12)
        self.assertTrue(any(a <= 6.8 <= b for a, b in segs))     # la risata (senza parole) resta
        self.assertTrue(any(a <= 12.5 <= b for a, b in segs))

    def test_protected_span_kept(self):
        segs = engine.pace_segments([[0.0, 20.0]], self.words, [(7.0, 8.0)], energy(20, words=self.words),
                                    min_total=12)
        self.assertTrue(any(a <= 6.8 <= b for a, b in segs))     # 1 s prima della battuta a 8.0
        self.assertFalse(any(a <= 12.5 <= b for a, b in segs))   # l'altra pausa si taglia

    def test_min_total_and_no_audio(self):
        segs = engine.pace_segments([[0.0, 20.0]], self.words, [], energy(20, words=self.words), min_total=19.5)
        self.assertEqual(segs, [[0.0, 20.0]])
        self.assertEqual(engine.pace_segments([[0.0, 20.0]], self.words, [], None), [[0.0, 20.0]])

    def test_pace_plan_keeps_effects_and_old_trim(self):
        plan = {"segments": [[0.0, 20.0]], "zooms": [9.0], "zoom_fx": [{"t": 9.0, "kind": "snap", "hold": 0.8}],
                "shake": [{"t": 12.1}], "labels": [{"t": 0.5, "text": "x"}]}
        cut = engine.pace_plan(plan, {"words": self.words}, None, {}, energy=energy(20, words=self.words))
        self.assertGreater(cut, 0)
        self.assertFalse(any(a <= 6.8 <= b for a, b in plan["segments"]))
        self.assertTrue(any(a <= 12.5 <= b for a, b in plan["segments"]))     # silenzio dopo il colpo (shake)
        self.assertEqual(plan["zooms"], [9.0])
        self.assertEqual(plan["labels"], [{"t": 0.5, "text": "x"}])
        p2 = copy.deepcopy(plan)
        self.assertEqual(engine.pace_plan(p2, {"words": self.words}, None, {"pacing": False}), 0.0)
        # trim_dead_air dei video a piu' parti: comportamento di prima
        self.assertEqual(engine.trim_dead_air({"words": self.words}, 20.0, 9.0), [[0.0, 6.1], [7.35, 12.1], [12.85, 20.0]])


class ProcessMoment(unittest.TestCase):
    """process_moment con taglio, Claude e render finti: ritmo, critica con un solo rimontaggio, costo in clip.json."""

    def test_wiring(self):
        words = words_every(0, 6.0) + words_every(7.5, 20.0)
        tx = {"words": words, "segments": [{"s": 0, "e": 20, "text": "bla"}], "language": "it"}
        plan = {"keep": True, "viral_score": 8, "why": "x", "title": "t", "caption": "c",
                "segments": [{"start": 0, "end": 20}], "zooms": [{"t": 10, "kind": "snap", "amount": 1.15, "hold": 0.8},
                                                                 {"t": 15, "kind": "snap", "amount": 1.15, "hold": 0.8}]}
        crit = {"funziona": "si'", "problemi": [{"t": 9, "cosa": "zoom inutile", "correzione": "toglilo"}],
                "da_tenere": "", "patch": [{"tipo": "togli_effetto", "effetto": "zoom", "indice": 1}]}
        renders = []

        def fake_render(raw, p, tx_, cfg, out, **kw):
            renders.append((Path(out).name, copy.deepcopy(p), kw))
            editor._claude_usage({"total_cost_usd": 0.01, "usage": {}}, "cam", "sonnet", 1.0)
            return {"file": str(out), "thumb": str(Path(out).with_suffix(".jpg")), "duration": 18.0, "layout": "split",
                    "facecam": [1, 2, 3, 4]}

        def fake_plan(*a, **k):
            editor._claude_usage({"total_cost_usd": 0.2, "usage": {}}, "plan", "opus", 1.0)
            return copy.deepcopy(plan)

        def fake_review(*a, **k):
            editor._claude_usage({"total_cost_usd": 0.05, "usage": {}}, "review", "sonnet", 1.0)
            return copy.deepcopy(crit)
        old = editor.on_event
        with tempfile.TemporaryDirectory() as data:
            try:
                editor.on_event = None
                with mock.patch.object(engine, "emit") as em, mock.patch.object(engine, "disk_check"), \
                        mock.patch.object(editor, "cut_raw", return_value=(100.0, 120.0)), \
                        mock.patch.object(editor, "plan_clip", side_effect=fake_plan), \
                        mock.patch.object(engine, "audio_energy", return_value=energy(20, words=words)), \
                        mock.patch.object(engine, "do_render", side_effect=fake_render), \
                        mock.patch.object(review, "review_video", side_effect=fake_review) as rv:
                    rec = engine.process_moment([("src.mp4", 0, 500)], 100, 120,
                                                {"streamer": "tizio", "peak_abs": 110, "language": "it"}, {}, data,
                                                tx_full={"words": [dict(w, s=w["s"] + 100, e=w["e"] + 100) for w in words],
                                                         "segments": [{"s": 100, "e": 120, "text": "bla"}]})
            finally:
                editor.on_event = old
            self.assertIsNotNone(rec)
            self.assertEqual(rv.call_count, 1)
            self.assertEqual([r[0] for r in renders], ["final.mp4", "final.next.mp4"])
            self.assertEqual(renders[1][2]["facecam"], [1, 2, 3, 4])
            self.assertIn("rng_seed", renders[1][2]["overrides"])       # stessa musica del primo render
            self.assertGreater(len(renders[0][1]["segments"]), 1)       # pausa 6-7.5 tolta prima del render
            self.assertEqual(renders[1][1]["zooms"], [10.0])
            saved = json.loads((Path(rec["dir"]) / "clip.json").read_text())
            self.assertEqual(saved["plan"]["zooms"], [10.0])
            self.assertEqual(saved["critique"]["corretto"], ["removed the zoom 1"])
            self.assertAlmostEqual(saved["cost_usd"], 0.27)
            self.assertEqual(saved["claude_calls"], 4)
            self.assertGreater(saved["paced_s"], 0)
            ev = [c.args[0] for c in em.call_args_list]
            self.assertLess(ev.index("critique"), ev.index("clip"))

    def test_critic_crash_still_makes_the_clip(self):
        with tempfile.TemporaryDirectory() as data, mock.patch.object(engine, "emit"), \
                mock.patch.object(editor, "on_event", None), \
                mock.patch.object(engine, "disk_check"), mock.patch.object(editor, "cut_raw", return_value=(0.0, 20.0)), \
                mock.patch.object(editor, "plan_clip", return_value={"keep": True, "viral_score": 8, "title": "t",
                                                                     "caption": "", "segments": [{"start": 0, "end": 20}],
                                                                     "zooms": [5.0]}), \
                mock.patch.object(engine, "audio_energy", return_value=None), \
                mock.patch.object(engine, "do_render", return_value={"file": "f.mp4", "duration": 20.0}), \
                mock.patch.object(review, "review_video", side_effect=MemoryError("boom")):
            rec = engine.process_moment([("s.mp4", 0, 99)], 0, 20, {"streamer": "x", "peak_abs": 5, "language": "it"},
                                        {}, data, tx_full={"words": [], "segments": []})
        self.assertIsNotNone(rec)
        self.assertNotIn("critique", rec)

    def test_claude_down_retries_instead_of_discarding(self):
        # momento live e Claude che non risponde: niente montaggio di riserva da scartare, ClaudeDown e cartella tolta
        with tempfile.TemporaryDirectory() as data, mock.patch.object(engine, "emit"), \
                mock.patch.object(editor, "on_event", None), \
                mock.patch.object(engine, "disk_check"), mock.patch.object(editor, "cut_raw", return_value=(0.0, 20.0)), \
                mock.patch.object(editor, "plan_clip", side_effect=RuntimeError("usage limit")):
            with self.assertRaises(engine.ClaudeDown):
                engine.process_moment([("s.mp4", 0, 99)], 0, 20, {"streamer": "x", "peak_abs": 5, "language": "it"},
                                      {}, data, tx_full={"words": [], "segments": []})
            self.assertEqual(list((Path(data) / "clips").iterdir()), [])


if __name__ == "__main__":
    unittest.main()

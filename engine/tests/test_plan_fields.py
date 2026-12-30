"""Campi nuovi del piano (cold open, zoom ricchi, replay, freeze, shake, contesto, nomi, meme, emoji): limiti di
sanitize_plan, piani vecchi invariati, frame e meme nel prompt del piano, gusto di montaggio nel system prompt.
Claude e' sempre finto: nessuna chiamata vera."""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import editor  # noqa: E402
import engine  # noqa: E402
from test_ask_claude import SCHEMA, FakeRun, opt  # noqa: E402

# parole ogni 0.5 s (0.4 s di parlato), 72 parole = 36 s
WORDS = [{"w": w, "s": i * 0.5, "e": i * 0.5 + 0.4}
         for i, w in enumerate("ciao a tutti oggi FIRED proviamo la macchina nuova CRASH no no".split() * 6)]
TX = {"words": WORDS, "segments": []}
NEW_KEYS = {"zoom_fx", "cold_open", "replay", "freeze", "shake", "end_after_peak", "loop", "context", "names", "meme",
            "emoji"}


def sp(plan, dur=40.0, memes=None, tx=TX):
    return editor.sanitize_plan(copy.deepcopy(plan), tx, dur, memes=memes)


def total(p):
    return sum(b - a for a, b in p["segments"])


class OldPlansUnchanged(unittest.TestCase):
    """Uscita di sanitize_plan prima dei campi nuovi (fotografata sul codice vecchio): deve restare identica."""
    CASES = [
        ({"keep": True, "viral_score": 7, "why": "x", "title": "t", "caption": "c",
          "segments": [{"start": 1.1, "end": 9.3}, {"start": 12.0, "end": 26.2}], "zooms": [5.0, 20.0, 40.0, 13.0, 22.0],
          "hook_voice": "h", "outro_voice": "o",
          "labels": [{"t": 3, "text": "Ops"}, {"t": 30, "text": "fuori"}, {"t": 14, "text": ""}], "style": "story",
          "flashes": [2.0, 50.0], "sfx": [{"t": 4, "kind": "impact"}, {"t": 33, "kind": "fail"}],
          "emphasis": ["FIRED now", "CRASH", " "], "zoom_target": "face", "zoom_intensity": 1.0, "mood": "funny"}, 30.0,
         {"keep": True, "viral_score": 7, "why": "x", "title": "t", "caption": "c",
          "segments": [[0.92, 9.55], [11.92, 26.549999999999997]], "zooms": [5.0, 20.0, 13.0], "hook_voice": "h",
          "outro_voice": "o", "labels": [{"t": 3, "text": "Ops"}], "style": "story", "flashes": [2.0],
          "sfx": [{"t": 4, "kind": "impact"}], "emphasis": ["FIRED", "CRASH"], "zoom_target": "face",
          "zoom_intensity": 1.0, "mood": "funny"}),
        ({"segments": [{"start": 2.0, "end": 20.0}, {"start": 19.0, "end": 31.0}, {"start": 31.1, "end": 31.5}],
          "zooms": [10.0], "style": "reaction", "labels": [{"t": t, "text": "*X*"} for t in (3, 6, 9, 12, 15, 18, 21)],
          "zoom_target": "boh"}, 40.0,
         {"segments": [[1.92, 20.15], [20.15, 31.15]], "zooms": [10.0], "style": "reaction",
          "labels": [{"t": t, "text": "*X*"} for t in (3, 6, 9, 12, 15)], "flashes": [], "sfx": [], "emphasis": []}),
        ({"segments": [], "zooms": [3.0]}, 60.0,
         {"segments": [[0.0, 45.0]], "zooms": [3.0], "style": "story", "labels": [], "flashes": [], "sfx": [],
          "emphasis": []}),
        ({"keep": True, "segments": [{"start": 0.0, "end": 50.0}], "zooms": [10.0, 20.0], "style": "story", "labels": [],
          "flashes": [], "sfx": []}, 70.0,
         {"keep": True, "segments": [[0.0, 50.15]], "zooms": [10.0, 20.0], "style": "story", "labels": [], "flashes": [],
          "sfx": [], "emphasis": []}),
    ]

    def test_golden(self):
        for plan, dur, want in self.CASES:
            got = sp(plan, dur)
            self.assertEqual(json.loads(json.dumps(got)), want)
            self.assertFalse(NEW_KEYS & set(got))

    def test_schema_new_fields_optional(self):
        req = set(editor.PLAN_SCHEMA["required"])
        self.assertFalse(NEW_KEYS & req)
        self.assertEqual(editor.PLAN_SCHEMA["properties"]["zooms"]["items"]["type"], "object")


class Limits(unittest.TestCase):
    def test_rich_zooms(self):
        p = sp({"segments": [{"start": 0, "end": 30}], "zooms": [
            {"t": 12.0, "kind": "snap", "amount": 1.5, "hold": 9}, {"t": 12.5, "kind": "snap", "amount": 1.2, "hold": 1},
            {"t": 4.0, "kind": "boh", "amount": 1.0, "hold": 0.1}, {"t": 35.0, "kind": "crash", "amount": 1.3, "hold": 1}]})
        self.assertEqual(p["zooms"], [12.0, 4.0])            # ordine di Claude; troppo vicini e fuori dai tagli via
        self.assertEqual(p["zoom_fx"][0], {"t": 12.0, "kind": "snap", "amount": 1.3, "hold": 2.0})
        self.assertEqual(p["zoom_fx"][1], {"t": 4.0, "kind": "snap", "amount": 1.1, "hold": 0.3})

    def test_zoom_density(self):
        zs = [{"t": float(t), "kind": "snap", "amount": 1.2, "hold": 0.5} for t in range(1, 30, 2)]
        story = sp({"segments": [{"start": 0, "end": 30}], "zooms": zs})
        react = sp({"segments": [{"start": 0, "end": 30}], "zooms": zs, "style": "reaction"})
        self.assertEqual(len(story["zooms"]), 3)            # ~1 ogni 10 s
        self.assertEqual(len(react["zooms"]), 5)            # reaction: ~5 ogni 30 s
        self.assertTrue(all(abs(a - b) >= 1.5 for a, b in zip(react["zooms"], react["zooms"][1:])))

    def test_big_effects_budget(self):
        plan = {"segments": [{"start": 0, "end": 20}],
                "cold_open": {"start": 15.0, "end": 16.0}, "replay": {"start": 10.0, "end": 12.0, "speed": 0.45},
                "freeze": {"t": 9.5, "text": "aspetta"},
                "zooms": [{"t": 10.0, "kind": "crash", "amount": 1.3, "hold": 0.5}]}
        p = sp(plan)
        self.assertAlmostEqual(total(p), 20.15, places=2)
        self.assertEqual(p["cold_open"], {"start": 15.0, "end": 16.0})      # 20 s -> 2 effetti grossi
        self.assertIn("replay", p)
        self.assertNotIn("freeze", p)
        self.assertEqual(p["zoom_fx"][0]["kind"], "snap")                    # il crash oltre il limite si ammorbidisce
        self.assertLessEqual(p["zoom_fx"][0]["amount"], editor.ZOOM_AMOUNT["snap"])
        p = sp({**plan, "segments": [{"start": 0, "end": 30}]})
        self.assertIn("freeze", p)
        self.assertEqual(p["zoom_fx"][0]["kind"], "snap")
        p = sp({**plan, "segments": [{"start": 0, "end": 36}]})
        self.assertEqual(p["zoom_fx"][0]["kind"], "crash")                   # 36 s -> 4

    def test_length_max(self):
        p = sp({"segments": [{"start": 0, "end": 35.9}]}, 36.0)
        self.assertAlmostEqual(total(p), 36.0)
        long_tx = {"words": [{"w": "x", "s": i * 0.5, "e": i * 0.5 + 0.4} for i in range(200)], "segments": []}
        p = sp({"segments": [{"start": 0, "end": 80}], "zooms": [{"t": 60.0, "kind": "snap", "amount": 1.2, "hold": 1}]},
               100.0, tx=long_tx)
        self.assertLessEqual(total(p), editor.CLIP_MAX + 0.5)
        a, b = p["segments"][0]
        self.assertLessEqual(a, 60.0 - 40)                                   # il momento chiave resta
        self.assertGreaterEqual(b, 63.0)
        self.assertFalse(any(w["s"] < b < w["e"] for w in long_tx["words"]))     # coda non a meta' di parola
        self.assertEqual(p["zooms"], [60.0])
        p = sp({"segments": [{"start": 0, "end": 80}]}, 100.0, tx=long_tx)    # senza momento chiave: via l'inizio
        self.assertLessEqual(total(p), editor.CLIP_MAX + 0.5)
        self.assertGreater(p["segments"][0][0], 25.0)

    def test_length_min(self):
        p = sp({"segments": [{"start": 20, "end": 25}]}, 40.0)
        self.assertGreaterEqual(total(p), editor.CLIP_MIN - 0.01)
        self.assertLess(p["segments"][0][0], 20)                             # piu' preparazione prima
        p = sp({"segments": [{"start": 0, "end": 4}]}, 8.0)                   # raw piu' corto di 12 s: tutto il raw
        self.assertEqual(p["segments"], [[0.0, 8.0]])

    def test_end_after_peak(self):
        p = sp({"segments": [{"start": 0, "end": 18}, {"start": 22, "end": 30}], "end_after_peak": 15.2, "loop": 1})
        self.assertEqual(len(p["segments"]), 1)
        end = p["segments"][-1][1]
        self.assertTrue(15.5 <= end <= 16.1, end)
        self.assertEqual(p["end_after_peak"], 15.2)
        self.assertIs(p["loop"], True)
        p = sp({"segments": [{"start": 0, "end": 18}], "end_after_peak": 25.0})
        self.assertNotIn("end_after_peak", p)
        # durata minima: si allunga la preparazione, mai la coda dopo il picco
        p = sp({"segments": [{"start": 0.5, "end": 9}], "end_after_peak": 7.2}, 30.0)
        self.assertTrue(7.5 <= p["segments"][-1][1] <= 8.1, p["segments"])
        self.assertEqual(p["segments"][0][0], 0.0)

    def test_cold_open_replay_freeze(self):
        p = sp({"segments": [{"start": 0, "end": 30}], "cold_open": {"start": 20.0, "end": 24.0},
                "replay": {"start": 5.0, "end": 12.0, "speed": 0.2}, "freeze": {"t": 4.0, "text": "uno due tre quattro"}})
        self.assertEqual(p["cold_open"], {"start": 22.5, "end": 24.0})
        self.assertEqual(p["replay"], {"start": 10.5, "end": 12.0, "speed": 0.4})   # al massimo 1.5 s: solo l'impatto
        self.assertEqual(p["freeze"]["text"], "uno due tre")
        self.assertTrue(0.4 <= p["freeze"]["dur"] <= 0.8)
        p = sp({"segments": [{"start": 0, "end": 30}], "cold_open": {"start": 0.0, "end": 1.0},
                "replay": {"start": 31.0, "end": 32.0, "speed": 0.45}, "freeze": {"t": 33.0, "text": "x"}})
        self.assertFalse({"cold_open", "replay", "freeze"} & set(p))          # all'inizio, fuori dai tagli
        p = sp({"segments": [{"start": 0, "end": 30}], "replay": {"start": 5.0, "end": 5.2, "speed": 0.45}})
        self.assertEqual(p["replay"], {"start": 5.0, "end": 5.5, "speed": 0.45})   # troppo corto: allungato a 0.5 s

    def test_shake_context_names(self):
        p = sp({"segments": [{"start": 0, "end": 30}], "shake": [5.0, {"t": 5.5}, {"t": 9.0}, {"t": 50.0}, 1, 2, 3, 4],
                "context": {"text": "uno due tre quattro cinque sei sette otto"},
                "names": [{"speaker": "Kim", "label": "Agente Kim", "t": 3.0}, {"speaker": "kim", "label": "Kim", "t": 8.0},
                          {"speaker": "Bob", "label": "Bob", "t": 45.0}, {"speaker": "Ray", "label": "Ray Mond Junior Jr",
                                                                         "t": 1.0}]})
        self.assertEqual(p["shake"], [{"t": 1.0}, {"t": 2.0}, {"t": 3.0}, {"t": 4.0}])
        self.assertEqual(p["context"], {"text": "uno due tre quattro cinque sei sette"})
        self.assertEqual(p["names"], [{"speaker": "Ray", "label": "Ray Mond Junior", "t": 1.0},
                                      {"speaker": "Kim", "label": "Agente Kim", "t": 3.0}])
        self.assertNotIn("context", sp({"segments": [{"start": 0, "end": 30}], "context": {"text": "  "}}))

    def test_emoji(self):
        # FIRED a 2.0, 8.0, 14.0...; CRASH a 4.5, 10.5...
        p = sp({"segments": [{"start": 0, "end": 30}], "emphasis": ["FIRED"],
                "emoji": [{"t": 2.1, "emoji": "😱"}, {"t": 4.5, "emoji": "💀"}, {"t": 8.0, "emoji": "🔥"},
                          {"t": 14.0, "emoji": ":)"}, {"t": 14.2, "emoji": "😂"}]})
        self.assertEqual(p["emoji"], [{"t": 2.1, "emoji": "😱"}, {"t": 8.0, "emoji": "🔥"}, {"t": 14.2, "emoji": "😂"}])
        p = sp({"segments": [{"start": 0, "end": 30}], "emoji": [{"t": 2.0, "emoji": "😱"}]})
        self.assertEqual(p["emoji"], [])                                     # senza parole chiave niente emoji


class Memes(unittest.TestCase):
    LIB = [{"id": "m1", "tags": ["shock"], "emozione": "sorpresa", "testo": "", "durata_utile": 1.0},
           {"id": "m2", "tags": ["risata"], "emozione": "gioia", "testo": "ahah", "durata_utile": None}]
    PLAN = {"segments": [{"start": 0, "end": 30}], "meme": {"t": 10.0, "id": "m1", "dur": 1.8}}

    def test_sanitize(self):
        self.assertNotIn("meme", sp(self.PLAN))                              # niente libreria: niente meme
        self.assertEqual(sp(self.PLAN, memes=self.LIB)["meme"], {"t": 10.0, "id": "m1", "dur": 1.0})
        self.assertEqual(sp(self.PLAN, memes=["m1"])["meme"]["dur"], 1.8)
        self.assertNotIn("meme", sp({**self.PLAN, "meme": {"t": 10.0, "id": "zz", "dur": 1}}, memes=self.LIB))

    def test_schema(self):
        self.assertIs(editor.plan_schema([]), editor.PLAN_SCHEMA)
        self.assertNotIn("meme", editor.PLAN_SCHEMA["properties"])
        s = editor.plan_schema(self.LIB)
        self.assertEqual(s["properties"]["meme"]["properties"]["id"]["enum"], ["m1", "m2"])
        self.assertNotIn("meme", editor.PLAN_SCHEMA["properties"])           # l'originale non cambia

    def test_load(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(editor.load_memes(d), [])
            (Path(d) / "memes").mkdir()
            idx = Path(d) / "memes" / "index.json"
            idx.write_text(json.dumps({"memes": [{"id": "a", "tags": "x", "durata_utile": "1.5"}, {"tags": []}]}))
            self.assertEqual(editor.load_memes(d), [{"id": "a", "tags": ["x"], "emozione": "", "testo": "",
                                                     "durata_utile": 1.5}])
            idx.write_text(json.dumps({"b": {"tags": ["y"], "emozione": "rabbia"}}))
            self.assertEqual(editor.load_memes(d)[0]["id"], "b")
            idx.write_text("{rotto")
            self.assertEqual(editor.load_memes(d), [])


class PlanPrompt(unittest.TestCase):
    TX = {"segments": [{"s": 0, "e": 1, "text": "ciao"}], "words": []}
    CTX = {"streamer": "tizio", "duration": 30.0, "peak": 10.0}

    def call(self, **kw):
        with mock.patch.object(editor, "ask_claude", return_value={}) as ask:
            editor.plan_clip(self.TX, self.CTX, {"game": "gta5_rp"}, **kw)
        return ask.call_args

    def test_no_video_no_memes(self):
        c = self.call()
        self.assertIsNone(c.kwargs.get("images"))
        self.assertIs(c.args[1], editor.PLAN_SCHEMA)
        self.assertNotIn("Meme library", c.args[0])
        self.assertNotIn("- meme (optional", c.args[0])
        self.assertNotIn("Whooshes and pops are added", c.args[0])          # la frase falsa e' sparita

    def test_memes_in_prompt(self):
        c = self.call(memes=Memes.LIB)
        self.assertIn("Meme library", c.args[0])
        self.assertIn("m1 | shock | sorpresa | - | 1.0", c.args[0])
        self.assertIn("meme", c.args[1]["properties"])

    def test_frames_sent(self):
        def fake_sheet(video, out, *a, **k):
            Path(out).write_bytes(b"\xff\xd8\xff\xd9")
            return out, [1.9, 5.6]
        seen = {}

        def fake_ask(prompt, schema, cfg, **kw):
            seen.update(kw, exists=Path(kw["images"][0]).exists(), prompt=prompt)
            return {}
        with mock.patch.object(editor, "plan_sheet", fake_sheet), mock.patch.object(editor, "ask_claude", fake_ask):
            editor.plan_clip(self.TX, self.CTX, {"game": "gta5_rp"}, video="raw.mp4")
        self.assertTrue(seen["exists"])
        self.assertFalse(Path(seen["images"][0]).exists())                   # cartella temporanea tolta dopo
        self.assertIn("1.9, 5.6", seen["prompt"])
        self.assertEqual(seen["step"], "plan")

    def test_sheet_labels(self):
        # il filtro fps prende l'ultimo fotogramma di ogni intervallo: etichette su quello (misurato su un video di prova)
        import numpy as np
        frames = np.zeros((8, 90, 160, 3), np.uint8)
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(editor, "_sample_frames", return_value=(frames, (1920, 1080))), \
                mock.patch.object(editor, "probe", return_value={"duration": 40.0, "fps": 4.0}):
            out, times = editor.plan_sheet("raw.mp4", Path(d) / "s.jpg")
            self.assertTrue(Path(out).exists())
        self.assertEqual(times, [4.75, 9.75, 14.75, 19.75, 24.75, 29.75, 34.75, 39.75])

    def test_sheet_failure_falls_back(self):
        with mock.patch.object(editor, "_sample_frames", side_effect=RuntimeError("ffmpeg")):
            self.assertEqual(editor.plan_sheet("nope.mp4", "x.jpg"), (None, []))


class TasteInSystemPrompt(unittest.TestCase):
    def system_for(self, step, cfg):
        fake = FakeRun()
        with mock.patch.object(editor.subprocess, "run", fake):
            editor.ask_claude("x", SCHEMA, cfg, step=step, system="extra" if step == "director" else None)
        return opt(fake.calls[-1][0], "--system-prompt")

    def test_taste(self):
        cfg = {"game": "gta6"}
        taste, know = editor.editing_taste(), editor.game_knowledge(cfg)
        self.assertTrue(taste)
        self.assertNotIn("meme", taste.lower())          # i meme si offrono solo nel prompt, se c'e' la libreria
        self.assertLess(len(taste) / 3.5, 1300)                              # ~1.000 token
        self.assertEqual(self.system_for("plan", cfg), editor.CLAUDE_SYSTEM + "\n\n" + know + "\n\n" + taste)
        self.assertEqual(self.system_for("director", cfg),
                         editor.CLAUDE_SYSTEM + "\n\n" + know + "\n\n" + taste + "\n\nextra")
        for step in ("scout", "verify", "rank", "cam"):
            self.assertNotIn(taste, self.system_for(step, cfg), step)
        self.assertEqual(self.system_for("plan", cfg), self.system_for("plan", dict(cfg)))   # identico: cache


class Degender(unittest.TestCase):
    def test_new_texts(self):
        p = engine.degender_plan({"freeze": {"t": 1, "text": "he froze"}, "context": {"text": "she is the boss"}},
                                 "Kai", "en")
        self.assertNotIn("he ", p["freeze"]["text"] + " ")
        self.assertNotIn("she", p["context"]["text"])


if __name__ == "__main__":
    unittest.main()

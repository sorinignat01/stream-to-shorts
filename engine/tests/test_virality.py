"""virality.py: punteggio 0-100 deterministico, pezzi mancanti, motivi in italiano, lettura della libreria.
Uso: .venv/bin/python -m unittest discover -s engine/tests"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import virality as V  # noqa: E402


def mom(mid, score=6, **kw):
    return {"id": mid, "start": 100, "end": 130, "score": score, "tags": [], "verified": True, **kw}


def idea(items, score=7, fmt="single", **kw):
    return {"id": "idea_1", "format": fmt, "score": score, "intro_voice": "Non ci credeva nessuno", "header": "IL *COLPO*",
            "items": items, **kw}


def it(mid, a=100, b=130):
    return {"moment": mid, "start": a, "end": b, "zoom": (a + b) / 2}


class TestViralScore(unittest.TestCase):
    def test_strong_single_is_green(self):
        ms = [mom("s:0", 9, signals={"chat": 1.0, "laugh": 0.6, "loud": 2.5})]
        r = V.viral_score(idea([it("s:0", 100, 132)], score=9), ms)
        self.assertGreaterEqual(r["score"], 70)
        self.assertEqual(V.level(r["score"]), "hi")
        self.assertEqual(r["level"], "hi")
        self.assertFalse(r["below_bar"])
        self.assertTrue(any("chat" in w for w in r["why"]))
        self.assertTrue(any("Claude" in w for w in r["why"]))

    def test_weak_is_grey(self):
        ms = [mom("s:0", 3, verified=False, signals={"chat": 0.0, "laugh": 0.0, "loud": 0.1})]
        r = V.viral_score({"id": "x", "format": "single", "score": 3, "items": [it("s:0", 0, 120)]}, ms)
        self.assertLess(r["score"], 50)
        self.assertEqual(V.level(r["score"]), "lo")
        self.assertIn("No opening hook", r["why"])

    def test_deterministic_and_bounded(self):
        ms = [mom("s:0", 7, signals={"chat": 0.5}), mom("s:1", 5, gag="pizza"), mom("s:2", 4, gag="pizza")]
        obj = idea([it("s:0"), it("s:1")], fmt="compilation")
        a, b = V.viral_score(obj, ms), V.viral_score(obj, list(reversed(ms)))
        self.assertEqual(a, b)
        self.assertIsInstance(a["score"], int)
        self.assertTrue(0 <= a["score"] <= 100)
        self.assertAlmostEqual(sum(a["parts"].values()), a["score"], delta=1.0)

    def test_claude_score_has_biggest_weight(self):
        lo = V.viral_score(idea([it("s:0")], score=4), [mom("s:0", 4)])
        hi = V.viral_score(idea([it("s:0")], score=9), [mom("s:0", 9)])
        self.assertGreater(hi["score"] - lo["score"], 30)
        self.assertEqual(max(hi["parts"], key=hi["parts"].get), "claude")

    def test_chat_peak_beats_loudness(self):
        base = idea([it("s:0")], score=6)
        chat = V.viral_score(base, [mom("s:0", 6, signals={"chat": 1.0, "laugh": 0.0, "loud": 0.0})])
        loud = V.viral_score(base, [mom("s:0", 6, signals={"chat": 0.0, "laugh": 0.0, "loud": 3.0})])
        self.assertGreater(chat["score"], loud["score"] + 5)

    def test_running_gag_bonus(self):
        one = V.viral_score(idea([it("s:0")], fmt="compilation"), [mom("s:0", gag="pizza")])
        three = V.viral_score(idea([it("s:0")], fmt="compilation"),
                              [mom("s:0", gag="pizza"), mom("s:1", gag="Pizza "), mom("s:2", gag="pizza")])
        self.assertGreater(three["score"], one["score"])
        self.assertTrue(any(w.startswith("Running gag: pizza (3") for w in three["why"]))

    def test_duration_sweet_spot(self):
        self.assertEqual(V.duration_fit(30), 1.0)
        self.assertEqual(V.duration_fit(20), 1.0)
        self.assertEqual(V.duration_fit(45), 1.0)
        self.assertLess(V.duration_fit(12), V.duration_fit(18))
        self.assertLess(V.duration_fit(80), V.duration_fit(55))
        self.assertEqual(V.duration_fit(5), 0.0)
        self.assertEqual(V.duration_fit(200), 0.0)

    def test_missing_fields_do_not_crash(self):
        for obj, ms in [({}, []), (None, None), ({"items": [{"moment": "nope"}]}, {}), ({"score": "x", "items": "bad"}, [None, 3]),
                        ({"plan": {"viral_score": None}, "duration": "?"}, [{"id": "a", "score": None, "signals": "bad"}])]:
            r = V.viral_score(obj, ms)
            self.assertTrue(0 <= r["score"] <= 100)
            self.assertIsInstance(r["why"], list)

    def test_missing_signals_are_neutral(self):
        """Una live senza chat non va giu' per forza: senza segnali decide il voto di Claude."""
        no_sig = V.viral_score(idea([it("s:0")], score=8), [mom("s:0", 8)])
        zero = V.viral_score(idea([it("s:0")], score=8), [mom("s:0", 8, signals={"chat": 0.0, "laugh": 0.0, "loud": 0.0})])
        self.assertGreater(no_sig["score"], zero["score"])
        self.assertNotIn("chat", no_sig["parts"])

    def test_clip_uses_plan_score_and_real_duration(self):
        clip = {"id": "c1", "kind": "clip", "duration": 31.0, "source": "/v/a.mp4", "source_start": 95, "source_end": 140,
                "plan": {"viral_score": 8, "hook_voice": "Guarda cosa fa", "title": "t"}}
        ms = [{**mom("s:0", 8), "_path": "/v/a.mp4"}]
        r = V.viral_score(clip, ms)
        self.assertIn("verified", r["parts"])          # legato al momento per sovrapposizione dei tempi
        self.assertIn("Ideal length (31 s)", r["why"])
        self.assertGreaterEqual(r["score"], 80)


class TestCalibration(unittest.TestCase):
    """70 = 7/10: un 7 onesto con gancio passa, un 6 (8 su 8 scartati dall'utente) no, qualunque sia il resto."""

    def clip(self, vs, hook=True, dur=28.0):
        return {"id": "c", "duration": dur, "plan": {"viral_score": vs, **({"hook_voice": "Guarda"} if hook else {})}}

    def test_seven_is_the_bar(self):
        self.assertEqual(V.BAR, 70)
        self.assertEqual(V.viral_score(self.clip(7), [])["score"], 70)
        self.assertEqual(V.viral_score(self.clip(8), [])["score"], 80)
        six = V.viral_score(self.clip(6), [])
        self.assertEqual(six["score"], 60)
        self.assertTrue(six["below_bar"])
        self.assertEqual(six["level"], "mid")
        self.assertEqual(V.level(59), "lo")

    def test_bonuses_cannot_lift_a_six_past_the_bar(self):
        ms = [{**mom("s:0", 9, gag="pizza", signals={"chat": 1.0, "laugh": 0.9}), "_path": "/v/a.mp4"},
              mom("s:1", 5, gag="pizza")]
        c = {**self.clip(6), "source": "/v/a.mp4", "source_start": 100, "source_end": 130}
        r = V.viral_score(c, ms)
        self.assertEqual(r["score"], 65)                # +3 chat +2 risate +2 gag -> tetto a +5
        self.assertEqual(r["parts"]["tetto"], -2.0)
        self.assertAlmostEqual(sum(r["parts"].values()), r["score"], delta=0.5)
        self.assertLess(r["score"], V.BAR)

    def test_no_hook_or_bad_length_drops_a_seven(self):
        self.assertEqual(V.viral_score(self.clip(7, hook=False), [])["score"], 65)
        self.assertEqual(V.viral_score(self.clip(7, dur=75), [])["score"], 67)
        self.assertEqual(V.viral_score(self.clip(7, dur=14), [])["score"], 70)   # 12-20 s ("reaction") va bene

    def test_single_capped_by_its_moment(self):
        r = V.viral_score(idea([it("s:0")], score=8), [mom("s:0", 5)])
        self.assertEqual(r["parts"]["claude"], 60.0)    # il regista dice 8, il momento verificato vale 5: max 6
        self.assertTrue(any(w.startswith("Rating capped by the moments") for w in r["why"]))

    def test_multi_item_ceiling(self):
        ms = [mom("s:0", 6), mom("s:1", 6), mom("s:2", 5), mom("s:3", 6)]
        ok = V.viral_score(idea([it(m["id"]) for m in ms], score=7, fmt="storytime"), ms)
        self.assertEqual(ok["parts"]["claude"], 70.0)   # 0.5*6 + 0.5*5.75 + 0.5 + 1 = 7.4 -> resta il 7 del regista
        weak = ms[:3] + [mom("s:3", 3)]
        r = V.viral_score(idea([it(m["id"]) for m in weak], score=7, fmt="ranking"), weak)
        self.assertLessEqual(r["parts"]["claude"], 60.0)  # un pezzo da 3 tiene la classifica a 6
        gag = ms[:3] + [mom("s:3", 3, gag="pizza"), mom("s:9", 4, gag="pizza")]
        g = V.viral_score(idea([it(m["id"]) for m in gag[:4]], score=7, fmt="compilation"), gag)
        self.assertGreater(g["parts"]["claude"], 60.0)  # ma un'occorrenza di gag ricorrente si'

    def test_dead_chat_counts_against_missing_chat_does_not(self):
        base = idea([it("s:0")], score=7)
        none = V.viral_score(base, [mom("s:0", 7)])
        dead = V.viral_score(base, [mom("s:0", 7, signals={"chat": 0.05})])
        self.assertEqual(none["score"], 70)
        self.assertEqual(dead["score"], 67)

    def test_loudness_is_ignored(self):
        a = V.viral_score(idea([it("s:0")], score=7), [mom("s:0", 7, signals={"loud": 3.0})])
        b = V.viral_score(idea([it("s:0")], score=7), [mom("s:0", 7, signals={"loud": 0.0})])
        self.assertEqual(a["score"], b["score"])

    def test_gag_clusters(self):
        rep = V.gag_clusters(["feng shui", "Cal Feng Shui", "pizza", "pizzas", "lucia money", "lucia car"])
        self.assertEqual(rep["cal feng shui"], rep["feng shui"])
        self.assertEqual(rep["pizzas"], "pizza")
        self.assertNotEqual(rep["lucia money"], rep["lucia car"])
        rep = V.gag_clusters(["lucia", "lucia money", "lucia car", "Lucias"])
        self.assertEqual(rep["lucias"], "lucia")
        self.assertEqual(rep["lucia money"], "lucia money")        # una parola sola non unisce tutto
        self.assertEqual(rep["lucia car"], "lucia car")
        r = V.viral_score(idea([it("s:0")], fmt="compilation"), [mom("s:0", gag="feng shui"), mom("s:1", gag="cal feng shui")])
        self.assertTrue(any(w.startswith("Running gag: feng shui (2") for w in r["why"]))


class TestGates(unittest.TestCase):
    def test_bar_never_below_seven(self):
        self.assertEqual(V.bar_for(None), 70)
        self.assertEqual(V.bar_for({"min_viral_score": 5}), 70)
        self.assertEqual(V.bar_for({"min_viral_score": 8}), 80)
        self.assertEqual(V.bar_for({"min_viral_score": "x"}), 70)

    def test_gate_ideas(self):
        ms = [mom("s:0", 7), mom("s:1", 6), mom("s:2", 4), mom("s:3", 6)]
        good = idea([it("s:0")], score=7, id="a")
        low_own = idea([it("s:0")], score=6, id="b")
        inflated = idea([it("s:1")], score=9, id="c")         # singolo da 6 votato 9 dal regista: vale 7 al massimo
        bad_multi = idea([it("s:1"), it("s:2"), it("s:3")], score=7, fmt="ranking", id="d")
        keep, drop = V.gate_ideas([good, low_own, inflated, bad_multi, "junk"], ms, {"min_viral_score": 7})
        self.assertEqual([i["id"] for i in keep], ["a", "c"])
        self.assertEqual({i["id"] for i in drop}, {"b", "d"})
        self.assertTrue(all(i["drop_why"].startswith("below 7") for i in drop))
        self.assertTrue(all(i["viral"] >= 70 for i in keep))
        self.assertTrue(V.passes(good, ms))
        self.assertFalse(V.passes(bad_multi, ms))
        keep8, _ = V.gate_ideas([good, inflated], ms, {"min_viral_score": 8})
        self.assertEqual(keep8, [])

    def test_plan_score(self):
        plan = {"viral_score": 7, "keep": True, "hook_voice": "Ma che fa", "segments": [[10, 25], {"start": 30, "end": 42}]}
        r = V.plan_score(plan)
        self.assertEqual(r["score"], 70)
        self.assertIn("Ideal length (27 s)", r["why"])
        self.assertTrue(V.plan_score({**plan, "viral_score": 6})["below_bar"])
        self.assertLess(V.plan_score({**plan, "hook_voice": ""})["score"], 70)
        self.assertEqual(V.plan_score(None)["score"], 0)


class TestLibrary(unittest.TestCase):
    def test_score_library_and_cli(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d, "library", "sources", "S1")
            src.mkdir(parents=True)
            (src / "source.json").write_text(json.dumps({"sid": "S1", "streamer": "pac", "path": "/v/a.mp4",
                                                         "moments": [mom("S1:0", 7)]}))
            Path(d, "library", "ideas.json").write_text(json.dumps([idea([it("S1:0")])]))
            cdir = Path(d, "clips", "C1")
            cdir.mkdir(parents=True)
            (cdir / "clip.json").write_text(json.dumps({"id": "C1", "idea": "idea_1", "duration": 33,
                                                        "items": [{"source": "/v/a.mp4", "start": 100, "end": 130}],
                                                        "plan": {"viral_score": 7}}))
            Path(d, "clips", "broken").mkdir()
            Path(d, "clips", "broken", "clip.json").write_text("{not json")
            res = V.score_library(d)
            self.assertIn("idea_1", res["ideas"])
            self.assertIn("C1", res["clips"])
            self.assertIn("verified", res["clips"]["C1"]["parts"])
            out = subprocess.run([sys.executable, str(Path(V.__file__)), "--data", d, "--config", "ignored.json"],
                                 capture_output=True, text=True, check=True).stdout
            ev = json.loads(out.strip().splitlines()[-1])
            self.assertEqual(ev["event"], "virality")
            self.assertEqual(ev["clips"]["C1"]["score"], res["clips"]["C1"]["score"])
            self.assertEqual(ev["bar"], 70)
            Path(d, "cfg.json").write_text(json.dumps({"min_viral_score": 8}))
            out = subprocess.run([sys.executable, str(Path(V.__file__)), "--data", d, "--config", str(Path(d, "cfg.json"))],
                                 capture_output=True, text=True, check=True).stdout
            self.assertEqual(json.loads(out.strip().splitlines()[-1])["bar"], 80)


class TestBarFixes(unittest.TestCase):
    def test_bonus_never_lifts_sub7_base_over_bar(self):
        import virality
        ms = [{"id": f"s:{k}", "score": 5, "verified": True, "gag": "feng shui", "signals": {"chat": 0.9}} for k in range(3)]
        idea = {"format": "compilation", "score": 8, "intro_voice": "guarda qui",
                "items": [{"moment": m["id"], "start": 0, "end": 10} for m in ms]}
        r = virality.viral_score(idea, ms)
        self.assertLess(r["score"], 70)
        self.assertTrue(r["below_bar"])
        keep, drop = virality.gate_ideas([idea], ms)
        self.assertEqual(keep, [])

    def test_reaction_seven_without_hook_passes(self):
        import virality
        plan = {"viral_score": 7, "keep": True, "style": "reaction", "hook_voice": "", "title": "x",
                "segments": [{"start": 0, "end": 15}]}
        self.assertGreaterEqual(virality.plan_score(plan)["score"], 70)

    def test_short_raw_cut_scored_after_clamp(self):
        import virality
        plan = {"viral_score": 7, "keep": True, "hook_voice": "eh", "segments": [{"start": 0, "end": 9}]}
        self.assertGreaterEqual(virality.plan_score(plan)["score"], 70)


if __name__ == "__main__":
    unittest.main()

"""Gioco configurato (cfg 'game'): scheda giusta nel system prompt, nome e hashtag coerenti, niente 'GTA 6' fisso."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import editor  # noqa: E402
import engine  # noqa: E402
from test_ask_claude import SCHEMA, FakeRun, opt  # noqa: E402


class GameSelection(unittest.TestCase):
    def test_game_key(self):
        self.assertEqual(editor.game_key({}), "gta5_rp")                      # etichetta predefinita "GTA RP"
        self.assertEqual(editor.game_key({"game": "auto", "game_label": "GTA RP"}), "gta5_rp")
        self.assertEqual(editor.game_key({"game": "auto", "game_label": "GTA 6"}), "gta6")
        self.assertEqual(editor.game_key({"game": "auto", "game_label": "GTA V"}), "gta5_rp")
        self.assertEqual(editor.game_key({"game": "gta6", "game_label": "GTA RP"}), "gta6")
        self.assertEqual(editor.game_key({"game": "gta5_rp", "game_label": "GTA 6"}), "gta5_rp")
        self.assertEqual(editor.game_key({"game": "boh", "game_label": "GTA 6"}), "gta6")

    def test_tags_and_label(self):
        rp = {"game": "auto", "game_label": "GTA RP"}
        six = {"game": "gta6", "game_label": "GTA RP"}           # 'game' esplicito vince sull'etichetta
        self.assertEqual(engine.game_tags(rp), "#gtarp #gta5 #gta")
        self.assertEqual(engine.game_tags(six), "#gta6 #gtavi #gta")
        self.assertEqual(engine.game_label(rp), "GTA RP")
        self.assertEqual(engine.game_label(six), "GTA 6")
        self.assertNotIn("gta6", engine.game_tags({"game": "gta5_rp", "game_label": "GTA 6"}))
        self.assertEqual(engine.game_label({"game": "gta5_rp", "game_label": "GTA 6"}), "GTA RP")

    def test_knowledge_files(self):
        for k in ("gta6", "gta5_rp"):
            txt = editor.game_knowledge({"game": k})
            self.assertTrue(txt)
            self.assertLess(len(txt) / 3.5, 1600, k)               # ~1.500 token al massimo
        self.assertIn("Jason", editor.game_knowledge({"game": "gta6"}))
        self.assertIn("FiveM", editor.game_knowledge({"game": "auto", "game_label": "GTA RP"}))
        self.assertIs(editor.game_knowledge({"game": "gta6"}), editor.game_knowledge({"game": "gta6"}))  # in cache


class KnowledgeInjection(unittest.TestCase):
    def system_for(self, step, cfg):
        fake = FakeRun()
        with mock.patch.object(editor.subprocess, "run", fake):
            editor.ask_claude("x", SCHEMA, cfg, step=step)
        return opt(fake.calls[-1][0], "--system-prompt")

    def test_steps(self):
        cfg = {"game": "gta6"}
        know = editor.game_knowledge(cfg)
        for step in ("scout", "verify", "director", "plan", "rank"):
            s = self.system_for(step, cfg)
            self.assertTrue(s.startswith(editor.CLAUDE_SYSTEM + "\n\n" + know), step)
        self.assertEqual(self.system_for("cam", cfg), editor.CLAUDE_SYSTEM)
        self.assertNotIn("Leonida", self.system_for("scout", {"game": "gta5_rp"}))

    def test_byte_identical(self):
        cfg = {"game": "gta5_rp"}
        self.assertEqual(self.system_for("scout", cfg), self.system_for("scout", dict(cfg)))
        self.assertEqual(self.system_for("scout", cfg), self.system_for("verify", cfg))

    def test_plan_prompt_uses_game(self):
        tx = {"segments": [{"s": 0, "e": 1, "text": "ciao"}], "words": []}
        ctx = {"streamer": "tizio", "duration": 30.0, "peak": 10.0}
        for cfg, want, avoid in (({"game": "gta5_rp"}, "#gtarp #gta5 #gta", "#gta6"),
                                 ({"game": "gta6"}, "#gta6 #gtavi #gta", "#gtarp")):
            with mock.patch.object(editor, "ask_claude", return_value={}) as ask:
                editor.plan_clip(tx, ctx, cfg)
            prompt = ask.call_args[0][0] + "\n" + (ask.call_args.kwargs.get("system") or "")
            self.assertIn(want, prompt)
            self.assertNotIn(avoid, prompt)
        self.assertNotIn("GTA 6", editor.plan_clip.__code__.co_consts)


class PerStreamerGame(unittest.TestCase):
    """Il "Gioco" scelto per lo streamer nell'app (writeConfig -> cfg streamers[].game) arriva ai prompt."""
    CFG = {"game": "auto", "game_label": "GTA RP", "streamers": [
        {"name": "streamer_one", "url": "u1", "game": "gta6"}, {"name": "streamer_two", "url": "u2"},
        {"name": "Kai", "url": "u3", "game": "gta5_rp"}]}

    def test_cfg_for(self):
        c = engine.cfg_for(self.CFG, ["Streamer_One"])
        self.assertEqual(editor.game_key(c), "gta6")
        self.assertEqual(engine.game_label(c), "GTA 6")
        self.assertIn("GTA VI", editor.game_knowledge(c))
        self.assertIs(engine.cfg_for(self.CFG, ["streamer_two"]), self.CFG)                     # niente scelta: generale
        self.assertIs(engine.cfg_for(self.CFG, ["streamer_one", "kai"]), self.CFG)   # giochi diversi: generale
        self.assertIs(engine.cfg_for(self.CFG, ["streamer_one", "streamer_two"]), self.CFG)
        self.assertEqual(editor.game_key(engine.cfg_for(self.CFG, ["kai", "Kai"])), "gta5_rp")


if __name__ == "__main__":
    unittest.main()

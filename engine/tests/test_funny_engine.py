"""Segnale risate nel motore: testo per lo scout, segnali per momento, candidati dai picchi della chat, chat del monitor."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine  # noqa: E402


def fz_with(score_peaks, n=1200, has_chat=True, chat=None):
    s = np.zeros(n, np.float32)
    for a, b, v in score_peaks:
        s[a:b] = v
    return {"score": s, "chat": chat if chat is not None else np.zeros(n, np.float32), "laugh": np.zeros(n, np.float32),
            "laugh_prob": np.zeros(n, np.float32), "has_chat": has_chat, "has_laugh_model": False}


class FunnyText(unittest.TestCase):
    def test_lists_only_peaks_inside_block(self):
        chat = np.zeros(1200, np.float32)
        chat[100:110] = np.log1p(6.0)            # 6x la norma
        chat[700:705] = np.log1p(3.5)
        fz = fz_with([(100, 110, 0.6), (700, 705, 0.6)], chat=chat)
        self.assertEqual(engine._funny_text(fz, 0, 600), "100-110s (chat laughs x6.0 usual)")
        self.assertEqual(engine._funny_text(fz, 540, 1140), "700-705s (chat laughs x3.5 usual)")
        self.assertEqual(engine._funny_text(fz, 800, 1100), "")

    def test_label_without_chat_and_none(self):
        fz = fz_with([(100, 110, 0.7)], has_chat=False)
        fz["laugh_prob"][105] = 0.31
        self.assertEqual(engine._funny_text(fz, 0, 600), "100-110s (audio laughter p=0.31)")
        self.assertEqual(engine._funny_text(None, 0, 600), "")
        self.assertEqual(engine._funny_text(fz_with([(100, 110, 0.5)]), 0, 600), "")   # sotto soglia

    def test_signals(self):
        chat = np.zeros(1200, np.float32)
        chat[105] = np.log1p(6.0)
        fz = fz_with([], chat=chat)
        za = np.zeros(1200, np.float32)
        za[100] = 2.5
        sig = engine.moment_signals(fz, za, 90, 120)
        self.assertEqual(sig, {"chat": 1.0, "loud": 2.5})
        self.assertEqual(engine.signals_text(sig), "signals: chat 1.00 · loud 2.5")
        self.assertNotIn("chat", engine.moment_signals(fz_with([], has_chat=False), za, 90, 120))
        self.assertEqual(engine.signals_text({}), "")


class ChatRescue(unittest.TestCase):
    def test_uncovered_peaks_become_candidates(self):
        fz = fz_with([(100, 110, 0.8), (400, 405, 0.9), (800, 810, 0.7)])
        scouted = [{"start": 380, "end": 420}]
        out = engine.chat_rescue(fz, scouted, 1200, cap=6)
        self.assertEqual([(m["start"], m["end"]) for m in out], [(80.0, 116.0), (780.0, 816.0)])
        self.assertTrue(all(m["origin"] == "chat_peak" for m in out))

    def test_cap_keeps_strongest_and_no_chat_no_rescue(self):
        fz = fz_with([(100, 110, 0.7), (400, 405, 0.95), (800, 810, 0.8)])
        out = engine.chat_rescue(fz, [], 1200, cap=2)
        self.assertEqual([m["start"] for m in out], [380.0, 780.0])
        self.assertEqual(engine.chat_rescue(fz_with([(100, 110, 0.9)], has_chat=False), [], 1200), [])
        self.assertEqual(engine.chat_rescue(None, [], 1200), [])

    def test_window_clamped(self):
        fz = fz_with([(5, 200, 0.9)], n=300)
        (m,) = engine.chat_rescue(fz, [], 300)
        self.assertLessEqual(m["end"] - m["start"], 90)
        self.assertEqual(m["end"], 206.0)


class LiveChat(unittest.TestCase):
    def test_monitor_chat_converted_relative_to_first_part(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "meta.json").write_text(json.dumps({"started": 1000.0}))
            (d / "chunks.csv").write_text("chunk_0001.ts,600.0,1200.0\nchunk_0002.ts,1200.0,1800.0\n")
            rows = [{"t": 1500.0, "m": "early"}, {"t": 1700.0, "m": "KEKW"}, {"t": 1800.5, "m": "LUL x"}]
            (d / "chat.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
            out = engine.live_chat_to_jsonl(d, [str(d / "chunk_0001.ts"), str(d / "chunk_0002.ts")])
            got = [json.loads(x) for x in Path(out).read_text().splitlines()]
            self.assertEqual([(g["t"], g["text"]) for g in got], [(100.0, "KEKW"), (200.5, "LUL x")])
            self.assertIsNone(engine.live_chat_to_jsonl(d, []))


class BlockFailures(unittest.TestCase):
    """Un blocco di scout o di verifica che fallisce: block_error per blocco, blocks_failed a fine fase, con sid/src/streamer."""

    def run_scout(self, fail_step):
        events = []
        ctx = {"sid": "S1", "streamer": "peanut", "src": "/x/video.mp4"}
        chat = np.zeros(700, np.float32)
        chat[560:570] = np.log1p(6.0)
        fz = fz_with([(560, 570, 0.6)], n=700, chat=chat)

        def fake_ask(prompt, schema, cfg, step, **kw):
            if step == fail_step:
                raise RuntimeError("Claude CLI exited 1: rate limit\nmore text")
            if step == "scout":
                return {"moments": [{"start": 10, "end": 30, "score": 6, "why": "w", "summary": "s", "tags": [], "gag": ""}]}
            return {"moments": []}
        tx = {"segments": [{"s": 1, "e": 2, "text": "hi"}], "words": []}
        with mock.patch.object(engine, "emit", lambda ev, **kw: events.append({"event": ev, **kw})), \
                mock.patch.object(engine, "ask", fake_ask), \
                mock.patch.object(engine, "funny_signal", lambda *a, **k: fz), \
                mock.patch.object(engine.detect, "audio_db_per_second", lambda p: np.zeros(700)), \
                mock.patch.object(engine, "_sheet", lambda *a, **k: a[3]):
            out = engine.scout_moments("/x/video.mp4", 700, tx, "peanut", {"claude_parallel": 1}, ctx)
        return events, out

    def test_scout_failure_events(self):
        events, out = self.run_scout("scout")
        be = [e for e in events if e["event"] == "block_error"]
        bf = [e for e in events if e["event"] == "blocks_failed"]
        self.assertEqual(len(be), 2)          # 700 s = 2 blocchi (0-600, 540-700)
        self.assertEqual(be[0]["stage"], "scelta momenti")
        self.assertEqual(be[0]["block"], "0:00-10:00")
        self.assertEqual(bf, [{"event": "blocks_failed", "stage": "scout", "failed": 2, "total": 2,
                               "reason": "Claude CLI exited 1: rate limit more text", "sid": "S1", "streamer": "peanut",
                               "src": "/x/video.mp4"}])
        q = [e for e in events if e["event"] == "quality"]
        self.assertEqual(q, [{"event": "quality", "funny_chat": True, "funny_audio": False, "sid": "S1",
                              "streamer": "peanut", "src": "/x/video.mp4"}])

    def test_verify_failure_drops_chat_peak(self):
        events, out = self.run_scout("verify")
        bf = [e for e in events if e["event"] == "blocks_failed"]
        self.assertEqual([(e["stage"], e["failed"], e["total"]) for e in bf], [("verifica", 1, 1)])
        self.assertEqual([e["stage"] for e in events if e["event"] == "block_error"], ["verifica"])
        # lo scout resta, il candidato dalla chat (senza descrizione) no
        self.assertEqual([(m["start"], m.get("origin")) for m in out], [(10, None)])
        self.assertIn("signals", out[0])

    def test_no_failure_no_event(self):
        events, out = self.run_scout(None)
        self.assertFalse([e for e in events if e["event"] in ("block_error", "blocks_failed")])


class Parallel(unittest.TestCase):
    def test_claude_parallel_clamped(self):
        seen = []

        def fn(x):
            seen.append(x)
            time.sleep(0.01)
            return x * 2
        self.assertEqual(engine._parallel(fn, [1, 2, 3], {"claude_parallel": 99}), [2, 4, 6])
        self.assertEqual(engine._parallel(fn, [1, 2], {"claude_parallel": 0}), [2, 4])
        self.assertEqual(engine._parallel(fn, [1], {"claude_parallel": "x"}), [2])


if __name__ == "__main__":
    unittest.main()

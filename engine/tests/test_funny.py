"""funny.py: punteggio chat, degrado senza modello, picchi. Niente rete, niente modello vero.
Uso: .venv/bin/python -m unittest discover -s engine/tests"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import funny  # noqa: E402


def write_chat(path, rows):
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")


def synthetic_chat(duration=600, burst_at=305, seed=0):
    """Chat di fondo (1 msg/s, risate rare) + un'esplosione di KEKW tra burst_at e burst_at+6."""
    rng = np.random.default_rng(seed)
    rows = []
    for t in range(duration):
        rows.append({"t": t + rng.random(), "user": f"u{t % 50}", "text": "ok" if rng.random() > 0.05 else "lol LUL",
                     "emotes": []})
    for k in range(80):
        t = burst_at + 6 * k / 80
        rows.append({"t": t, "user": f"b{k}", "text": rng.choice(["KEKW", "OMEGALUL KEKW", "hahaha", "😂😂", "xD"]),
                     "emotes": []})
    rows.sort(key=lambda r: r["t"])
    return rows


class NoModel:
    """Fa finta che torch / panns non siano installati."""

    def __enter__(self):
        self._saved = dict(funny._MODEL)
        funny._MODEL.update(net=None, device=None, idx=None, tried=False, err=None)
        real_import = __import__

        def fake_import(name, *a, **kw):
            if name.split(".")[0] in ("torch", "panns_inference"):
                raise ImportError(f"No module named {name!r}")
            return real_import(name, *a, **kw)

        self._p = mock.patch("builtins.__import__", fake_import)
        self._p.start()
        return self

    def __exit__(self, *exc):
        self._p.stop()
        funny._MODEL.clear()
        funny._MODEL.update(self._saved)


class ChatScore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_burst_peaks_about_lag_seconds_earlier(self):
        p = self.dir / "chat.jsonl"
        write_chat(p, synthetic_chat(600, burst_at=305))
        s = funny.chat_score(str(p), 600)
        self.assertEqual(len(s), 600)
        peak = int(np.argmax(s))
        # esplosione 305..311 -> centro 308, meno 5 s di ritardo della chat = ~303
        self.assertLessEqual(abs(peak - 303), 3, peak)
        self.assertGreater(s[peak], 3 * np.median(s))

    def test_custom_lag_and_tokens(self):
        p = self.dir / "chat.jsonl"
        rows = synthetic_chat(600, burst_at=305)
        for r in rows:
            r["text"] = r["text"].replace("KEKW", "pagliaccio").replace("OMEGALUL", "pagliaccio")
        write_chat(p, rows)
        s = funny.chat_score(str(p), 600, {"chat_lag_s": 10, "laugh_tokens": ["Pagliaccio"]})
        self.assertLessEqual(abs(int(np.argmax(s)) - 298), 3)

    def test_missing_file_gives_zeros(self):
        s = funny.chat_score(str(self.dir / "nope.jsonl"), 120.4)
        self.assertEqual(len(s), 121)
        self.assertFalse(s.any())
        self.assertFalse(funny.chat_score(None, 10).any())

    def test_too_few_messages_gives_zeros(self):
        p = self.dir / "chat.jsonl"
        write_chat(p, [{"t": i, "user": "a", "text": "KEKW", "emotes": []} for i in range(5)])
        self.assertFalse(funny.chat_score(str(p), 60).any())

    def test_token_matching_is_whole_word(self):
        self.assertEqual(funny._laugh_count("KEKW lmao Ahahah JAJAJA xd 💀", set()), 3)  # tetto per messaggio
        self.assertEqual(funny._laugh_count("ahahah", set()), 1)
        self.assertEqual(funny._laugh_count("jajaja", set()), 1)
        self.assertEqual(funny._laugh_count("XDD", set()), 1)
        self.assertEqual(funny._laugh_count("pepeLaugh", set()), 1)
        self.assertEqual(funny._laugh_count("lullaby mexd haha?", set()), 1)
        self.assertEqual(funny._laugh_count("ciao a tutti", set()), 0)


class NoLaughModel(unittest.TestCase):
    def test_no_torch_never_raises(self):
        with tempfile.TemporaryDirectory() as td:
            media = os.path.join(td, "a.mp4")
            Path(media).write_bytes(b"not a video")
            chat = os.path.join(td, "chat.jsonl")
            write_chat(chat, synthetic_chat(400, burst_at=200))
            with NoModel():
                self.assertIsNone(funny.load_model(auto_download=False))
                z = funny.laugh_score(media, 400)
                self.assertEqual(len(z), 400)
                self.assertFalse(z.any())
                r = funny.funny_per_second(media, 400, chat_path=chat)
                self.assertFalse(r["has_laugh_model"])
                self.assertTrue(r["has_chat"])
                self.assertEqual(len(r["score"]), 400)
                self.assertTrue(0 <= r["score"].min() and r["score"].max() <= 1)
                self.assertGreater(int(np.argmax(r["score"])), 190)
                # solo chat: il tetto e' 0.6, quindi thr=0.6 scatta solo con chat >= 5x la norma
                pk = funny.peaks(r["score"])
                self.assertEqual(len(pk), 1)
                self.assertTrue(190 <= pk[0][0] <= 205, pk)
                r2 = funny.funny_per_second(os.path.join(td, "missing.mp4"), 30)
                self.assertFalse(r2["score"].any())
                self.assertFalse(os.path.exists(media + ".laugh.npy"))  # niente cache di zeri

    def test_cache_is_used_and_z_scored(self):
        with tempfile.TemporaryDirectory() as td:
            media = os.path.join(td, "a.mp4")
            prob = np.full(400, 0.005, np.float32)
            prob[150:154] = 0.6
            np.save(media + ".laugh.npy", prob)
            with NoModel():  # la cache basta: il modello non viene nemmeno cercato
                z = funny.laugh_score(media, 400)
                r = funny.funny_per_second(media, 400)
            self.assertTrue(r["has_laugh_model"])
            self.assertTrue(150 <= int(np.argmax(z)) < 154)
            self.assertEqual(funny.peaks(r["score"]), [(150, 154, 1.0)])


class Peaks(unittest.TestCase):
    def test_merge_and_threshold(self):
        s = np.zeros(200)
        s[10:13] = 0.7
        s[25:27] = 0.9      # 12 s dopo: unito al primo
        s[100:105] = 0.65   # separato
        s[150] = 0.5        # sotto soglia
        self.assertEqual(funny.peaks(s, thr=0.6, min_gap=20), [(10, 27, 0.9), (100, 105, 0.65)])
        self.assertEqual(funny.peaks(np.zeros(10)), [])
        self.assertEqual(funny.peaks([]), [])


class ChatParsing(unittest.TestCase):
    def test_twitch_rows_relative_to_start(self):
        js = {"comments": [
            {"content_offset_seconds": 3601, "commenter": {"display_name": "A"},
             "message": {"body": "KEKW lol", "fragments": [{"text": "KEKW", "emoticon": {"emoticon_id": "1"}},
                                                           {"text": " lol", "emoticon": None}]}},
            {"content_offset_seconds": 3500, "commenter": {"display_name": "B"}, "message": {"body": "early"}},
        ]}
        rows = funny._twitch_rows(js, 3600, 3720)
        self.assertEqual(rows, [{"t": 1.0, "user": "A", "text": "KEKW lol", "emotes": ["KEKW"]}])

    def test_youtube_rows(self):
        line = json.dumps({"replayChatItemAction": {"videoOffsetTimeMsec": "12500", "actions": [{
            "addChatItemAction": {"item": {"liveChatTextMessageRenderer": {
                "authorName": {"simpleText": "Bob"},
                "message": {"runs": [{"text": "ahahah "}, {"emoji": {"emojiId": "😂", "shortcuts": [":joy:"]}}]}}}}}]}})
        rows = funny._youtube_rows([line], 10, None)
        self.assertEqual(rows, [{"t": 2.5, "user": "Bob", "text": "ahahah 😂", "emotes": [":joy:"]}])

    def test_twitch_id(self):
        self.assertEqual(funny._twitch_id("https://www.twitch.tv/videos/2931680211"), "2931680211")
        self.assertEqual(funny._twitch_id("v2931680211"), "2931680211")
        self.assertIsNone(funny._twitch_id("https://www.youtube.com/watch?v=abc"))

    def test_unsupported_url_returns_none(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertIsNone(funny.download_chat("https://example.com/x", os.path.join(td, "c.jsonl")))


if __name__ == "__main__":
    unittest.main()

"""Libreria dei meme (memes.py): indice, import con ffprobe e limite di 10 s, etichette da Claude (finto), rimozione.
Uso: .venv/bin/python -m unittest discover -s engine/tests"""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import editor  # noqa: E402
import memes  # noqa: E402

TAGS = {"tags": ["Shock", "shock", " facepalm "], "emozione": "stupore", "testo": "no way", "durata_utile": 1.4}


def make_video(path, secs, audio=True):
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s=64x64:r=10:d={secs}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=f=300:d={secs}", "-c:a", "aac"]
    subprocess.run(cmd + ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-shortest", str(path)],
                   check=True, capture_output=True)
    return path


class Index(unittest.TestCase):
    def test_ids(self):
        self.assertEqual(memes.meme_id("Ma Che Dici?! (HD)", set()), "ma-che-dici-hd")
        self.assertEqual(memes.meme_id("ma che dici", {"ma-che-dici", "ma-che-dici-2"}), "ma-che-dici-3")
        self.assertEqual(memes.meme_id("???", set()), "meme")
        self.assertEqual(memes.name_tags("john_cena-shock 2023"), ["john", "cena", "shock"])

    def test_roundtrip_readable_by_editor(self):
        with tempfile.TemporaryDirectory() as data:
            self.assertEqual(memes.load_index(data), [])
            memes.save_index(data, [{"id": "a", "file": "a.mp4", "tags": ["x"], "emozione": "gioia", "testo": "",
                                     "durata_utile": 1.2}, {"nope": 1}])
            self.assertEqual([m["id"] for m in memes.load_index(data)], ["a"])
            self.assertEqual(editor.load_memes(data)[0]["durata_utile"], 1.2)
            self.assertEqual(list((Path(data) / "memes").glob("*.tmp")), [])
            (Path(data) / "memes" / "index.json").write_text("{rotto")
            self.assertEqual(memes.load_index(data), [])
            (Path(data) / "memes" / "index.json").write_text(json.dumps({"b": {"tags": []}}))
            self.assertEqual(memes.load_index(data), [{"id": "b", "tags": []}])

    def test_sanitize_tags(self):
        t = memes.sanitize_tags(TAGS, 1.0)
        self.assertEqual(t["tags"], ["shock", "facepalm"])
        self.assertEqual(t["durata_utile"], 1.0)                 # mai oltre la durata del meme
        self.assertEqual(memes.sanitize_tags({}, 5.0, ["a"]), {"tags": ["a"], "emozione": "", "testo": "",
                                                               "durata_utile": 2.0})


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "serve ffmpeg")
class AddRemove(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data = self.root / "data"

    def tearDown(self):
        self.tmp.cleanup()

    def test_add_tags_and_remove(self):
        src = make_video(self.root / "Che Shock.mp4", 2)
        heard = mock.Mock(return_value={"segments": [{"text": "no way"}]})
        with mock.patch.object(editor, "ask_claude", return_value=TAGS) as ask:
            m = memes.add_meme(src, self.data, {}, transcribe=heard)
        self.assertEqual(ask.call_count, 1)
        kw = ask.call_args.kwargs
        self.assertEqual(kw["step"], "meme_tag")
        self.assertEqual(len(kw["images"]), 3)
        self.assertIn("no way", ask.call_args.args[0])
        self.assertTrue(all(not Path(p).exists() for p in kw["images"]))      # fotogrammi temporanei cancellati
        self.assertEqual(m["id"], "che-shock")
        self.assertEqual(m["tags"], ["shock", "facepalm"])
        self.assertTrue((self.data / "memes" / "che-shock.mp4").exists())
        self.assertEqual([x["id"] for x in editor.load_memes(self.data)], ["che-shock"])
        self.assertEqual(memes.STEP, "meme_tag")
        self.assertEqual(editor.STEP_DEFAULTS["meme_tag"], "sonnet")
        # stesso nome: id nuovo, il primo resta
        with mock.patch.object(editor, "ask_claude", return_value=TAGS):
            m2 = memes.add_meme(src, self.data, {})
        self.assertEqual(m2["id"], "che-shock-2")
        self.assertEqual(len(memes.list_memes(self.data)), 2)
        self.assertTrue(memes.remove_meme(self.data, "che-shock"))
        self.assertFalse((self.data / "memes" / "che-shock.mp4").exists())
        self.assertEqual([x["id"] for x in memes.list_memes(self.data)], ["che-shock-2"])
        self.assertFalse(memes.remove_meme(self.data, "che-shock"))

    def test_claude_failure_keeps_meme(self):
        src = make_video(self.root / "epic_fail.mp4", 1, audio=False)
        with mock.patch.object(editor, "ask_claude", side_effect=RuntimeError("claude giu'")):
            m = memes.add_meme(src, self.data, {}, transcribe=mock.Mock(side_effect=AssertionError("niente audio")))
        self.assertEqual(m["tags"], ["epic", "fail"])
        self.assertFalse(m["audio"])
        self.assertEqual(memes.load_index(self.data)[0]["id"], "epic-fail")

    def test_rejects_long_and_broken(self):
        long_ = make_video(self.root / "lungo.mp4", 11, audio=False)
        bad = self.root / "rotto.mp4"
        bad.write_bytes(b"non e' un video")
        with mock.patch.object(editor, "ask_claude") as ask:
            for f in (long_, bad, self.root / "manca.mp4"):
                with self.assertRaises(ValueError):
                    memes.add_meme(f, self.data, {})
        ask.assert_not_called()
        self.assertEqual(memes.load_index(self.data), [])
        self.assertFalse((self.data / "memes").exists() and any((self.data / "memes").iterdir()))

    def test_non_mp4_is_converted(self):
        src = make_video(self.root / "clip.mov", 1)
        with mock.patch.object(editor, "ask_claude", return_value=TAGS):
            m = memes.add_meme(src, self.data, {})
        out = self.data / "memes" / f"{m['id']}.mp4"
        self.assertTrue(memes.validate(out)["audio"])
        self.assertEqual(m["file"], "clip.mp4")


if __name__ == "__main__":
    unittest.main()

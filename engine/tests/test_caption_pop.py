"""Pop dei sottotitoli: con pop i fotogrammi piu' grandi, con anim 'none' una sola immagine per parola."""
import copy
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import editor  # noqa: E402


class CaptionPop(unittest.TestCase):
    WORDS = [{"w": "ciao", "s": 0.5, "e": 1.0}, {"w": "mondo", "s": 1.2, "e": 1.8}]

    def entries(self, anim):
        with tempfile.TemporaryDirectory() as d:
            lst = editor.make_caption_track(copy.deepcopy(self.WORDS), 3.0, Path(d), anim=anim)
            lines = lst.read_text().splitlines()
            files = [Path(ln.split("'")[1]).name for ln in lines if ln.startswith("file")]
            durs = [float(ln.split()[1]) for ln in lines if ln.startswith("duration")]
            from PIL import Image
            sizes = {Path(f).name: Image.open(f).getbbox() for f in Path(d).glob("cap_*.png")}
        return files, durs, sizes

    def test_pop_frames(self):
        files, durs, sizes = self.entries("pop")
        caps = [f for f in files[:-1] if f.startswith("cap_")]
        self.assertEqual(len(caps), 2 * (len(editor.POP_STEPS) + 1))
        self.assertAlmostEqual(durs[1], editor.FRAME, places=3)                  # primo fotogramma del pop
        self.assertAlmostEqual(sum(durs), 3.0, places=3)
        # il pop e' piu' grande ma con lo stesso centro (stessa posizione dei sottotitoli)
        big, norm = sizes[caps[0]], sizes[caps[len(editor.POP_STEPS)]]
        self.assertGreater(big[2] - big[0], norm[2] - norm[0])
        self.assertAlmostEqual((big[0] + big[2]) / 2, (norm[0] + norm[2]) / 2, delta=3)
        self.assertAlmostEqual((big[1] + big[3]) / 2, (norm[1] + norm[3]) / 2, delta=6)

    def test_none_has_no_pop(self):
        files, durs, _ = self.entries("none")
        self.assertEqual(len([f for f in files[:-1] if f.startswith("cap_")]), 2)
        self.assertAlmostEqual(sum(durs), 3.0, places=3)

    def test_default_argument(self):
        with tempfile.TemporaryDirectory() as d:
            a = editor.make_caption_track(copy.deepcopy(self.WORDS), 3.0, Path(d)).read_text()
        files, durs, _ = self.entries("pop")
        self.assertEqual(len([ln for ln in a.splitlines() if ln.startswith("duration")]), len(durs))




if __name__ == "__main__":
    unittest.main()

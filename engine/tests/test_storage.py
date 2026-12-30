import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import storage  # noqa: E402

MB = 1024 ** 2


def put(p, size=0, age=None, text=None):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    if text is not None:
        p.write_text(text, encoding="utf-8")
    else:
        with open(p, "wb") as f:
            f.truncate(size)
    if age:
        t = time.time() - age
        os.utime(p, (t, t))
    return p


def age_dir(d, age):
    t = time.time() - age
    for f in Path(d).rglob("*"):
        os.utime(f, (t, t))
    os.utime(d, (t, t))


class StorageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name) / "data"
        r = self.data / "recordings" / "demo"
        # in corso, in attesa, pezzo vuoto, fallita per disco pieno, gia' in libreria
        put(r / "active" / "chunk_0000.ts", 50 * MB)
        put(r / "pending" / "chunk_0000.ts", 40 * MB); put(r / "pending" / "full.mp4", 10 * MB)
        put(r / "frag" / "chunk_0000.ts", 1 * MB)
        put(r / "failed" / "chunk_0000.ts", 40 * MB); put(r / "failed" / ".recover_failed", text="[Errno 28] No space left on device")
        put(r / "failed" / "full.mp4", 10 * MB)
        put(r / "ingesting" / "chunk_0000.ts", 40 * MB); put(r / "ingesting" / "full.mp4", 40 * MB)
        put(r / "done" / "chunk_0000.ts", 40 * MB); put(r / "done" / ".ingested", text="1")
        for n in ("pending", "frag", "failed", "done", "ingesting"):
            age_dir(r / n, 3600)
        put(r / "ingesting" / ".ingesting", text="1")
        c = self.data / "clips"
        put(c / "old" / "raw.mp4", 20 * MB); put(c / "old" / "final.mp4", 5 * MB)
        put(c / "old" / "clip.json", text=json.dumps({"id": "old", "raw": str(c / "old" / "raw.mp4")}))
        age_dir(c / "old", 10 * 86400)
        put(c / "new" / "raw.mp4", 20 * MB); put(c / "new" / "clip.json", text="{}")
        put(c / "new" / "final.next.mp4", 3 * MB, age=7200)
        s = self.data / "library" / "sources"
        put(s / "a_demo" / "video.mp4", 30 * MB)
        put(s / "a_demo" / "source.json", text=json.dumps({"sid": "a_demo", "added": time.time() - 86400, "status": "pronta",
                                                          "path": str(s / "a_demo" / "video.mp4")}))
        put(s / "b_demo" / "video.mp4", 30 * MB)
        put(s / "b_demo" / "source.json", text=json.dumps({"sid": "b_demo", "added": time.time() - 86400, "status": "pronta"}))
        put(self.data / "library" / "ideas.json", text=json.dumps([{"status": "proposed", "items": [{"moment": "b_demo:3"}]}]))

    def tearDown(self):
        self.tmp.cleanup()

    def test_report_states(self):
        rep = storage.report(self.data, {})
        st = {r["name"]: r["state"] for r in rep["recordings"]}
        self.assertEqual(st, {"active": "active", "pending": "pending", "frag": "fragment", "failed": "failed", "done": "ingested",
                              "ingesting": "active"})
        self.assertEqual(rep["cats"]["raw"]["count"], 1)
        self.assertEqual(rep["cats"]["library"]["count"], 1)          # b_demo ha un'idea proposta
        self.assertGreater(rep["cats"]["junk"]["bytes"], 50 * MB)

    def test_clean_junk_keeps_real_video(self):
        storage.clean(self.data, {}, "junk")
        r = self.data / "recordings" / "demo"
        self.assertTrue((r / "active" / "chunk_0000.ts").exists())
        self.assertTrue((r / "pending" / "chunk_0000.ts").exists())
        self.assertTrue((r / "pending" / "full.mp4").exists())        # unione finita che aspetta il suo turno
        self.assertFalse((r / "failed" / "full.mp4").exists())        # unione di un recupero fallito
        self.assertFalse((r / "frag").exists())
        self.assertFalse((r / "done").exists())
        self.assertTrue((r / "failed").exists())
        self.assertFalse((self.data / "clips" / "new" / "final.next.mp4").exists())
        self.assertTrue((self.data / "clips" / "new" / "raw.mp4").exists())

    def test_clean_raw_marks_clip(self):
        storage.clean(self.data, {"raw_keep_days": 3}, "raw")
        self.assertFalse((self.data / "clips" / "old" / "raw.mp4").exists())
        self.assertTrue((self.data / "clips" / "old" / "final.mp4").exists())
        self.assertTrue((self.data / "clips" / "new" / "raw.mp4").exists())
        self.assertIn("raw_removed", json.loads((self.data / "clips" / "old" / "clip.json").read_text()))

    def test_clean_library_and_rejected(self):
        storage.clean(self.data, {}, "library")
        self.assertFalse((self.data / "library" / "sources" / "a_demo").exists())
        self.assertTrue((self.data / "library" / "sources" / "b_demo").exists())
        storage.clean(self.data, {}, "rejected", ids=["new", "../library"])
        self.assertFalse((self.data / "clips" / "new").exists())
        self.assertTrue((self.data / "library").exists())

    def test_retry_disk_failures(self):
        self.assertEqual(storage.retry_disk_failures(self.data), 1)
        self.assertFalse((self.data / "recordings" / "demo" / "failed" / ".recover_failed").exists())

    def test_guard_floors(self):
        with mock.patch.object(storage, "free_bytes", return_value=12 * storage.GB):
            self.assertFalse(storage.guard(self.data, {"min_free_gb": 20}, floor="min")["ok"])
            self.assertTrue(storage.guard(self.data, {"min_free_gb": 20, "critical_free_gb": 5}, 2 * storage.GB, floor="critical")["ok"])

    def test_move_refuses_interrupted_target(self):
        dst = Path(self.tmp.name) / "half"
        put(dst / storage.MOVING, text="x")
        with self.assertRaises(RuntimeError):
            storage.move_data(self.data, dst)

    def test_guard_cleans_when_low(self):
        with mock.patch.object(storage, "free_bytes", return_value=1 * storage.GB):
            g = storage.guard(self.data, {"min_free_gb": 20})
        self.assertFalse(g["ok"])
        self.assertTrue(g["critical"])
        self.assertGreater(g["freed"], 0)
        self.assertFalse((self.data / "recordings" / "demo" / "frag").exists())
        with mock.patch.object(storage, "free_bytes", return_value=50 * storage.GB):
            self.assertTrue(storage.guard(self.data, {"min_free_gb": 20})["ok"])

    def test_make_room_escalates_but_keeps_what_matters(self):
        # disco sempre pieno: toglie tutto quel che si puo' (anche le live ferme), mai video finiti, registrazioni in
        # corso o live di idee proposte
        with mock.patch.object(storage, "free_bytes", return_value=1 * storage.GB):
            storage.guard(self.data, {"min_free_gb": 20, "library_keep_hours": 999, "raw_keep_days": 999})
        c, s, r = self.data / "clips", self.data / "library" / "sources", self.data / "recordings" / "demo"
        self.assertFalse((s / "a_demo").exists())                  # live non usata da piu' di un'ora
        self.assertTrue((s / "b_demo").exists())                   # usata da un'idea proposta
        self.assertFalse((c / "old" / "raw.mp4").exists())        # sorgente di una clip finita da giorni
        self.assertTrue((c / "old" / "final.mp4").exists())
        self.assertTrue((c / "new" / "raw.mp4").exists())         # clip di oggi: si puo' ancora rimontare
        self.assertTrue((r / "active" / "chunk_0000.ts").exists())
        self.assertFalse((r / "pending").exists())                # live ferma: ultima risorsa, si toglie

    def test_make_room_stops_when_enough(self):
        frees = iter([1 * storage.GB] + [50 * storage.GB] * 20)
        with mock.patch.object(storage, "free_bytes", side_effect=lambda *_: next(frees)):
            storage.guard(self.data, {"min_free_gb": 20})
        self.assertTrue((self.data / "library" / "sources" / "a_demo").exists())   # bastava la spazzatura
        self.assertTrue((self.data / "clips" / "old" / "raw.mp4").exists())

    def _move(self, force_copy):
        dst = Path(self.tmp.name) / "ssd" / "Stream to Shorts"
        old = str(self.data.resolve())
        events = []
        out = storage.move_data(self.data, dst, emit=lambda **k: events.append(k), force_copy=force_copy)
        self.assertEqual(Path(out), dst.resolve() if dst.exists() else dst)
        self.assertFalse(self.data.exists())
        self.assertTrue((dst / "recordings" / "demo" / "active" / "chunk_0000.ts").exists())
        self.assertEqual((dst / "clips" / "old" / "raw.mp4").stat().st_size, 20 * MB)
        src = json.loads((dst / "library" / "sources" / "a_demo" / "source.json").read_text())
        self.assertTrue(src["path"].startswith(out))
        self.assertNotIn(old, (dst / "clips" / "old" / "clip.json").read_text())
        self.assertEqual(events[-1]["stage"], "done")

    def test_move_same_disk(self):
        self._move(False)

    def test_move_copy(self):
        self._move(True)

    def test_move_refuses_non_empty_or_nested(self):
        other = Path(self.tmp.name) / "full"
        put(other / "x.txt", text="x")
        with self.assertRaises(RuntimeError):
            storage.move_data(self.data, other)
        with self.assertRaises(RuntimeError):
            storage.move_data(self.data, self.data / "inside")
        self.assertTrue(self.data.exists())


if __name__ == "__main__":
    unittest.main()

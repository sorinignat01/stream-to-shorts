"""Reframe che segue il soggetto: zona morta, limite di velocita', niente sbalzi, espressione ffmpeg.
Uso: .venv/bin/python -m unittest discover -s engine/tests"""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import reframe  # noqa: E402

CW, DT = 400.0, 0.2
LO, HI = CW / 2, 1280 - CW / 2


def ev(expr, t):
    """Valuta un'espressione di crop_expr come farebbe ffmpeg (solo lt/gte, + * - e numeri)."""
    return eval(expr, {"__builtins__": {}}, {"t": t, "lt": lambda a, b: float(a < b), "gte": lambda a, b: float(a >= b)})


class DeadZone(unittest.TestCase):
    def test_small_shifts_do_not_move(self):
        x = 640 + np.array([0, 20, -30, 40, -50, 10, 55, -55] * 5, float)
        out = reframe.dead_zone(x, 60, start=640)
        self.assertTrue(np.all(out == 640))

    def test_big_shift_moves_just_enough(self):
        x = np.array([640] * 5 + [900] * 5, float)
        out = reframe.dead_zone(x, 60, start=640)
        self.assertEqual(out[4], 640)
        self.assertEqual(out[-1], 840)          # il soggetto resta sul bordo della zona, non al centro esatto

    def test_noise_gives_static_path(self):
        rng = np.random.default_rng(1)
        x = 640 + rng.normal(0, 0.05 * CW, 150)
        c = reframe.smooth_path(x, DT, CW, LO, HI)
        self.assertEqual(c.max() - c.min(), 0.0)    # meglio fermo che tremolante

    def test_small_drift_snaps_to_static(self):
        x = np.linspace(640, 640 + 0.2 * CW, 100)    # oltre la zona morta di poco: movimento sotto MIN_RANGE
        c = reframe.smooth_path(x, DT, CW, LO, HI)
        self.assertEqual(c.max() - c.min(), 0.0)


class SpeedAndOvershoot(unittest.TestCase):
    def step(self, a=500.0, b=900.0, n=80):
        return np.array([a] * (n // 2) + [b] * (n - n // 2), float)

    def test_speed_limit(self):
        c = reframe.smooth_path(self.step(), DT, CW, LO, HI)
        self.assertLessEqual(np.abs(np.diff(c)).max(), reframe.VMAX * CW * DT + 1e-6)
        self.assertGreater(c[-1] - c[0], 200)       # ma arriva davvero

    def test_rate_limit_alone(self):
        x = self.step(0, 1000)
        out = reframe.rate_limit(x, 10)
        self.assertLessEqual(np.abs(np.diff(out)).max(), 10 + 1e-9)

    def test_no_overshoot_and_monotone(self):
        for mode in ("on", "cinematic"):
            x = self.step()
            c = reframe.smooth_path(x, DT, CW, LO, HI, mode)
            self.assertGreaterEqual(c.min(), x.min() - 1e-6, mode)
            self.assertLessEqual(c.max(), x.max() + 1e-6, mode)
            self.assertTrue(np.all(np.diff(c) >= -1e-9), mode)     # un gradino -> un solo movimento, niente rimbalzi

    def test_creep_flattened(self):
        # scivolamenti lenti di pochi pixel ogni tanto (sotto MIN_MOVE): nessun movimento
        c = np.concatenate([np.full(20, 400.0), np.linspace(400, 409, 15), np.full(20, 409.0), np.linspace(409, 400, 15),
                            np.full(20, 400.0)])
        out = reframe.flatten_small(c, 20)
        self.assertEqual(out.max() - out.min(), 0.0)

    def test_creep_then_real_pan(self):
        c = np.concatenate([np.full(10, 400.0), np.linspace(400, 410, 10), np.full(10, 410.0), np.linspace(410, 600, 20),
                            np.full(10, 600.0)])
        out = reframe.flatten_small(c, 20)
        self.assertTrue(np.all(out[:31] == 400))         # il piccolo scivolamento non si fa...
        self.assertAlmostEqual(out[-1], 600)              # ...e la panoramica vera arriva comunque al punto giusto
        self.assertTrue(np.all(np.diff(out) >= -1e-9))

    def test_spike_ignored(self):
        x = np.full(60, 640.0)
        x[30] = 1100                                 # un fotogramma sbagliato
        c = reframe.smooth_path(x, DT, CW, LO, HI)
        self.assertEqual(c.max() - c.min(), 0.0)

    def test_limits(self):
        c = reframe.smooth_path(np.full(40, 5000.0), DT, CW, LO, HI)
        self.assertTrue(np.all(c <= HI) and np.all(c >= LO))

    def test_nan_holds(self):
        x = np.array([np.nan] * 5 + [640] * 10 + [np.nan] * 10, float)
        c = reframe.smooth_path(x, DT, CW, LO, HI)
        self.assertTrue(np.allclose(c, 640))


class Cinematic(unittest.TestCase):
    def test_short_excursion_holds(self):
        x = np.array([640] * 20 + [900] * 3 + [640] * 20, float)      # 0.6 s fuori: resta fermo
        c = reframe.smooth_path(x, DT, CW, LO, HI, "cinematic")
        self.assertEqual(c.max() - c.min(), 0.0)

    def test_sustained_move_pans_once(self):
        x = np.array([640] * 20 + [900] * 30, float)
        c = reframe.smooth_path(x, DT, CW, LO, HI, "cinematic")
        self.assertAlmostEqual(c[-1], 900, delta=1)
        self.assertEqual(c[0], 640)
        moving = np.flatnonzero(np.abs(np.diff(c)) > 1e-6)
        self.assertLess(moving[-1] - moving[0], 20)       # un'unica panoramica, poi fermo


class Expr(unittest.TestCase):
    def test_piecewise_and_step(self):
        pts = [(0, 100), (2, 300), (4, 300), (4.01, 50), (6, 50)]
        e = reframe.crop_expr(pts)
        self.assertAlmostEqual(ev(e, 0), 100)
        self.assertAlmostEqual(ev(e, 1), 200)
        self.assertAlmostEqual(ev(e, 2), 300)       # sulla chiave vale un solo tratto
        self.assertAlmostEqual(ev(e, 3.99), 300)
        self.assertAlmostEqual(ev(e, 4.02), 50)
        self.assertAlmostEqual(ev(e, 10), 50)
        self.assertAlmostEqual(ev(e, -1), 100)

    def test_cut_step_on_first_frame(self):
        pts = reframe.join_segments([(0.0, 3.0, np.full(15, 300.0), DT), (3.0, 2.0, np.full(10, 700.0), DT)])
        e = reframe.crop_expr(pts)
        self.assertAlmostEqual(ev(e, 3.0), 700)          # primo fotogramma del tratto nuovo: gia' la sua x
        self.assertAlmostEqual(ev(e, 3.0 - 1 / 30), 300)  # ultimo fotogramma del tratto prima: ancora la sua
        self.assertAlmostEqual(ev(e, 3.0 - 1 / 60), 300)

    def test_simplify(self):
        pts = [(t / 5, 100 + 10 * t) for t in range(50)] + [(10 + t / 5, 590.0) for t in range(50)]
        s = reframe.simplify(pts, 1.0)
        self.assertLessEqual(len(s), 4)
        for t, x in pts:
            self.assertLess(abs(np.interp(t, [p[0] for p in s], [p[1] for p in s]) - x), 1.01)


class Settings(unittest.TestCase):
    def test_precedence(self):
        self.assertEqual(reframe.track_mode({}, {}), "auto")
        self.assertEqual(reframe.track_mode({"reframe_track": "off"}, {}), "off")
        self.assertEqual(reframe.track_mode({"reframe_track": "off"}, {"track": "on"}), "on")
        self.assertEqual(reframe.track_mode({}, {"track": False}), "off")
        self.assertEqual(reframe.track_mode({}, {"track": "cinematic"}), "cinematic")
        self.assertEqual(reframe.track_mode({}, {"track": "boh"}), "auto")

    def test_manual_crop_and_off_win(self):
        import editor
        info = {"w": 1280, "h": 720}
        # nessun video letto: il ritaglio a mano o 'off' decidono prima di qualsiasi analisi
        self.assertIsNone(editor.reframe_path("/nonexistent.mp4", [[0, 5]], info, 404, {"reframe_track": "on"},
                                              {"game_box": [100, 0, 600, 720], "track": "on"}))
        self.assertIsNone(editor.reframe_path("/nonexistent.mp4", [[0, 5]], info, 404, {"reframe_track": "on"},
                                              {"track": "off"}))


class CamClamp(unittest.TestCase):
    """La finestra che segue il soggetto non scivola sulla webcam/avatar sopra al gioco (peanut, 13.7 s)."""
    IW, CW = 1920, 607

    def test_cam_outside_static_crop_never_entered(self):
        cam = [308, 786, 222, 292]                     # avatar in basso a sinistra, fuori dal ritaglio fisso (656-1263)
        lo, hi = reframe.cam_limits(self.IW, self.CW, [cam])
        self.assertEqual(lo, 530)                      # il bordo sinistro non passa sopra all'avatar
        self.assertEqual(hi, self.IW - self.CW)
        pts = [(0.0, 656.0), (5.0, 400.0), (10.0, 900.0)]
        out = reframe.clamp_path(pts, self.IW, self.CW, [cam])
        self.assertEqual([x for _, x in out], [656.0, 530.0, 900.0])

    def test_partial_overlap_kept_not_grown(self):
        cam = [1200, 0, 300, 200]                      # a destra, il ritaglio fisso ne vede 63 px
        lo, hi = reframe.cam_limits(self.IW, self.CW, [cam])
        self.assertEqual(lo, 0)
        self.assertAlmostEqual(hi + self.CW - 1200, 63.5, places=3)

    def test_cam_inside_static_crop_no_limit(self):
        self.assertEqual(reframe.cam_limits(self.IW, self.CW, [[800, 100, 200, 200]]), (0.0, float(self.IW - self.CW)))

    def test_flat_after_clamp_is_static(self):
        cam = [308, 786, 222, 292]
        self.assertIsNone(reframe.clamp_path([(0.0, 520.0), (4.0, 300.0)], self.IW, self.CW, [cam]))

    def test_expr_reclamped_at_final_width(self):
        import editor
        cam = [308, 786, 222, 292]
        e = editor.reframe_expr([(0.0, 530.0), (2.0, 700.0)], 607, 600, 1920, [cam])
        self.assertGreaterEqual(ev(e, 0.0), 530.0)


if __name__ == "__main__":
    unittest.main()

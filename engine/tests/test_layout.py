"""Inquadrature verticali dentro le zone sicure di YouTube Shorts + TikTok (editor.SAFE_*): webcam/avatar mai giganti
ne' tagliati, gioco 16:9 intero, sottotitoli e titolo fuori dalle fasce coperte dalle piattaforme."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editor  # noqa: E402

CAMS = {"avatar peanut": (222, 292), "webcam 16:9": (212, 126), "webcam quadrata": (282, 276),
        "webcam verticale": (520, 760), "minuscola": (60, 40), "enorme": (1900, 1060)}


def inside_safe(rect, right=editor.SAFE_RIGHT):
    x, y, w, h = rect
    return x >= 0 and y >= editor.SAFE_TOP and x + w <= right and y + h <= editor.SAFE_BOTTOM


def inside_media(rect):
    x, y, w, h = rect
    return x >= 0 and y >= editor.MEDIA_TOP and x + w <= editor.W and y + h <= editor.MEDIA_BOTTOM


class StackTest(unittest.TestCase):
    def check(self, geo, cam_wh, style, top=editor.MEDIA_TOP):
        cam, game, cap_y = geo["cam"], geo["game"], geo["cap_y"]
        self.assertTrue(inside_media(cam), cam)
        self.assertTrue(inside_media(game), game)
        self.assertGreaterEqual(cap_y + 130 - 60, editor.SAFE_TOP)          # i sottotitoli restano nella zona del testo
        self.assertLessEqual(cap_y + 130 + 60, editor.SAFE_BOTTOM)
        self.assertGreaterEqual(cam[1], top)
        self.assertLessEqual(cam[3], editor.STACK_CAM_MAX[style])
        self.assertLessEqual(cam[3], 0.30 * editor.H)                       # mai piu' del 30% dell'altezza
        self.assertAlmostEqual(cam[2] / cam[3], cam_wh[0] / cam_wh[1], delta=0.06 * cam_wh[0] / cam_wh[1])  # intera
        self.assertGreaterEqual(game[2] / game[3], 1.6)                   # quasi tutta la scena
        self.assertLessEqual(cam[1] + cam[3], game[1])                     # niente sovrapposizioni
        mid = cap_y + 130                                                  # riga della parola nel PNG
        self.assertGreaterEqual(mid - 60, cam[1] + cam[3] - 8)             # i sottotitoli non coprono il volto...
        self.assertLessEqual(mid + 60, game[1] + 8)                        # ...ne' il gioco
        for v in (*cam, *game):
            self.assertEqual(v % 2, 0)

    def test_all_cams_and_styles(self):
        for style in ("story", "reaction"):
            for name, wh in CAMS.items():
                with self.subTest(style=style, cam=name):
                    self.check(editor.stack_geometry(*wh, style), wh, style)

    def test_header_pushes_down(self):
        top = editor.TITLE_Y + 190
        for name, wh in CAMS.items():
            with self.subTest(cam=name):
                geo = editor.stack_geometry(*wh, "story", top=top)
                self.check(geo, wh, "story", top)
                self.assertGreaterEqual(geo["cam"][3], min(editor.STACK_CAM_MIN, wh[1] * editor.CAM_UPSCALE_MAX) - 2)

    def test_peanut_small(self):
        x, y, w, h = editor.stack_geometry(222, 292)["cam"]
        self.assertLess(w * h, 0.09 * editor.W * editor.H)                 # prima ~836x1100 (44%)

    def test_big_enough(self):
        for style in ("story", "reaction"):                              # il gioco largo quasi quanto il video,
            g = editor.stack_geometry(212, 126, style)                   # la webcam 16:9 ben visibile
            self.assertEqual(g["game"][2], editor.W)
            self.assertGreaterEqual(g["cam"][3], 380)

    def test_upscale_capped(self):
        x, y, w, h = editor.stack_geometry(60, 40)["cam"]
        self.assertLessEqual(w, 60 * editor.CAM_UPSCALE_MAX)


class OtherLayoutsTest(unittest.TestCase):
    def test_cutout(self):
        for name, (cw, ch) in CAMS.items():
            with self.subTest(cam=name):
                x, y, w, h, cap_y = editor.cutout_geometry(cw, ch)
                self.assertTrue(x >= 0 and x + w <= editor.W)
                self.assertEqual(x, editor.CUT_X)                          # a sinistra
                self.assertAlmostEqual(y + h / 2, editor.H / 2, delta=2)   # a meta' altezza
                self.assertLessEqual(w, editor.CUT_MAX[0])
                self.assertLessEqual(h, editor.CUT_MAX[1])
                self.assertLessEqual(x + w, editor.SAFE_RIGHT)             # fuori dai pulsanti a destra
                self.assertGreaterEqual(cap_y + 130, y + h - 60)           # sottotitoli sotto lo streamer
                self.assertLessEqual(cap_y, editor.SAFE_CAP_Y)
                self.assertLessEqual(cap_y, editor.SAFE_CAP_Y)

    def test_blur(self):
        x, y, w, h, cap_y = editor.blur_geometry()
        self.assertEqual((x, w), (0, editor.W))                           # gioco largo quanto il video
        self.assertGreaterEqual(cap_y + 130, y + h * 0.75)                 # sottotitoli in fondo al gioco o sotto
        self.assertGreaterEqual(y, editor.SAFE_TOP + 60)                   # posto per il titolo sopra

    def test_blur_cam_inside_or_overlay(self):
        # webcam dentro la finestra del gioco: si vede gia'; fuori (bordo destro tagliato): rimessa sul gioco
        self.assertIsNone(editor.blur_cam_box((300, 700, 300, 300), 1920, 1080, 0, 1080, 1080, 760))
        k = editor.blur_cam_box((1700, 50, 200, 120), 1920, 1080, 0, 1080, 1080, 760)
        self.assertIsNotNone(k)
        self.assertLessEqual(k[3], editor.BLUR_CAM_H)

    def test_auto_follows_framing(self):
        import matting
        from unittest import mock
        info = {"w": 1920, "h": 1080}
        with mock.patch.object(editor, "detect_facecam", return_value=(10, 10, 300, 300)), \
                mock.patch.object(editor, "_cam_is_face", return_value=True, create=True), \
                mock.patch.object(matting, "available", return_value=True):
            self.assertEqual(editor._choose_layout("x", info, "story", "auto", None, {}, None, "wide")[0], "split")
            self.assertEqual(editor._choose_layout("x", info, "story", "auto", None, {}, None, "close")[0], "cutout")
            self.assertEqual(editor._choose_layout("x", info, "story", "split", None, {}, None, "close")[0], "split")
        with mock.patch.object(editor, "detect_facecam", return_value=None):
            self.assertEqual(editor._choose_layout("x", info, "story", "auto", None, {}, None, "close")[0], "full")
            self.assertEqual(editor._choose_layout("x", info, "story", "auto", None, {}, None, "wide")[0], "full")
            self.assertEqual(editor._choose_layout("x", info, "reaction", "blur", None, {}, None, "wide")[0], "full")

    def test_split_geometry(self):
        for style in ("story", "reaction"):
            g = editor.split_geometry(style)
            kx, ky, kw, kh = g["cam"]
            gx, gy, gw, gh = g["game"]
            self.assertEqual((kx, ky, kw), (0, 0, editor.W))                 # webcam a tutta larghezza in alto
            self.assertEqual((gx, gy, gw, gy + gh), (0, kh, editor.W, editor.H))   # gioco sotto fino in fondo
            self.assertGreater(gy, editor.H * 0.28)

    def test_clean_scene(self):
        sc = editor.clean_scene({"game": [0, 621, 1080, 1299], "cam": [-20, 0, 1121, 620], "front": "x"})
        self.assertEqual(sc["game"], [0, 620, 1080, 1300])          # il bordo basso resta a 1920: niente striscia
        self.assertEqual(sc["cam"], [-20, 0, 1122, 620])
        self.assertEqual(editor.clean_scene({"game": [-1, -1, 1081, 1921]})["game"], [-2, -2, 1082, 1922])
        for b in ([0, 0, 1080, 1920], [-201, -3, 1483, 1927], [31, 701, 519, 559]):     # pari, bordi tenuti
            g = editor.clean_scene({"game": b})["game"]
            self.assertTrue(all(v % 2 == 0 for v in g), g)
            self.assertGreaterEqual(g[0] + g[2], b[0] + b[2] - 1)
            self.assertGreaterEqual(g[1] + g[3], b[1] + b[3] - 1)
        self.assertEqual(sc["front"], "cam")
        self.assertIsNone(editor.clean_scene({"cam": [0, 0, 100, 100]}))              # senza gioco: non valida
        self.assertIsNone(editor.clean_scene({"game": [2000, 0, 500, 500]}))           # tutto fuori dal video
        self.assertIsNone(editor.clean_scene({"game": [0, 0, 1080, 1920], "cam": "x"})["cam"])
        self.assertFalse(sc["cut"])
        self.assertTrue(editor.clean_scene({"game": [0, 0, 1080, 1920], "cam": [0, 0, 400, 400], "cut": 1})["cut"])
        self.assertFalse(editor.clean_scene({"game": [0, 0, 1080, 1920], "cut": True})["cut"])     # senza webcam

    def test_cover_crop(self):
        x, y, w, h = editor.cover_crop(100, 50, 400, 300, 1080 / 620)
        self.assertAlmostEqual(w / h, 1080 / 620, delta=0.02)
        self.assertTrue(x >= 100 and y >= 50 and x + w <= 500 and y + h <= 350)
        x, y, w, h = editor.cover_crop(0, 0, 1920, 1080, 1080 / 1300)
        self.assertEqual(h, 1080)
        self.assertAlmostEqual(x + w / 2, 960, delta=2)

    def test_text_in_safe_column(self):
        self.assertLessEqual(editor.CAP_CX + editor.CAP_MAXW / 2, editor.SAFE_RIGHT)
        self.assertGreaterEqual(editor.CAP_CX - editor.CAP_MAXW / 2, 0)
        self.assertLessEqual(editor.SAFE_CAP_Y + 130 + 60, editor.SAFE_BOTTOM)
        self.assertGreaterEqual(editor.TITLE_Y + 10, editor.SAFE_TOP)
        self.assertLessEqual(editor.COL_CX + (editor.TITLE_MAXW + 70) / 2, editor.SAFE_RIGHT)


if __name__ == "__main__":
    unittest.main()

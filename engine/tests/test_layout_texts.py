"""Scritte (titolo, sottotitoli, etichette, emoji...) fuori da volto, webcam e streamer scontornato: editor.place_texts,
editor.free_y e le zone keep_box di ogni layout. I layout di sempre (Diviso, Sagoma, Pieno) restano dove erano."""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editor as E  # noqa: E402

CAMS = {"avatar peanut": (222, 292), "webcam 16:9": (212, 126), "webcam quadrata": (282, 276),
        "webcam verticale": (520, 760), "minuscola": (60, 40), "enorme": (1900, 1060)}
TITLES = (146, 184, 226)        # titolo su 1 riga, 2 righe piccole, 2 righe grandi (altezze vere di make_title_png)


def ink(y, rng):
    return y + rng[0], y + rng[1]


class Base(unittest.TestCase):
    def assertClear(self, keep, x, y0, y1, kinds=("hard",)):
        for r in keep:
            if r and r[4] in kinds:
                self.assertEqual(E._area(r, x[0], y0, x[1], y1), 0, f"righe {(y0, y1)} sopra a {r}")

    def assertTitleClear(self, keep, top_y, top_h, kinds=("hard",)):
        self.assertClear(keep, (E.COL_X0, E.SAFE_RIGHT), top_y + E.TITLE_INK[0], top_y + top_h - E.TITLE_INK[1], kinds)

    def assertCapsClear(self, keep, cap_y, kinds=("hard",)):
        self.assertClear(keep, E._text_x(), *ink(cap_y, E.CAP_INK), kinds)

    def assertOrdered(self, p, top_h):
        """sottotitoli sotto al titolo, tutto nelle zone sicure"""
        if top_h > 4:
            self.assertGreaterEqual(p["cap_y"] + E.CAP_INK[0], p["top_y"] + top_h - E.TITLE_INK[1] + E.TEXT_GAP)
            self.assertGreaterEqual(p["top_y"] + E.TITLE_INK[0], E.SAFE_TOP)
            self.assertLessEqual(p["top_y"] + top_h, E.SAFE_BOTTOM)
        self.assertLessEqual(p["cap_y"], E.SAFE_CAP_Y)
        self.assertGreaterEqual(p["cap_y"] + E.CAP_INK[0], E.SAFE_TOP)


class NoRegression(Base):
    """Dove non c'e' niente da evitare, le scritte restano esattamente dove le mettevano i layout di prima."""

    def test_nothing_to_avoid(self):
        for th in TITLES + (2,):
            p = E.place_texts([], th)
            self.assertEqual((p["top_y"], p["cap_y"], p["moved"]), (E.TITLE_Y, E.SAFE_CAP_Y, False))
        self.assertEqual(E.place_texts([], 146, cap_pref=1020)["cap_y"], 1020)        # Volto

    def test_cutout_default_geometry(self):
        for name, (cw, ch) in CAMS.items():
            ox, oy, w, h, cap = E.cutout_geometry(cw, ch)
            keep = [E.keep_box(ox, oy, w, int(h * 0.8), "hard")]
            for th in TITLES:
                with self.subTest(cam=name, top_h=th):
                    p = E.place_texts(keep, th, cap_pref=cap)
                    self.assertEqual((p["top_y"], p["cap_y"]), (E.TITLE_Y, E.SAFE_CAP_Y))

    def test_cutout_small_overlays(self):
        # Sagoma: etichetta (story) ed emoji dove erano; l'etichetta reaction (prima sullo streamer) sale fuori dal corpo
        for name, (cw, ch) in CAMS.items():
            ox, oy, w, h, cap = E.cutout_geometry(cw, ch)
            keep = [E.keep_box(ox, oy, w, int(h * 0.8), "hard")]
            small = keep + [E.keep_box(ox, oy, w, h, "hard")]
            word = (80, cap + E.CAP_WORD_INK[0], 840, cap + E.CAP_WORD_INK[1])
            with self.subTest(cam=name):
                emo = min(cap + 215, E.SAFE_BOTTOM - 170)
                x = (E.CAP_CX - E.EMOJI_HALF_W, E.CAP_CX + E.EMOJI_HALF_W)
                self.assertEqual(E.free_y(E.unpad(keep), emo, E.EMOJI_INK, E.SAFE_TOP - 10, E.SAFE_BOTTOM - 160, x=x),
                                 emo)
                lab = E.TITLE_Y + 146 + 12
                title = (E.COL_X0, E.TITLE_Y + 10, E.SAFE_RIGHT, E.TITLE_Y + 136)
                self.assertEqual(E.free_y(small, lab, E.LABEL_INK, E.SAFE_TOP - 20, E.SAFE_BOTTOM - 100,
                                          avoid=[title, word]), lab)
                ly = E.free_y(small, cap - 190, E.POP_LABEL_INK, E.SAFE_TOP - 80, E.SAFE_BOTTOM - 200, avoid=[word])
                self.assertClear(small, E._text_x(), *ink(ly, E.POP_LABEL_INK))

    def test_split_default_head_zone(self):
        # Diviso senza volto trovato (zona della testa stimata): titolo a cavallo del confine, sottotitoli a SAFE_CAP_Y
        for style in ("story", "reaction"):
            geo = E.split_geometry(style)
            gy = geo["game"][1]
            for name, (cw, ch) in CAMS.items():
                cam = (100, 100, cw, ch)
                keep = [E.face_keep(None, cam, E.cam_view(cam, geo["cam"]))]
                for th in TITLES:
                    with self.subTest(style=style, cam=name, top_h=th):
                        pref = gy - th // 2
                        p = E.place_texts(keep, th, top_pref=pref, cap_pref=geo["cap_y"])
                        self.assertEqual((p["top_y"], p["cap_y"]), (pref, E.SAFE_CAP_Y))

    def test_split_face_centered(self):
        geo = E.split_geometry("story")
        cam = (1500, 700, 420, 320)
        keep = [E.face_keep((1710, 830, 90), cam, E.cam_view(cam, geo["cam"]))]
        pref = geo["game"][1] - 146 // 2
        self.assertEqual(E.place_texts(keep, 146, top_pref=pref)["top_y"], pref)

    def test_full_and_labels(self):
        # Pieno senza webcam nel ritaglio: etichette, contesto, emoji dove erano
        title = (E.COL_X0, E.TITLE_Y + 10, E.SAFE_RIGHT, E.TITLE_Y + 136)
        cap = (80, E.SAFE_CAP_Y + E.CAP_INK[0], 840, E.SAFE_CAP_Y + E.CAP_INK[1])
        lab = E.TITLE_Y + 146 + 12
        self.assertEqual(E.free_y([], lab, E.LABEL_INK, 0, 2000, avoid=[title, cap]), lab)
        self.assertEqual(E.free_y([], E.SAFE_CAP_Y - 190, E.POP_LABEL_INK, 0, 2000, avoid=[cap]), E.SAFE_CAP_Y - 190)
        emo = min(E.SAFE_CAP_Y + 215, E.SAFE_BOTTOM - 170)      # dietro la parola, come sempre
        self.assertEqual(E.free_y([], emo, E.EMOJI_INK, 0, 2000), emo)


class SceneLibera(Base):
    def test_cam_on_top_pushes_title_below_webcam(self):
        kb = [0, 0, 1080, 620]
        cam = (52, 566, 282, 276)
        for face in (None, (190, 690, 110)):
            keep = E.scene_keep({"game": [0, 0, 1080, 1920], "cam": kb, "front": "cam"}, cam, face=face)
            for th in TITLES:
                with self.subTest(face=face, top_h=th):
                    p = E.place_texts(keep, th)
                    self.assertTitleClear(keep, p["top_y"], th, kinds=("hard", "soft"))
                    self.assertLess(p["top_y"], 680)                     # subito sotto la webcam, non in fondo
                    self.assertEqual(p["cap_y"], E.SAFE_CAP_Y)
                    self.assertTrue(p["moved"])
                    self.assertOrdered(p, th)

    def test_cut_streamer_left_moves_captions_above(self):
        kb = [30, 700, 520, 560]
        for cam in ((1500, 700, 400, 380), (280, 774, 212, 304), (52, 566, 282, 276)):
            keep = E.scene_keep({"game": [0, 0, 1080, 1920], "cam": kb}, cam, cut=True)
            for th in TITLES:
                with self.subTest(cam=cam, top_h=th):
                    p = E.place_texts(keep, th)
                    self.assertEqual(p["top_y"], E.TITLE_Y)
                    self.assertCapsClear(keep, p["cap_y"])
                    self.assertOrdered(p, th)

    def test_cut_streamer_label_fits_between_title_and_captions(self):
        # caso vero (titolo su 2 righe): etichetta tra titolo e parola, non sul corpo dello streamer
        kb, cam, th = [30, 700, 520, 560], (52, 566, 282, 276), 226
        keep = E.scene_keep({"game": [0, 0, 1080, 1920], "cam": kb}, cam, cut=True)
        v = E.cam_view(cam, kb, cut=True)
        small = keep + [E.keep_box(v[3], v[4], v[5], v[6], "hard")]
        p = E.place_texts(keep, th)
        title = (E.COL_X0, p["top_y"] + 10, E.SAFE_RIGHT, p["top_y"] + th - 10)
        word = (80, p["cap_y"] + E.CAP_WORD_INK[0], 840, p["cap_y"] + E.CAP_WORD_INK[1])
        ly = E.free_y(small, p["top_y"] + th + 12, E.LABEL_INK, E.SAFE_TOP - 20, E.SAFE_BOTTOM - 100,
                      avoid=[title, word])
        self.assertEqual(E._cost(small, E._text_x(), *ink(ly, E.LABEL_INK), avoid=[title, word]), (0, 0))

    def test_corner_cam(self):
        keep = E.scene_keep({"game": [0, 0, 1080, 1920], "cam": [40, 300, 440, 330]}, (280, 774, 212, 304))
        p = E.place_texts(keep, 184)
        self.assertTitleClear(keep, p["top_y"], 184, kinds=("hard", "soft"))
        self.assertEqual(p["cap_y"], E.SAFE_CAP_Y)

    def test_cam_at_bottom_unchanged(self):
        keep = E.scene_keep({"game": [0, 0, 1080, 1920], "cam": [0, 1300, 1080, 620]}, (52, 566, 282, 276))
        p = E.place_texts(keep, 226)
        self.assertEqual((p["top_y"], p["cap_y"]), (E.TITLE_Y, E.SAFE_CAP_Y))

    def test_game_in_front_hides_cam(self):
        sc = {"game": [0, 0, 1080, 1920], "cam": [100, 300, 400, 300], "front": "game"}
        self.assertEqual(E.scene_keep(sc, (0, 0, 640, 360)), [])
        self.assertEqual(len(E.scene_keep({**sc, "front": "cam"}, (0, 0, 640, 360))), 2)

    def test_no_cam(self):
        self.assertEqual(E.scene_keep({"game": [0, 0, 1080, 1920], "cam": None}, (0, 0, 640, 360)), [])
        self.assertEqual(E.scene_keep({"game": [0, 0, 1080, 1920], "cam": [0, 0, 500, 500]}, None), [])

    def test_fullscreen_cam_keeps_defaults(self):
        keep = E.scene_keep({"game": [0, 0, 1080, 1920], "cam": [0, 0, 1080, 1920], "cut": True}, (0, 0, 640, 360),
                            cut=True)
        p = E.place_texts([E.keep_box(0, 0, 1080, 1920, "hard", pad=0)], 146)
        self.assertEqual((p["top_y"], p["cap_y"]), (E.TITLE_Y, E.SAFE_CAP_Y))
        self.assertTrue(keep)


class OtherLayouts(Base):
    def test_split_low_chin_moves_title(self):
        geo = E.split_geometry("story")
        cam = (1500, 700, 420, 320)
        low = E.face_keep((1710, 940, 90), cam, E.cam_view(cam, geo["cam"]))
        pref = geo["game"][1] - 146 // 2
        p = E.place_texts([low], 146, top_pref=pref)
        self.assertNotEqual(p["top_y"], pref)
        self.assertTitleClear([low], p["top_y"], 146)

    def test_header_fixed_and_soft_ignored(self):
        self.assertEqual(E.place_texts([E.keep_box(0, 200, 1080, 600, "soft")], 170, title_soft=False)["top_y"],
                         E.TITLE_Y)
        p = E.place_texts([E.keep_box(0, 200, 1080, 600, "hard")], 170, top_range=(E.TITLE_Y, E.TITLE_Y))
        self.assertEqual(p["top_y"], E.TITLE_Y)           # intestazione ferma: si spostano solo i sottotitoli
        self.assertCapsClear([E.keep_box(0, 200, 1080, 600, "hard")], p["cap_y"])

    def test_no_title_reaction(self):
        keep = [E.keep_box(0, 900, 1080, 400, "hard")]
        p = E.place_texts(keep, 2)
        self.assertEqual(p["top_y"], E.TITLE_Y)
        self.assertCapsClear(keep, p["cap_y"])

    def test_burned_subs_band(self):
        band = E.keep_box(0, 1000, 1080, 300, "hard", pad=10)
        p = E.place_texts([band], 146)
        self.assertCapsClear([band], p["cap_y"])
        self.assertEqual(p["top_y"], E.TITLE_Y)

    def test_unavoidable_overlap_keeps_defaults(self):
        p = E.place_texts([E.keep_box(0, 0, 1080, 1920, "hard", pad=0)], 146)
        self.assertEqual((p["top_y"], p["cap_y"]), (E.TITLE_Y, E.SAFE_CAP_Y))

    def test_safe_zone(self):
        for keep in ([], [E.keep_box(0, 300, 1080, 900, "hard")], [E.keep_box(0, 900, 1080, 1000, "soft")],
                     [E.keep_box(0, 0, 1080, 620, "soft"), E.keep_box(300, 80, 400, 400, "hard")]):
            for th in TITLES:
                self.assertOrdered(E.place_texts(keep, th), th)

    def test_free_y(self):
        title = (E.COL_X0, E.TITLE_Y + 10, E.SAFE_RIGHT, E.TITLE_Y + 136)
        y = E.free_y([E.keep_box(30, 560, 520, 300, "hard")], E.TITLE_Y + 158, E.LABEL_INK, E.SAFE_TOP - 20,
                     E.SAFE_BOTTOM - 100, avoid=[title])
        self.assertEqual(y, E.TITLE_Y + 158)                 # gia' libera: non si muove
        keep2 = [E.keep_box(0, 400, 1080, 200, "hard")]
        y2 = E.free_y(keep2, 436, E.LABEL_INK, E.SAFE_TOP - 20, E.SAFE_BOTTOM - 100, avoid=[title])
        self.assertClear(keep2, E._text_x(), *ink(y2, E.LABEL_INK))
        self.assertEqual(E._cost([], E._text_x(), *ink(y2, E.LABEL_INK), avoid=[title])[0], 0)
        # emoji: si evita solo lo streamer, nelle sue colonne
        x = (E.CAP_CX - E.EMOJI_HALF_W, E.CAP_CX + E.EMOJI_HALF_W)
        k3 = [E.keep_box(300, 1000, 400, 300, "hard")]
        y3 = E.free_y(k3, 1078, E.EMOJI_INK, E.SAFE_TOP - 10, E.SAFE_BOTTOM - 160, x=x)
        self.assertClear(k3, x, *ink(y3, E.EMOJI_INK))
        self.assertEqual(E.free_y(k3, 1078, E.EMOJI_INK, 0, 2000, x=(900, 1000)), 1078)   # fuori dalle sue colonne

    def test_cam_view_matches_layouts(self):
        # cam_fill: riempie sempre da bordo a bordo (anche una webcam quasi quadrata); scontornata: appoggiata in basso
        v = E.cam_view((0, 0, 640, 360), (0, 0, 1080, 620))
        self.assertEqual(v[3:], (0, 0, 1080, 620))
        v = E.cam_view((0, 0, 282, 276), (0, 0, 1080, 620))
        self.assertEqual(v[3:], (0, 0, 1080, 620))
        v = E.cam_view((0, 0, 400, 380), (30, 700, 520, 560), cut=True)
        self.assertEqual(v[4] + v[6], 1260)

    def test_fast_enough(self):
        keep = [E.keep_box(0, 0, 1080, 620, "soft"), E.keep_box(300, 80, 400, 400, "hard"),
                E.keep_box(30, 700, 520, 560, "hard")]
        t = time.time()
        E.place_texts(keep, 226)
        self.assertLess(time.time() - t, 0.5)


if __name__ == "__main__":
    unittest.main()

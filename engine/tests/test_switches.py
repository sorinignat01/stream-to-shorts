"""Interruttori del pannello Montaggio (overrides cold_open / replay / names): editor.plan_switches."""
import os
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import editor  # noqa: E402

SEGS = [[2.0, 10.0], [12.0, 20.0]]
PLAN = {"segments": [{"start": 2.0, "end": 10.0}, {"start": 12.0, "end": 20.0}], "zooms": [15.0],
        "cold_open": {"start": 15.0, "end": 16.2}, "replay": {"start": 17.0, "end": 18.5, "speed": 0.45},
        "names": [{"speaker": "Tony", "label": "Tony", "t": 3.0}]}


class PlanSwitches(unittest.TestCase):
    def test_nessun_interruttore_stesso_piano(self):
        self.assertIs(editor.plan_switches(PLAN, {}, {}), PLAN)
        self.assertIs(editor.plan_switches(PLAN, {"cold_open": True, "replay": True, "names": True}, {}), PLAN)

    def test_spenti_tolgono_i_campi_senza_toccare_il_piano(self):
        p = editor.plan_switches(PLAN, {"cold_open": False, "replay": False, "names": False}, {})
        self.assertNotIn("cold_open", p)
        self.assertNotIn("replay", p)
        self.assertNotIn("names", p)
        self.assertIn("cold_open", PLAN)              # il piano salvato resta com'e'
        self.assertTrue(editor.tl_trivial(editor.build_timeline(p, SEGS, 60, 60)))
        self.assertFalse(editor.tl_trivial(editor.build_timeline(PLAN, SEGS, 60, 60)))

    def test_solo_uno(self):
        p = editor.plan_switches(PLAN, {"replay": False}, {})
        self.assertIn("cold_open", p)
        self.assertNotIn("replay", p)
        self.assertEqual([x["kind"] for x in editor.build_timeline(p, SEGS, 60, 60)].count("replay"), 0)

    def test_cfg_fa_da_predefinito_e_override_vince(self):
        self.assertNotIn("names", editor.plan_switches(PLAN, {}, {"names": False}))
        self.assertIn("names", editor.plan_switches(PLAN, {"names": True}, {"names": False}))


class ForgetCam(unittest.TestCase):
    """Il rimontaggio dopo il critico passa lo stesso riquadro della cache: la cache dello streamer non va cancellata."""
    def _run(self, keep):
        with tempfile.TemporaryDirectory() as d:
            cf = Path(d) / "cam_x_1920x1080.json"
            cf.write_text(json.dumps({"box": [280, 774, 212, 304]}))
            with mock.patch.object(editor, "_dims", return_value=(1920, 1080)), \
                    mock.patch.object(editor, "_cam_cache_file", return_value=cf):
                editor.forget_cam("x", "raw.mp4", {}, keep=keep)
            return cf.exists()

    def test_stesso_riquadro_resta(self):
        self.assertTrue(self._run([280, 774, 212, 304]))
        self.assertTrue(self._run([280.2, 774, 212, 303.8]))

    def test_riquadro_diverso_o_mano(self):
        self.assertFalse(self._run([0, 0, 300, 300]))
        self.assertFalse(self._run(None))


if __name__ == "__main__":
    unittest.main()

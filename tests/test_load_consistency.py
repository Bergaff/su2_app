"""Проверки по независимым формулам для симметричного крыла."""
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import math
import unittest
from unittest.mock import patch, Mock

from PyQt5.QtWidgets import QApplication, QWidget, QTableWidgetItem
from physics import structural as st, aeroelastic as ae
from ui import main_window as mw


class Loads(unittest.TestCase):
    def test_one_console(self):
        for shape, lever in (("uniform", .5), ("triangular", 1/3),
                             ("elliptic", 4/(3*math.pi))):
            with self.subTest(shape=shape):
                r = st.structural_assessment(10, 2, 1000, 100, 4, shape,
                                             t_ratio=.1, cap_area=.003)
                shear = 900 * 9.80665 * 4 / 2
                moment = shear * 5 * lever
                self.assertAlmostEqual(r["Q_root"], shear)
                self.assertAlmostEqual(r["M_root"], moment)
                self.assertAlmostEqual(r["M_unloaded"], moment / .9)
                self.assertAlmostEqual(r["sigma"], moment / (.2 * .003))
                self.assertAlmostEqual(r["tau"], shear / (.2 * .005))
                if shape == "uniform":
                    self.assertAlmostEqual(r["tip_deflection"], shear*5**3/(8*r["EI"]))
                expected = 10 * (2*.003*.6 + .2*.005 + .02*2*.0015*2) * 2700 * 1.35
                self.assertAlmostEqual(r["mass_estimate"], expected)

    def test_gust(self):
        for u in (0, 15):
            r = st.vn_diagram(1200, 9.77, .2, .5, 60, 180, gust_u=u, mean_chord=1.12)
            mu = 2*1200 / (9.77*1.225*1.12*.5)
            for pt in r["gust_points"]:
                dn = .88*mu/(5.3+mu) * 1.225*pt["v"]*u*.5*9.77/(2*1200*9.80665)
                self.assertAlmostEqual(pt["n_pos"], 1 + dn)
                self.assertAlmostEqual(pt["n_neg"], 1 - dn)
            self.assertLessEqual(max(v for _, pts in r["curves"] for v, n in pts), 180)
        with self.assertRaises(ValueError):
            st.vn_diagram(1200, 9.77, .2, .5, 60, 50)
        with self.assertRaises(ValueError):
            st.structural_assessment(10, 2, 500, 500)

    def test_section(self):
        p = ae.wing_section_properties(10, 2, 1, 200)
        q = ae.wing_section_properties(20, 2, 1, 400)
        self.assertAlmostEqual(p["omega_h"]/q["omega_h"], 4)
        self.assertAlmostEqual(p["omega_alpha"]/q["omega_alpha"], 2)
        with patch.object(ae, "flutter_speed", return_value=(None, [])):
            r = ae.flutter_assessment(10, 2, 1, 200, 1.225, 60)
            self.assertEqual(r["V_ref"], 84)
            self.assertIsNone(r["margin"])
            self.assertFalse(r["ok"])

    def test_panel_link(self):
        app = QApplication.instance() or QApplication([])
        with patch.object(mw, "QtInteractor", return_value=Mock(interactor=QWidget())), \
             patch.object(mw, "_LICENSE_AVAILABLE", False), \
             patch.object(mw.MainWindow, "_check_pending_session"):
            w = mw.MainWindow()
            w.bodies = [dict(name="Wing", role="wing")]
            table = w.mb_w["table"]
            for i, row in enumerate((("Wing", "90,5"), ("Cabin", "909.5"))):
                table.insertRow(i)
                for col, value in enumerate((*row, "0", "0", "0")):
                    table.setItem(i, col, QTableWidgetItem(value))
            self.assertEqual(w._analysis_masses()[:2], (1000, 90.5))
            w.flight.speed_m_s = 60
            w.st_w["t_ratio"].setValue(.13)
            w.st_w["cap_frac"].setValue(.018)
            w.run_structural_check()
            w.run_aeroelastic_check()
            struct, elastic = w._last_structural, w._last_aeroelastic
            self.assertEqual(elastic["inputs"]["mass_wing"], 90.5)
            self.assertEqual(elastic["V_ref"], 84)
            self.assertAlmostEqual(struct["EI"], elastic["props"]["EI"])
            self.assertEqual(w.ae_w["v_cruise_auto"].text(), "60 м/с")
            self.assertEqual(w._report_params()["span"], struct["span"])
            table.item(0, 1).setText("80")
            self.assertEqual(w.ae_w["mass_wing_auto"].text(), "Авто")
            self.assertIsNone(w._last_aeroelastic)
            self.assertIsNone(w._last_structural)
            self.assertEqual(w._aeroelastic_inputs()["mass_wing"], 80)
            w.flight.speed_m_s = 70
            self.assertEqual(w._aeroelastic_inputs()["V_dive"], 98)
            table.item(0, 1).setText("-10")
            with self.assertRaises(ValueError):
                w._analysis_masses()
            w.bodies = []
            w.project_saved = True
            w.close()


if __name__ == "__main__":
    unittest.main()

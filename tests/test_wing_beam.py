"""Run separately with Qt offscreen. Experimental fixture provenance in docs/manual.md."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pyvista as pv
from physics.wing_beam import pressure_loads, solve, section


def example(**kw):
    params = dict(span=10, chord=1, mass=1000, wing=200, n=1, sf=1.5,
                  height=100, width=50, cap=5, web=3, position=.3,
                  modulus=70, density=2700, bending=300, shear=165,
                  mode="uniform", speed=60, rho=1.225, ambient=101325)
    return solve(**dict(params, **kw))


class Beam(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/"surface_flow.vtu"

    def test_exact(self):
        r = example()
        y = r["y"]
        p = 800*9.80665/10
        i = .003*.09**3/12 + 2*(.05*.005**3/12 + .05*.005*.0475**2)
        self.assertAlmostEqual(r["EI"], 70e9*i)
        np.testing.assert_allclose(r["Q"], p*(5-y), atol=1e-10)
        np.testing.assert_allclose(r["M"], p*(5-y)**2/2, atol=1e-10)
        np.testing.assert_allclose(r["w"], p*y*y*(150-20*y+y*y)/(24*r["EI"]), atol=1e-5)
        for mode, lever in (("elliptic", 4/(3*np.pi)), ("triangular", 1/3)):
            self.assertAlmostEqual(example(mode=mode)["M"][0], 9.80665*5*(500*lever-50))
        with self.assertRaises(ValueError):
            section(10, 4, 6, 2, .5, 1)
        self.assertTrue(example(wing=1)["warnings"])

    def test_surface(self):
        y = np.linspace(0, 5, 31)
        for start in (-5, 0):
            mesh = pv.Box(bounds=(0, 1, start, 5, -.05, .05)).triangulate()
            mesh.point_data["Pressure_Coefficient"] = -mesh.points[:, 2]*10
            mesh.cell_data["Pressure"] = 101325 - mesh.cell_centers().points[:, 2]*1000
            mesh.cast_to_unstructured_grid().save(self.path)
            for name in ("Cp", "Pressure"):
                q, m = pressure_loads(self.path, y, 100, 101325, 1, name)
                np.testing.assert_allclose(q, 100*(5-y), atol=1e-5)
                np.testing.assert_allclose(m, 50*(5-y)**2, atol=1e-5)
            self.assertTrue(example(mode="SU2", path=self.path)["warnings"])
            with self.assertRaises(ValueError):
                pressure_loads(self.path, y*2, 100, 101325, 1)
        mesh = mesh.extract_cells([0, 1, 2, 3])
        mesh.save(self.path)
        with self.assertRaises(ValueError):
            pressure_loads(self.path, y, 100, 101325, 1)

    def test_su2_history(self):
        path = Path(__file__).parent/"data/wing_su2.vtu"
        for field in ("Cp", "Pressure"):
            both = [example(mode="SU2", path=path, span=4, speed=120,
                            field=field, side=side) for side in (1, -1)]
            for r, opposite in zip(both, both[::-1]):
                self.assertAlmostEqual(r["diag"]["opposite"], opposite["Fz"][0], places=7)
                self.assertAlmostEqual(r["diag"]["opposite_m"],
                    opposite["M"][0]+100*9.80665, places=7)
                self.assertTrue(any("консолей" in message for message in r["warnings"]))
            ref = 35279.34777 if field == "Pressure" else 4*.5*1.225*120**2
            cfz = sum(r["Fz"][0] for r in both)/ref
            self.assertAlmostEqual(cfz, .1381245778, delta=1e-6)

    def test_ladson(self):
        # NASA TM 100526. Extrude measured interval only, no extrapolated trailing edge.
        x, cp = np.loadtxt(Path(__file__).parent/"data/ladson_cp.dat", skiprows=5).T
        a = x.argmin()
        grid = np.unique(x[x <= min(x[0], x[-1])])
        lower = np.interp(grid, x[a::-1], cp[a::-1])
        upper = np.interp(grid, x[a:], cp[a:])
        expected = np.sum(np.diff(grid)*((lower-upper)[1:]+(lower-upper)[:-1])/2)
        self.assertAlmostEqual(expected, .90374849, places=8)
        mesh = pv.RectilinearGrid(grid, np.array([0., 1.]), np.array([-.05, .05]))
        surface = mesh.extract_surface().triangulate()
        X, _, Z = surface.points.T
        surface["Cp"] = np.where(Z > 0, np.interp(X, grid, upper), np.interp(X, grid, lower))
        surface.cast_to_unstructured_grid().save(self.path)
        y = np.linspace(0, 1, 21)
        q, m = pressure_loads(self.path, y, 1, 101325, 1)
        np.testing.assert_allclose(q, expected*(1-y), atol=1e-10)
        np.testing.assert_allclose(m, expected*(1-y)**2/2, atol=1e-10)

    def test_ui(self):
        from PyQt5.QtWidgets import QApplication, QWidget
        from ui import main_window as mw
        from ui.wing_beam import WingBeam
        from ui.context_help import Manual, TOPICS
        app = QApplication.instance() or QApplication([])
        with patch.object(mw, "QtInteractor", return_value=Mock(interactor=QWidget())), \
             patch.object(mw, "_LICENSE_AVAILABLE", False), \
             patch.object(mw.MainWindow, "_check_pending_session"):
            w = mw.MainWindow()
            beam = WingBeam(w)
            self.assertIsNotNone(beam.result, beam.info.text())
            beam.values["material"].setCurrentIndex(1)
            self.assertIsNone(beam.result)
            beam.calculate()
            self.assertEqual(beam.values["density"].value(), 2810)
            from PyQt5.QtTest import QTest
            from PyQt5.QtCore import Qt
            QTest.keyClick(beam, Qt.Key_F1)
            h = beam.findChild(Manual)
            self.assertIsNotNone(h)
            self.assertIn("22.", h.index.currentItem().text())
            for row in range(h.index.count()):
                h.index.setCurrentRow(row)
                self.assertTrue(h.text.toPlainText().strip())
            h.close()
            with patch("ui.wing_beam.QFileDialog.getSaveFileName", return_value=(str(self.path), "")):
                beam.save()
            rows = self.path.read_text(encoding="utf-8-sig").splitlines()
            self.assertEqual(len(rows), 202)
            self.assertEqual(rows[0], "y_m,Fz_outboard_N,Q_N,M_Nm,w_m")
            beam.reject()
            self.assertEqual(w.beam_settings["density"], 2810)
            data = w._project_data()
            w.beam_settings = {}
            w._apply_project(data)
            self.assertEqual(w.beam_settings["density"], 2810)
            w.tree.setCurrentItem(w.item_structural)
            QTest.keyClick(w.tree, Qt.Key_F1)
            manual = w.findChild(Manual)
            self.assertIsNotNone(manual)
            self.assertFalse(set(TOPICS.values()) - manual.links.keys())
            self.assertIn("Прочность крыла", manual.text.toPlainText())
            manual.close()
            w.project_saved = True
            w.close()


if __name__ == "__main__":
    unittest.main()

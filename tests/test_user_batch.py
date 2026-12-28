# -*- coding: utf-8 -*-
"""Партия правок по логу Windows: несошедшиеся точки в поляре/отчёте,
экспорт .mat по углам, пропуск посчитанных точек серии, мягкая пауза,
бюджет граней уплотнения, цели/точки/экспорт MAT-кнопка.

Запуск: python tests/test_user_batch.py
"""
import math
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PyQt5.QtWidgets import QApplication, QMainWindow, QTableWidget, QTextEdit
from PyQt5.QtCore import Qt


class FitRefineStep(unittest.TestCase):
    """Шаг уплотнения подгоняется под бюджет граней."""

    def test_fit_refine_step(self):
        import numpy as np
        from mesh.surface_refine import (estimate_refined_faces,
                                         fit_refine_step)
        # Грубая поверхность: 2 длинных треугольника с рёбрами 1.0
        v = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]], float)
        f = np.array([[0, 1, 2], [0, 2, 3]], np.int64)
        est = estimate_refined_faces(v, f, 0.03)
        self.assertGreater(est, 1000)          # как у NACA0012: взрыв граней
        h, est0, est1, fitted = fit_refine_step(v, f, 0.03, 2000)
        self.assertTrue(fitted)
        self.assertEqual(est0, est)            # честная оценка при цели
        self.assertLessEqual(est1, 2000)       # итеративно уложились в бюджет
        self.assertGreater(h, 0.03)
        # жёсткий бюджет: несколько итераций, но бюджет соблюдён
        h2, _e0, e2, fitted2 = fit_refine_step(v, f, 0.03, 500)
        self.assertTrue(fitted2)
        self.assertLessEqual(e2, 500, h2)
        # мелкая поверхность — шаг не трогаем
        h0, _e0a, _e1a, fitted0 = fit_refine_step(v, f, 5.0, 2000)
        self.assertFalse(fitted0)
        self.assertEqual(h0, 5.0)

    def test_fit_no_budget_overshoot(self):
        """Регрессия: одна sqrt-итерация оставляла 127k граней против
        бюджета 120k → TetGen 10 минут. Теперь бюджет соблюдается."""
        import numpy as np
        from mesh.surface_refine import fit_refine_step
        # много длинных треугольников (вытянутое крыло из полос)
        v = np.array([[0, 0, 0], [2, 0, 0], [2, 1, 0], [0, 1, 0]], float)
        faces = []
        nx, ny = 3, 3
        xs = [i * 2.0 / nx for i in range(nx + 1)]
        ys = [j * 1.0 / ny for j in range(ny + 1)]
        for i in range(nx):
            for j in range(ny):
                a0 = len(v)
                # (квадрант двумя тр-ками; вершины добавим заранее проще)
        # проще: большой квадрат 2x1 из 2 треугольников, 10 копий со
        # сдвигом (полосы, как у вытянутого STL)
        base = [[0, 0], [2, 0], [2, 1], [0, 1]]
        vv = []
        ff = []
        for k in range(10):
            off = k * 0.01
            idx = len(vv)
            vv += [[base[0][0], base[0][1] + off, 0], [base[1][0], base[1][1] + off, 0],
                   [base[2][0], base[2][1] + off, 0], [base[3][0], base[3][1] + off, 0]]
            ff += [[idx, idx + 1, idx + 2], [idx, idx + 2, idx + 3]]
        vv = np.asarray(vv, float)
        ff = np.asarray(ff, np.int64)
        budget = 4000
        h, e0, e1, fitted = fit_refine_step(vv, ff, 0.02, budget)
        self.assertTrue(fitted)
        self.assertLessEqual(e1, budget, h)
        self.assertGreater(e0, budget)


class MatExport(unittest.TestCase):
    """Экспорт по углам атаки в .mat (MATLAB)."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_export_mat(self):
        import numpy as np
        from postprocessing.report import export_mat
        from scipy.io import loadmat
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, "polar.mat")
        rows = [dict(aoa=-2.0, cl=0.1, cd=0.02, cm=0.01, converged=True),
                dict(aoa=0.0, cl=0.3, cd=0.021, cm=0.005, converged=False),
                dict(aoa=4.0, cl=0.6, cd=0.03, cm=-0.01, converged=True)]
        out = export_mat(path, rows, meta={"mach": 0.2, "rho": 1.225})
        self.assertTrue(os.path.isfile(out) and out.endswith(".mat"))
        data = loadmat(out)
        aoa = data["aoa"].ravel()
        self.assertEqual(len(aoa), 3)          # «Проверить» включена
        self.assertAlmostEqual(float(data["cl"].ravel()[1]), 0.3, places=6)
        self.assertAlmostEqual(float(data["mach"].ravel()[0]), 0.2, places=6)
        self.assertAlmostEqual(float(data["k"].ravel()[0]), 5.0, places=3)


class SoftPause(unittest.TestCase):
    """Мягкая пауза не убивает текущий расчёт SU2."""

    def test_request_pause_keeps_worker(self):
        from solver.workers import SessionRunner
        r = SessionRunner.__new__(SessionRunner)
        r._pause_requested = False
        r._cancel_requested = False
        r._worker = Mock()
        r.request_pause()
        self.assertTrue(r._pause_requested)
        r._worker.stop.assert_not_called()     # точка продолжает считаться
        r.request_cancel()
        r._worker.stop.assert_called_once()    # отмена — жёсткая


class ResultsAndSweep(unittest.TestCase):
    """Несошедшиеся точки в данных; пропуск посчитанных точек серии."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _window(self):
        import ui.main_window as MW
        tf = tempfile.NamedTemporaryFile(suffix=".su2", delete=False)
        tf.close()
        self.addCleanup(os.unlink, tf.name)
        MW.MESH_FILE = tf.name           # для _sweep_signature
        from ui.main_window import MainWindow
        w = MainWindow.__new__(MainWindow)
        QMainWindow.__init__(w)
        w.log_text = QTextEdit()
        w.table = QTableWidget(0, 6)
        w.all_results = []
        w.plot_canvas = Mock()
        w.bodies = []
        return w

    def test_results_rows_include_pending(self):
        from ui.main_window import QTableWidgetItem
        w = self._window()
        w.table.setRowCount(2)
        # сошедшаяся точка
        for c, v in enumerate(("0.0", "0.3000", "0.02100", "0.0050", "14.3",
                               "OK")):
            w.table.setItem(0, c, QTableWidgetItem(v))
        # несошедшаяся («Проверить») — коэффициенты есть
        for c, v in enumerate(("2.0", "0.4500", "0.03000", "0.0100", "15.0",
                               "Проверить")):
            w.table.setItem(1, c, QTableWidgetItem(v))
        rows = w._results_rows()
        self.assertEqual(len(rows), 2, rows)
        self.assertEqual([r["converged"] for r in rows], [True, False])
        # строка с ошибкой — отбрасывается
        w.table.setRowCount(3)
        for c, v in enumerate(("4.0", "", "", "", "", "Ошибка расчета")):
            w.table.setItem(2, c, QTableWidgetItem(v))
        self.assertEqual(len(w._results_rows()), 2)

    def test_sweep_signature_changes(self):
        w = self._window()
        w.flight = Mock()
        class _F:
            speed_m_s = 50.0
            altitude_m = 500.0
            aoa_deg = 3.0
            def to_physics_dict(self):
                return {"speed": 50.0, "altitude": 500.0, "mach": 0.15,
                        "beta": 0.0}
        w.flight = _F()
        w.update_isa = lambda: None
        w.get_physics = lambda: w.flight.to_physics_dict()
        w.get_solver = lambda: "RANS"
        w.get_turb_model = lambda: "SA"
        w.combo_mesh_quality = Mock(currentText=lambda: "Средняя")
        w.chk_use_ramp_aoa = None
        w.chk_cfl_aggressive = None
        w.get_symmetry_plane_axes = lambda: []
        sig1 = w._sweep_signature()
        self.assertIsNotNone(sig1)
        # изменение скорости меняет подпись
        w.flight.to_physics_dict = lambda: {"speed": 60.0, "altitude": 500.0,
                                            "mach": 0.15, "beta": 0.0}
        self.assertNotEqual(sig1, w._sweep_signature())

    def test_sweep_computed_matching_only(self):
        from ui.main_window import QTableWidgetItem
        w = self._window()
        w.table = QTableWidget(1, 6)
        for c, v in enumerate(("0.0", "0.3", "0.02", "0.0", "15", "OK")):
            w.table.setItem(0, c, QTableWidgetItem(v))
        w.get_physics = lambda: {}
        w.get_solver = lambda: "RANS"
        w.get_turb_model = lambda: "SA"
        w.combo_mesh_quality = Mock(currentText=lambda: "Средняя")
        w.chk_use_ramp_aoa = None
        w.chk_cfl_aggressive = None
        w.get_symmetry_plane_axes = lambda: []
        w._last_sweep_sig = w._sweep_signature()
        got = w._sweep_computed_aoa([0.0, 2.0, 4.0])
        self.assertEqual(got, [0.0])
        # настройки поменялись — ничего не «посчитано»
        w._last_sweep_sig = ("другая",)
        self.assertEqual(w._sweep_computed_aoa([0.0, 2.0]), [])


class SimplifyPreview(unittest.TestCase):
    """Живой предпросмотр упрощения: считает поверхность без записи."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_preview_decimate_and_subdivide(self):
        import pyvista as pv
        from ui.main_window import MainWindow
        w = MainWindow.__new__(MainWindow)
        sphere = pv.Sphere(phi_resolution=120, theta_resolution=120)
        self.assertGreater(sphere.n_cells, 20000)
        small = w._simplify_preview(sphere, 4000)
        self.assertLess(small.n_cells, 6000)
        self.assertEqual(small.n_open_edges, 0)
        big = w._simplify_preview(pv.Sphere(phi_resolution=40,
                                            theta_resolution=40), 30000)
        self.assertGreater(big.n_cells, 20000)


class RuleUnits(unittest.TestCase):
    """Единицы правил: длина/углы/масса + «Применить»."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_display_conversion(self):
        from ui.main_window import rule_display_value
        # м → мм/см/дюйм
        self.assertEqual(rule_display_value(1.5, "length", "мм"),
                         "1500 мм")
        self.assertEqual(rule_display_value(0.0254, "length", "дюйм"),
                         "1 дюйм")
        # углы: база °, рад = /57.2958
        self.assertEqual(rule_display_value(57.29577951308232, "angle",
                                            "рад"), "1 рад")
        # масса: кг → т
        self.assertEqual(rule_display_value(5000.0, "mass", "т"), "5 т")
        # BETWEEN
        self.assertEqual(rule_display_value([1.0, 2.0], "length", "см"),
                         "[100, 200] см")
        # посторонний параметр — без изменений
        self.assertEqual(rule_display_value(0.42, "cl", "мм"), "0.42")

    def test_apply_rule_units_updates_table(self):
        from ui.main_window import MainWindow, QTableWidget
        from optimization.rules import (Rule, RuleOperator, RuleSeverity,
                                        RuleSet)
        w = MainWindow.__new__(MainWindow)
        QMainWindow.__init__(w)
        w.log_text = QTextEdit()
        w.rules_table = QTableWidget(0, 6)
        rs = RuleSet()
        rs.add(Rule("Размах", "span", RuleOperator.GE, 1.5))     # м
        rs.add(Rule("Стреловидность", "sweep", RuleOperator.LE, 30.0))  # °
        rs.add(Rule("Масса", "mass", RuleOperator.LE, 500.0))    # кг
        rs.add(Rule("Качество", "k", RuleOperator.GE, 15.0))     # безразмерный
        w.rule_set = rs
        w.update_rules_table()
        self.assertEqual(w.rules_table.item(0, 3).text(), "1.5 м")
        w.apply_rule_units("мм", "рад", "т")
        self.assertEqual(w.rules_table.item(0, 3).text(), "1500 мм")
        self.assertAlmostEqual(
            float(w.rules_table.item(1, 3).text().split()[0]),
            30.0 / 57.29577951308232, places=4)
        self.assertEqual(w.rules_table.item(2, 3).text(), "0.5 т")
        self.assertEqual(w.rules_table.item(3, 3).text(), "15.0")


class GoalsAndPoints(unittest.TestCase):
    """Таблица точек растёт вниз; экспорт .mat подключён к странице."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_specials_page_has_mat_button(self):
        from ui.analysis_pages import build_specials_page
        page, w = build_specials_page(on_mat=lambda: None)
        self.assertIn("btn_mat", w)
        self.assertIn("mat", w["btn_mat"].text().lower())


if __name__ == "__main__":
    unittest.main(verbosity=2)

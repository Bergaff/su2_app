"""Запуск отдельно от qt_stubs: python tests/test_report_export.py."""
import json
import math
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PyQt5.QtWidgets import QApplication, QDoubleSpinBox, QMainWindow, QTableWidget, QTextEdit
from postprocessing import build_polar, integrated_characteristics
from ui.analysis_pages import build_specials_page
from ui.main_window import MainWindow, QFileDialog, QMessageBox


class ExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        w = self.w = MainWindow.__new__(MainWindow)
        QMainWindow.__init__(w)
        w.log_text = QTextEdit()
        w.table = QTableWidget(0, 6)
        w.all_results = []
        w.plot_canvas = Mock()
        w.page_specials, w.sp_w = build_specials_page()
        w.ae_w = {"span": QDoubleSpinBox()}
        w.ae_w["span"].setValue(15)
        w._project_path = None
        w.session_runner = None
        w.bodies = []

    def test_report_settings(self):
        w = self.w
        w.sp_w["project_name"].setText("Проект 2")
        w.sp_w["template"].setCurrentText("полный")
        w.sp_w["rho"].setValue(1.1023)
        w.ae_w["span"].setValue(9)
        params = w._report_params()
        w._restore_report_params({})
        self.assertEqual(w.sp_w["rho"].value(), 1.225)
        w._restore_report_params(params)
        self.assertEqual(w._report_params(), params)

    def test_project_save(self):
        w = self.w
        w._project_data = Mock(return_value={"bodies": [], "name": "Крыло"})
        path = self.folder / "тест.json"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path)[:-5], "")) as dialog:
            w.save_project()
            w.save_project()
            dialog.assert_called_once()
            dialog.return_value = ("", "")
            w.save_project_as()
            self.assertEqual(w._project_path, str(path))
            dialog.return_value = (str(self.folder / "copy.json"), "")
            w.save_project_as()
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["name"], "Крыло")
        self.assertEqual(w._project_path, str(self.folder / "copy.json"))
        w._apply_project = Mock()
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")):
            w.load_project()
        self.assertEqual(w._project_path, str(path))
        w.project_saved = False
        with patch.object(QMessageBox, "warning") as warn:
            w._write_project(str(self.folder / "missing" / "bad.json"))
            warn.assert_called_once()
        self.assertFalse(w.project_saved)
        self.assertEqual(w._project_path, str(path))

    def test_formats_and_current_rows(self):
        w = self.w
        self.assertEqual(w.sp_w["rho"].value(), 1.225)
        for i in range(3):
            w.add_result(dict(aoa=i, cl=0.123456 + i, cd=0.001, error=False))
        self.assertEqual(w.table.item(0, 4).text(), "123.46")
        with patch("ui.workspace.report_error"):
            w.add_result(dict(aoa=4, cl=4, cd=0.1, error=True))
        w.add_result(dict(aoa=5, cl=5, cd=0.1, error=False, converged=False))
        self.assertNotEqual(w.table.item(4, 5).text(), "OK")
        self.assertIn("Сходимость", w.table.item(4, 5).toolTip())
        self.assertEqual(w._polar_chars()["n_points"], 3)
        w.table.item(1, 1).setText("0.333")
        w.sp_w["template"].setCurrentText("полный")
        w.sp_w["project_name"].setText("<Тест>")
        w._last_balance = {"m_total": 10}
        with patch.object(QFileDialog, "getSaveFileName") as dialog, \
                patch("physics.balance.format_report", return_value="Баланс <1>"), \
                patch.object(type(w), "_ask_report_options",
                             side_effect=[(".txt", None, False),
                                          (".html", None, False)]):
            dialog.return_value = (str(self.folder / "out"), "Текст (*.txt)")
            w.export_analysis_report()
            dialog.return_value = (str(self.folder / "web.html"), "HTML (*.html)")
            w.export_analysis_report()
            dialog.return_value = (str(self.folder / "current.csv"), "")
            w.export_polar_csv()
        self.assertNotIn("Внимание", w.sp_w["out"].toPlainText())
        txt = (self.folder / "out.txt").read_text(encoding="utf-8")
        self.assertNotIn("<html>", txt)
        self.assertIn("Баланс <1>", txt)
        html = (self.folder / "web.html").read_text(encoding="utf-8")
        self.assertIn("&lt;Тест&gt;", html)
        self.assertIn("Баланс &lt;1&gt;", html)
        csv = (self.folder / "current.csv").read_bytes()
        self.assertEqual(csv, (self.folder / "out_polar.csv").read_bytes())
        self.assertEqual(len(csv.splitlines()), 4)
        self.assertIn(b";0.123456;", csv)
        self.assertIn(b";0.333000;", csv)
        self.assertNotIn(b"nan", csv)

    def test_degenerate_polar(self):
        rows = [dict(aoa=0, cl=0, cd=0.1)] * 3 + [dict(aoa=1, cl=1, cd=0.2, error=True)]
        ch = integrated_characteristics(build_polar(rows), 10, weight_n=10)
        self.assertTrue(math.isnan(ch["cl_alpha_deg"]))
        self.assertTrue(math.isnan(ch["oswald_e"]))
        self.assertNotIn("v_stall", ch)


if __name__ == "__main__":
    unittest.main()

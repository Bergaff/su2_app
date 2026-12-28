"""Запуск отдельно от qt_stubs: python tests/test_engineering.py."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
from zipfile import ZipFile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PyQt5.QtWidgets import QApplication, QWidget, QMessageBox
import ui.main_window as mw
from ui.engineering import Engineering, HEADERS
from ui.series import Series, read_plan
from solver.session import CalculationSession
from solver.config_builder import _inc_velocity, build_su2_config
from solver.workers import parse_history
from postprocessing import engineering as eng, exports


class Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.rows = [dict(aoa=i, cl=i*.1, cd=.02+i*i*.001, cm=-.01*i,
                          speed=v, altitude=100, beta=0, error=False, rho=1.2, area=10)
                     for v in (30, 60) for i in (0, 2, 4)]

    def test_analysis(self):
        rows = self.rows[:3]
        p = eng.performance(rows, 500, 10, 1.2, 100000, .8, 5000, 500)
        self.assertAlmostEqual(p[0]["required"], p[0]["drag"]*p[0]["speed"])
        self.assertAlmostEqual(p[0]["distance"], 500*p[0]["k"])
        self.assertAlmostEqual(eng.target_angles(eng.build_polar(rows), .3)[0], 3)
        self.assertAlmostEqual(eng.gci([1, 8, 64], [16, 4, 1])[0], 2)
        with self.assertRaises(ValueError):
            eng.gci([1, 8, 64], [1, 3, 2])
        with self.assertRaises(ValueError):
            eng.grid(["1:10000:1", "0", "1", "0"])

    def test_plan_resume(self):
        plan = eng.grid(["20:60:10", "0:3000:1000", "-4:16:2", "0:10:5"])
        self.assertEqual(len(plan), 660)
        session = CalculationSession(str(self.root))
        session.start_new("series", "RANS", {}, (1, 10, 0, 0, 0), ["airfoil"],
                          [p["aoa"] for p in plan], plan=plan)
        session.turb_model = "SST"
        session.mark_point_processed(0)
        session.mark_paused()
        new = CalculationSession(str(self.root))
        self.assertTrue(new.load())
        self.assertEqual(new.turb_model, "SST")
        self.assertEqual(new.next_index, 1)
        self.assertEqual(len(set(new.case_dirs)), 660)
        new.select_point(1)
        cfg = build_su2_config(-4, new.physics, "EULER", new.ref_data)
        self.assertIn("SIDESLIP_ANGLE= 5.0", cfg)
        self.assertAlmostEqual(sum(i*i for i in _inc_velocity(20, -4, 5)), 400)
        csv = self.root/"m.csv"
        csv.write_text("V;H;A;B\n20;0;-4;5\n")
        self.assertEqual(read_plan(csv), [plan[1]])

    def test_history(self):
        (self.root/"history.csv").write_text(
            "CL,CD,CMy,CMz,CSF,rms[P]\n" + ".2,.05,-.1,.5,.4,-6\n"*20)
        result = parse_history(self.root)
        self.assertEqual(result["cm"], -.1)
        self.assertEqual(result["cmz"], .5)
        self.assertEqual(result["spread"]["cl"], 0)

    def test_mesh_quality_warning_does_not_block_start(self):
        import time
        from config.settings import MESH_DIAGNOSIS
        app = QApplication.instance() or QApplication([])
        mesh = self.root / "mesh.su2"
        with patch.object(mw, "QtInteractor", return_value=Mock(interactor=QWidget())), \
             patch.object(mw, "_LICENSE_AVAILABLE", False), \
             patch.object(mw.MainWindow, "_check_pending_session"), \
             patch.object(mw, "MESH_FILE", str(mesh)), \
             patch.object(mw, "PREVIEW_MESH", str(self.root / "preview.vtk")), \
             patch.object(mw, "WORK_DIR_BASE", str(self.root)), \
             patch.object(mw.QMessageBox, "warning") as warning, \
             patch.object(mw.QMessageBox, "critical") as critical, \
             patch.dict(MESH_DIAGNOSIS, body_fitted=False, flat=[], unresolved=[], reason="fallback"):
            w = mw.MainWindow()
            w.validate_rules_before_run = Mock(return_value=True)
            w.calculate_reference_data = Mock(return_value=(1, 12, .25, 0, 0))
            w._launch_session_runner = Mock()
            # Фрагмент файла для проверки маркеров. Решатель не запускаем.
            base = ("% mesh\n" * 800 + "NPOIN= 2\n0 0 0 0\n1 1 1 1\n"
                    "MARKER_TAG= airfoil\nMARKER_ELEMS= 1\n"
                    "MARKER_TAG= farfield\nMARKER_ELEMS= 1\n")
            for planes in ([], ["xz"]):
                with self.subTest(planes=planes):
                    w._symmetry_planes = [dict(axis=p, enabled=True, offset=0.) for p in planes]
                    mesh.write_text(base + ("MARKER_TAG= symmetry_xz\nMARKER_ELEMS= 1\n"
                                            if planes else ""))
                    w._mesh_start_time = time.time()
                    w.on_mesh_finished(True, "OK", [])
                    w._launch_session_runner.reset_mock()
                    w._license = None
                    w.btn_run.click()
                    w._launch_session_runner.assert_not_called()
                    warning.assert_called_once()
                    warning.reset_mock()
                    w._license = Mock()
                    w._license.is_calculation_allowed.return_value = (True, "")
                    w._license.acquire_run_token.return_value = (True, "OK")
                    w.btn_run.click()
                    w._license.acquire_run_token.assert_called_once()
                    w._launch_session_runner.assert_called_once()
                    self.assertTrue(w.mesh_ready)
                    self.assertEqual(w.session.symmetry_planes, planes)
                    self.assertTrue(w._ensure_mesh_ready())
                    self.assertIn("fallback", w.log_text.toPlainText())
            critical.assert_not_called()
            warning.assert_not_called()
            for bad in (base, base.replace("airfoil", "other")+"MARKER_TAG= symmetry_xz\nMARKER_ELEMS= 1\n", None):
                if bad is None:
                    mesh.unlink()
                else:
                    mesh.write_text(bad)
                w.mesh_ready = True
                w._launch_session_runner.reset_mock()
                w.start_calculation()
                w._launch_session_runner.assert_not_called()
                self.assertFalse(w.mesh_ready)
            self.assertEqual(critical.call_count, 3)
            w.project_saved = True
            w.close()

    def test_guides_and_automatic_flow(self):
        from ui import workspace
        import pyvista as pv
        import numpy as np
        app = QApplication.instance() or QApplication([])
        plot = Mock(interactor=QWidget())
        with patch.object(mw, "QtInteractor", return_value=plot), \
             patch.object(mw, "_LICENSE_AVAILABLE", False), \
             patch.object(mw.MainWindow, "_check_pending_session"), \
             patch.object(mw.MainWindow, "_check_first_launch"), \
             patch.object(workspace, "QSettings") as settings:
            settings.return_value.value.side_effect = lambda key, default, **kw: default
            w = mw.MainWindow()
            w.resize(960, 600)
            w.show()
            app.processEvents()
            from PyQt5.QtCore import Qt
            self.assertIs(w.menuBar().cornerWidget(Qt.TopLeftCorner), w.save_button)
            from ui.guides import CATEGORIES, catalog
            from ui.guide_buttons import populate
            from PyQt5.QtWidgets import QMenu, QGroupBox, QToolButton
            items = catalog(w)
            self.assertEqual(len(items), 55)
            self.assertEqual(len({title for _, title, _ in items}), len(items))
            self.assertEqual(set(CATEGORIES), {key for key, _, _ in items})
            menu = QMenu()
            populate(menu, w)
            self.assertEqual(len(menu.actions()), len(CATEGORIES))
            self.assertEqual(sum(len(a.menu().actions()) for a in menu.actions()), len(items))
            groups = w.settings_stack.findChildren(QGroupBox)
            self.assertTrue(groups)
            for group in groups:
                button = group.findChild(QToolButton, 'guideInfo', Qt.FindDirectChildrenOnly)
                self.assertIsNotNone(button, group.title())
                self.assertTrue(group.property("guideTitle"), group.title())
                button.menu().aboutToShow.emit()
                choices = button.menu().actions()
                self.assertTrue(choices, group.title())
                self.assertIsNone(choices[0].menu(), group.title())
            mesh_help = w.combo_mesh_quality.parentWidget().findChild(QToolButton, 'guideInfo')
            self.assertTrue(any('Gmsh' in a.text() for a in mesh_help.menu().actions()))
            self.assertFalse(any('Закрылки' in a.text() for a in mesh_help.menu().actions()))
            w.tree.setCurrentItem(w.item_wing)
            w.section_help.menu().aboutToShow.emit()
            next(a for a in w.section_help.menu().actions() if 'NACA' in a.text()).trigger()
            self.assertIs(w.tour.target, w.w_naca)
            for i, key in enumerate(CATEGORIES, 1):
                w.tour.category.setCurrentIndex(i)
                self.assertEqual(w.tour.route.count(), sum(row[0] == key for row in items))
                for j in range(w.tour.route.count()):
                    w.tour.route.setCurrentIndex(j)
                    self.assertEqual(w.tour.groups[w.tour.route.currentData()], key)
            w.tour.close()
            w.tree.setCurrentItem(w.item_components)
            workspace.start_tour(w)
            for i, (title, steps) in enumerate(w.tour.routes):
                w.tour.route.setCurrentIndex(i)
                for j in range(len(steps)):
                    w.tour.step(j)
                    app.processEvents()
                    self.assertFalse(w.tour.focus_rect.isEmpty(), (title, j))
                    self.assertTrue(w.rect().contains(w.tour.card.geometry()), (title, j))
            w.tour.close()
            self.assertIs(w.tree.currentItem(), w.item_components)
            from ui.guides import extra_routes
            for _, title, steps in extra_routes(w):
                workspace.start_tour(w, target=steps[0][1])
                self.assertEqual(w.tour.route.currentText(), title)
                w.tour.close()
                app.processEvents()
            w.tree.setCurrentItem(w.item_flaps_slats)
            for button, target in [(w.flap_help, w.flap_enabled), (w.slat_help, w.slat_enabled)]:
                button.click()
                self.assertIs(w.tour.target, target)
                self.assertFalse(target.isChecked())
                w.tour.step(next(i for i, step in enumerate(w.tour.steps) if step[1] is w.btn_gen_wing))
                w.tour.open_step.click()
                app.processEvents()
                self.assertIsNone(w.tour)
                self.assertIs(w.tree.currentItem(), w.item_wing)
                self.assertFalse(w.bodies)
                w.tree.setCurrentItem(w.item_flaps_slats)
                target.click()
            self.assertFalse(w.flap_slide.isEnabled())  # простой: без сдвига
            self.assertTrue(w.flap_hinge_depth.isEnabled() and w.slat_slide.isEnabled())
            w.flap_kind.setCurrentIndex(1)  # щелевой: сдвиг включён
            self.assertTrue(w.flap_slide.isEnabled())
            self.assertFalse(w.slat_chord_ratio.isEnabled())
            w.session = CalculationSession(str(self.root))
            w.session.results = self.rows
            for i in range(len(self.rows)):
                folder = self.root / str(i)
                folder.mkdir()
                w.session.case_dirs.append(str(folder))
                if i < 3:
                    grid = pv.ImageData(dimensions=(3,3,3)).cast_to_unstructured_grid()
                    grid["Pressure"] = np.arange(grid.n_points) + i
                    grid["Velocity"] = np.ones((grid.n_points,3))
                    grid.save(folder / "surface_flow.vtu")
                    grid.save(folder / "flow.vtu")
            self.rows[1]["error"] = True
            w._restore_rows(self.rows)
            w.tree.setCurrentItem(w.item_flow_viz)
            self.assertEqual(w.flow_point.count(), 2)
            self.assertIn("Pressure", w.flow_range.text())
            w.combo_scalar.setCurrentText("Velocity")
            self.assertIn("Velocity_mag", w.flow_range.text())
            w.flow_point.setCurrentIndex(1)
            self.assertEqual(Path(w.surface_path).parent.name, "2")
            self.assertIn("Velocity_mag", w.flow_range.text())
            w.field_position.setValue(1)
            w.field_mode.setCurrentText("Сечение")
            self.assertIsNotNone(w.current_volume_mesh)
            self.assertIn("Velocity_mag", w.flow_range.text())
            w.mode_box.setCurrentIndex(1)
            self.assertFalse(w.combo_scalar.isEnabled())
            self.assertIsNone(w.current_surface_mesh)
            self.assertFalse(w.flow_range.text())
            w.hide()
            w.deleteLater()

    def test_compact_workspace(self):
        from ui import i18n, workspace, studio
        from PyQt5.QtCore import QSettings
        from PyQt5.QtCore import Qt, QPoint, QPointF, QTimer
        from PyQt5.QtGui import QWheelEvent
        from PyQt5.QtWidgets import QPlainTextEdit
        app = QApplication.instance() or QApplication([])
        plot = Mock(interactor=QWidget())
        prefs = QSettings(str(self.root / "interface.ini"), QSettings.IniFormat)
        with patch.object(mw, "QtInteractor", return_value=plot), \
             patch.object(mw, "_LICENSE_AVAILABLE", False), \
             patch.object(mw.MainWindow, "_check_pending_session"), \
             patch.object(mw.MainWindow, "_check_first_launch"), \
             patch.object(i18n, "_LANGUAGE", "ru"), patch.object(i18n,"QSettings"), \
             patch.object(workspace,"QSettings",return_value=prefs):
            w=mw.MainWindow()
            w.resize(960,600)
            w.show()
            app.processEvents()
            from PyQt5.QtWidgets import QAbstractSpinBox, QDoubleSpinBox, QSpinBox, QInputDialog
            from PyQt5.QtTest import QTest
            self.assertLessEqual(w.width(),960)
            self.assertIs(w.tree.currentItem(), w.item_components)
            self.assertFalse(w.build_now.isEnabled())
            self.assertEqual(w.steps[0].height(), w.build_now.height())
            menu = w.menuBar()
            first = menu.actionGeometry(menu.actions()[0])
            self.assertLessEqual(abs(first.center().y() - menu.rect().center().y()), 1)
            self.assertEqual([b.property("stage") for b in w.steps], ["active"] + ["waiting"]*3)
            for box in w.findChildren((QDoubleSpinBox, QSpinBox)):
                self.assertEqual(box.buttonSymbols(), QAbstractSpinBox.NoButtons)
            self.assertLess(w.w_span.maximumWidth(), 120)
            self.assertEqual(w.w_span.maximumWidth(), w.w_naca.maximumWidth())
            w.tree.setCurrentItem(w.item_wing)
            span = w.w_span.value()
            QTest.keyClick(w.w_span, Qt.Key_Up)
            self.assertAlmostEqual(w.w_span.value(), span + w.w_span.singleStep())
            w.w_span.setValue(span)
            dialog = QInputDialog(w)
            dialog.setInputMode(QInputDialog.DoubleInput)
            dialog.show()
            app.processEvents()
            self.assertEqual(dialog.findChild(QDoubleSpinBox).buttonSymbols(), QAbstractSpinBox.NoButtons)
            dialog.close()
            w.steps[1].click()
            self.assertEqual(w.steps[1].property("stage"), "active")
            self.assertFalse(w.btn_run.isEnabled())
            self.assertTrue(w.invitation.isVisible())
            self.assertIsNone(getattr(w, "tour", None))
            w.decline_tour.click()
            self.assertTrue(prefs.value("tourAnswered", type=bool))
            self.assertFalse(w.invitation.isVisible())
            self.assertIsNone(getattr(w, "tour", None))
            # Window growth should go entirely to the scene, including after
            # the user has dragged either handle and toggled the inspector.
            w.tree.setCurrentItem(w.item_mesh)
            app.processEvents()
            left = w.left_panel_splitter.sizes()
            scene = w.plotter_widget.width()
            toolbar = w.panel_button.parentWidget()
            toolbar_height = toolbar.height()
            w.resize(1920, 1080)
            app.processEvents()
            self.assertEqual(w.left_panel_splitter.sizes(), left)
            self.assertEqual(w.plotter_widget.width(), scene + 960)
            self.assertEqual(toolbar.height(), toolbar_height)
            w.outer_splitter.moveSplitter(580, 1)
            w.left_panel_splitter.moveSplitter(215, 1)
            app.processEvents()
            manual = w.left_panel_splitter.sizes()
            self.assertEqual(manual[0], 215)
            self.assertNotEqual(manual[1], left[1])
            w.resize(1240, 700)
            app.processEvents()
            self.assertEqual(w.left_panel_splitter.sizes(), manual)
            w.panel_button.click()
            w.resize(960, 600)
            app.processEvents()
            self.assertEqual(w.tree.width(), manual[0])
            self.assertTrue(w.tree.isVisible())
            self.assertTrue(w.settings_container.isHidden())
            w.panel_button.click()
            app.processEvents()
            self.assertEqual(w.left_panel_splitter.sizes(), manual)
            w.tree.setCurrentItem(w.item_rules)
            w.panel_button.click()
            search = studio.Commands(w)
            search.show()
            search.query.setText("mesh")
            search.choose()
            self.assertIs(w.tree.currentItem(), w.item_mesh)
            self.assertTrue(w.settings_container.isVisible())
            w.tree.setCurrentItem(w.item_rules)
            w.theme_action.trigger()
            self.assertTrue(prefs.value("darkMode",type=bool))
            app.processEvents()
            for area in (w.bodies_table, w.log_text):
                self.assertEqual(area.palette().base().color().name(), "#1c2938")
            self.assertEqual(w.build_now.palette().button().color().name(), "#27384b")
            w.theme_action.trigger()
            actor = Mock()
            w.bodies = [dict(name="example.stl",role="wing",visible=True,actor=actor)]
            studio.parts(w)
            w.steps[2].click()
            self.assertTrue(w.build_now.isEnabled())
            self.assertEqual(w.steps[0].property("stage"), "ready")
            self.assertEqual(w.steps[2].property("stage"), "active")
            self.assertEqual(w.steps[3].property("stage"), "waiting")
            self.assertEqual(w.steps[1].property("stage"), "ready")
            w.steps[1].click()
            speed = w.input_speed.value()
            w.input_speed.setValue(speed + 1)
            w.steps[2].click()
            self.assertEqual(w.steps[1].property("stage"), "waiting")
            w.input_speed.setValue(speed)
            self.assertEqual(w.steps[1].property("stage"), "ready")
            w.set_calculation_buttons_enabled(pause=True, cancel=True)
            self.assertFalse(w.build_now.isVisible())
            self.assertTrue(w.ribbon_btn_pause.isVisible())
            w.set_calculation_buttons_enabled(resume=True, cancel=True)
            self.assertTrue(w.ribbon_btn_resume.isVisible())
            self.assertFalse(w.ribbon_btn_pause.isVisible())
            w.set_calculation_buttons_enabled()
            self.assertTrue(w.build_now.isEnabled())
            w.tree.setCurrentItem(w.item_rules)
            w.part_nodes[0].setCheckState(0, Qt.Unchecked)
            actor.SetVisibility.assert_called_with(False)
            self.assertTrue(w.bodies[0]["visible"])
            studio.show_all(w)
            actor.SetVisibility.assert_called_with(True)
            w.scene_bar.edges.click()
            actor.GetProperty().SetEdgeVisibility.assert_called_with(True)
            w.bodies = []
            studio.parts(w)
            app.processEvents()
            self.assertIn("кПа",w.lbl_isa.text())
            w.input_speed.setValue(72)
            self.assertTrue(w.btn_apply_flight.isEnabled())
            w.btn_apply_flight.click()
            self.assertFalse(w.btn_apply_flight.isEnabled())
            preset=w.combo_flight_preset
            preset.setCurrentIndex(0)
            speed=w.input_speed.value()
            preset.setCurrentIndex(preset.count()-1)
            self.assertEqual(w.input_speed.value(),speed)
            scroll=w._settings_scroll.verticalScrollBar()
            scroll.setValue(0)
            for field in [w.input_speed,preset]:
                event=QWheelEvent(QPointF(4,4),QPointF(10,10),QPoint(0,-40),
                                  QPoint(0,-120),Qt.NoButton,Qt.NoModifier,
                                  Qt.ScrollUpdate,False)
                app.sendEvent(field,event)
            self.assertGreater(scroll.value(),0)
            self.assertEqual(w.input_speed.value(),speed)
            self.assertEqual(preset.currentIndex(),preset.count()-1)
            orig=w.combo_solver.currentText()
            for code,unit,btn in [('en','kPa','Build'),('ru','кПа','Построить')]:
                i18n.set_language(w,code)
                app.processEvents()
                self.assertIn(unit,w.lbl_isa.text())
                self.assertEqual(w.build_now.text(),btn)
                self.assertEqual(w.combo_solver.currentText(),orig)
            workspace.start_tour(w)
            for i in range(5):
                app.processEvents()
                self.assertEqual(w.tour.index,i)
                self.assertTrue(w.rect().contains(w.tour.card.geometry()))
                w.tour.next.click()
            self.assertIsNone(w.tour)
            self.assertEqual(w.tree.currentItem(),w.item_rules)
            seen=[]
            def inspect():
                dialog=app.activeModalWidget()
                text=dialog.findChild(QPlainTextEdit)
                seen.append(text.verticalScrollBar().maximum()>0 and text.toPlainText().endswith("END"))
                dialog.reject()
            QTimer.singleShot(30,inspect)
            workspace.report_error(w,"CFD",workspace.cfd_error(3,"NaN\n"*500+"END"))
            self.assertEqual(seen,[True])
            w.project_saved=True
            w.close()
            second = mw.MainWindow()
            self.assertFalse(hasattr(second, "invitation"))
            second.project_saved = True
            second.close()
            prefs.remove("tourAnswered")
            third = mw.MainWindow()
            third.accept_tour.click()
            self.assertIsNotNone(third.tour)
            self.assertTrue(prefs.value("tourAnswered", type=bool))
            third.tour.close()
            third.project_saved = True
            third.close()

    def test_project(self):
        app = QApplication.instance() or QApplication([])
        plot = Mock(interactor=QWidget())
        with patch.object(mw, "QtInteractor", return_value=plot), \
             patch.object(mw, "_LICENSE_AVAILABLE", False), \
             patch.object(mw.MainWindow, "_check_pending_session"), \
             patch.object(mw.MainWindow, "_remember"), \
             patch.object(mw.QMessageBox, "warning", side_effect=AssertionError), \
             patch.object(mw.QMessageBox, "question", return_value=QMessageBox.Yes):
            w = mw.MainWindow()
            w._restore_rows(self.rows)
            self.assertEqual(len(w._results_rows()), 3)
            w.mode_box.setCurrentIndex(1)
            self.assertEqual(w._active_rows()[0]["speed"], 60)
            w.table.item(4, 1).setText("0,123")
            self.assertEqual(w._active_rows()[1]["cl"], .123)
            w.result_edits.undo()
            self.assertEqual(w._active_rows()[1]["cl"], .2)
            w.result_edits.redo()
            self.assertTrue(w._active_rows()[1]["edited"])
            w.result_edits.undo()
            w._store_run("База")
            path = str(self.root/"project.json")
            w._write_project(path)
            self.assertEqual(len(json.loads(Path(path).read_text())["results"]), 6)
            w._clear_results()
            w.load_project(path)
            self.assertEqual(w.all_results, self.rows)
            self.assertEqual(w._active_rows()[0]["speed"], 60)
            self.assertEqual(w.run_history[0]["name"], "База")
            self.assertTrue(Series(w).points)
            d = Engineering(w)
            d.other.setCurrentIndex(1)
            self.assertEqual(d.comparison.rowCount(), 3)
            self.assertEqual(len(d.flight), 2)
            exports.document(self.root/"test.pdf", "Пример", d.figure())
            self.assertTrue((self.root/"test.pdf").read_bytes().startswith(b"%PDF"))
            w.project_saved = True
            w.close()

    def test_archive(self):
        src = self.root/"test.stl"
        src.write_text("test")
        data = {"bodies": [{"path": str(src)}]}
        exports.archive(self.root/"project.zip", data)
        with ZipFile(self.root/"project.zip") as z:
            p = json.loads(z.read("project.json"))
            self.assertEqual(z.read(p["bodies"][0]["path"]), b"test")
        self.assertEqual(data["bodies"][0]["path"], str(src))

    def test_office(self):
        try:
            from openpyxl import load_workbook
            from docx import Document
        except ImportError:
            self.skipTest("Установите openpyxl и python-docx")
        from matplotlib.figure import Figure
        exports.document(self.root/"test.docx", "Пример", Figure())
        self.assertIn("Пример", Document(self.root/"test.docx").paragraphs[-1].text)
        exports.workbook(self.root/"test.xlsx", self.rows, [], HEADERS)
        self.assertEqual(load_workbook(self.root/"test.xlsx").active.max_row, 7)


if __name__ == "__main__":
    unittest.main()

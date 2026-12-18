"""Журнал проекта, восстановление и выбор режима для постобработки."""
import math
import json
from datetime import datetime
from pathlib import Path

from PyQt5.QtCore import QSettings, Qt
from PyQt5.QtWidgets import QFileDialog, QInputDialog, QMessageBox
from postprocessing.engineering import condition, label
from postprocessing.exports import archive, atomic


class ResultsMixin:
    def _setup_results(self, menu_bar, file_menu):
        self._recent.aboutToShow.connect(self._recent_projects)
        file_menu.addAction("Восстановить автокопию…", self._recover_backup)
        file_menu.addAction("Архив проекта ZIP…", self._archive_project)
        menu = menu_bar.addMenu("Расчёты")
        menu.addAction("Очередь режимов…", self._series)
        menu.addAction("Анализ и сравнение…", self._engineering)
        menu.addAction("Сохранить вариант…", self._snapshot)
        menu.addAction("Восстановить вариант…", self._recall)

    @staticmethod
    def _settings():
        return QSettings("AeroOpt", "Projects")

    def _remember(self, path):
        settings = self._settings()
        paths = settings.value("recent", [], type=list)
        settings.setValue("recent", [path]+[p for p in paths if p != path][:9])

    def _recent_projects(self):
        self._recent.clear()
        for path in self._settings().value("recent", [], type=list):
            self._recent.addAction(path, lambda checked=False, p=path: self.load_project(p))

    def _autosave(self):
        if not (self.bodies or self.all_results or self._project_path):
            return
        try:
            from PyQt5.QtCore import QStandardPaths
            root = Path(QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation))
            folder = root / "AeroOpt" / "recovery"
            folder.mkdir(parents=True, exist_ok=True)
            data = json.dumps(self._project_data(), ensure_ascii=False, allow_nan=False)
            import hashlib
            digest = hashlib.sha256(data.encode("utf-8")).digest()
            if digest == getattr(self, "_last_backup", None):
                return
            path = folder / f"backup-{datetime.now():%Y%m%d-%H%M%S-%f}.json"
            with atomic(path) as tmp:
                tmp.write_text(data, encoding="utf-8")
            self._last_backup = digest
            self._settings().setValue("backup", str(folder))
            for old in sorted(folder.glob("backup-*.json"))[:-10]:
                old.unlink(missing_ok=True)
        except Exception as exc:
            self.log_text.append(f"Автокопия не создана: {exc}")

    def _recover_backup(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Восстановить копию", self._settings().value("backup", ""), "JSON (*.json)")
        if path:
            self.load_project(path, recovery=True)

    def _archive_project(self):
        path, _ = QFileDialog.getSaveFileName(self, "Архив с геометрией", "AeroOpt.zip", "ZIP (*.zip)")
        if not path:
            return
        if not path.lower().endswith(".zip"):
            QMessageBox.warning(self, "Архив", "Укажите расширение .zip")
            return
        cases = []
        if self.session and self.session.results == self.all_results and self.session_runner and not self.session_runner.isRunning():
            if QMessageBox.question(self, "Файлы SU2",
                                    "Включить доступные поля, сетки и историю последней сессии? "
                                    "Размер может быть большим.") == QMessageBox.Yes:
                cases = self.session.case_dirs
        try:
            archive(path, self._project_data(), cases)
            self.log_text.append(f"Архив сохранён: {path}. Распакуйте и откройте project.json.")
        except Exception as exc:
            QMessageBox.warning(self, "Архив", str(exc))

    def _series(self):
        from ui.series import Series
        dialog = Series(self)
        if dialog.exec_():
            self.start_calculation(plan=dialog.points)

    def _engineering(self):
        if not self._results_rows():
            QMessageBox.information(self, "Анализ", "Выберите режим с корректными точками.")
            return
        if self.session_runner and self.session_runner.isRunning():
            QMessageBox.information(self, "Анализ", "Дождитесь окончания серии или поставьте её на паузу.")
            return
        from ui.engineering import Engineering
        Engineering(self).exec_()

    def _store_run(self, name=None):
        if not self.all_results:
            return
        if not name and any(run["rows"] == self.all_results for run in self.run_history):
            return
        self.run_history.append({"name": name or datetime.now().strftime("%d.%m.%Y %H:%M:%S"),
                                 "rows": [dict(row) for row in self.all_results],
                                 "params": self._report_params()})
        self.project_saved = False

    def _snapshot(self):
        if not self.all_results:
            QMessageBox.information(self, "Вариант", "Пока нет результатов.")
            return
        name, ok = QInputDialog.getText(self, "Снимок результатов", "Название варианта")
        if ok and name.strip():
            self._store_run(name.strip())

    def _recall(self):
        if self.session_runner and self.session_runner.isRunning():
            QMessageBox.information(self, "Варианты", "Дождитесь окончания расчёта.")
            return
        if not self.run_history:
            QMessageBox.information(self, "Варианты", "В этом проекте пока нет сохранённых серий.")
            return
        names = [f"{i+1}. {run['name']}" for i, run in enumerate(self.run_history)]
        name, ok = QInputDialog.getItem(self, "История", "Результаты и настройки отчёта",
                                        names, len(names)-1, False)
        if ok:
            run = self.run_history[names.index(name)]
            self._store_run()
            self._restore_report_params(run["params"])
            self._restore_rows(run["rows"])
            self.project_saved = False

    def _restore_rows(self, rows):
        self._clear_results()
        for row in rows:
            self.add_result(dict(row), restoring=True)
        self._change_mode()
        self.btn_copy_csv.setEnabled(bool(rows))
        self.btn_save_csv.setEnabled(bool(rows))

    def _edit_result(self, index, col):
        if col >= 4:
            return
        cell = self.table.item(index, col)
        original = cell.data(Qt.UserRole)
        if not original or original[0] == cell.text():
            return
        from PyQt5.QtWidgets import QUndoCommand
        from PyQt5.QtCore import QSignalBlocker
        before = self.all_results[index]
        try:
            value = float(cell.text().replace(",", "."))
            if not math.isfinite(value) or (col == 2 and value <= 0):
                raise ValueError("Нужно конечное число, Cd > 0")
            if self.session_runner and self.session_runner.isRunning():
                raise ValueError("Дождитесь окончания серии")
        except ValueError as exc:
            with QSignalBlocker(self.table):
                cell.setText(original[0])
            self.log_text.append(str(exc))
            return
        after = dict(before, edited=True)
        after[("aoa", "cl", "cd", "cm")[col]] = value
        for key in ("trace", "rms", "spread", "iters", "cmx", "cmz", "csf"):
            after.pop(key, None)
        owner = self

        class Change(QUndoCommand):
            def redo(self):
                owner._replace_result(index, after)

            def undo(self):
                owner._replace_result(index, before)

        self.result_edits.push(Change("Исправление результата"))

    def _replace_result(self, index, row):
        from PyQt5.QtCore import QSignalBlocker
        self.all_results[index] = row
        with QSignalBlocker(self.table):
            for col, field in enumerate(("aoa", "cl", "cd", "cm")):
                item = self.table.item(index, col)
                text = str(row[field])
                item.setText(text)
                item.setData(Qt.UserRole, (text, row[field]))
            self.table.item(index, 4).setText(f"{row['cl']/row['cd']:.2f}" if row["cd"] > 0 else "—")
            self.table.item(index, 5).setText("Вручную" if row.get("edited") else "OK")
        self.sp_w["out"].clear()
        self._last_balance = self._last_structural = self._last_aeroelastic = None
        self.plot_canvas.update_plots(self._active_rows())
        if self.tree.currentItem() is self.item_flow_viz and not getattr(self, "tour", None):
            self._refresh_flow_points()
        self.project_saved = False

    def _active_rows(self):
        box = vars(self).get("mode_box")
        if box is None or box.currentData() is None:
            return self.all_results
        key = box.currentData()
        return [r for r in self.all_results if condition(r) == key]

    def _register_mode(self, row):
        box = vars(self).get("mode_box")
        if box is None:
            return
        key = condition(row)
        if key not in self._mode_keys:
            self._mode_keys.add(key)
            box.blockSignals(True)
            box.addItem(label(key), key)
            box.blockSignals(False)
        self.table.setRowHidden(self.table.rowCount()-1, key != box.currentData())

    def _change_mode(self):
        key = self.mode_box.currentData()
        for i, row in enumerate(self.all_results):
            self.table.setRowHidden(i, key is not None and condition(row) != key)
        if self.tree.currentItem() is self.item_flow_viz and not getattr(self, "tour", None):
            self._refresh_flow_points()
        self.plot_canvas.update_plots(self._active_rows())
        self.sp_w["out"].clear()
        self._last_balance = self._last_structural = self._last_aeroelastic = None
        rows = self._active_rows()
        if rows:
            for field, attr in (("mach", "mach"), ("rho", "rho"), ("s_ref", "area")):
                if rows[0].get(attr):
                    self.sp_w[field].setValue(rows[0][attr])

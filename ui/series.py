"""Планирование серии режимов."""
import csv
from pathlib import Path
from PyQt5.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit,
                             QFormLayout, QPushButton, QFileDialog, QMessageBox, QTableWidget,
                             QTableWidgetItem, QAbstractItemView, QInputDialog)
from postprocessing.engineering import grid, plan, refine


def read_plan(path):
    if Path(path).suffix.lower() == ".xlsx":
        from openpyxl import load_workbook
        book = load_workbook(path, read_only=True, data_only=True)
        try:
            return plan(book.active.iter_rows(min_row=2, max_col=4, values_only=True))
        finally:
            book.close()
    with open(path, encoding="utf-8-sig") as f:
        rows = csv.reader(f, delimiter=";" if ";" in f.readline() else ",")
        return plan([v.replace(",", ".") for v in row] for row in rows if row)


class Series(QDialog):
    def __init__(self, owner):
        super().__init__(owner)
        self.setProperty("manualTopic", "series")
        self.setWindowTitle("Очередь SU2 · план режимов")
        self.resize(650, 540)
        box = QVBoxLayout(self)
        box.addWidget(QLabel("Одно число, список через пробел или от:до:шаг. "
                             "Высота 0…11 000 м (МСА)."))
        form = QFormLayout()
        box.addLayout(form)
        self.inputs = []
        for title, val in zip(("Скорость, м/с", "Высота, м", "Угол атаки α, °", "Скольжение β, °"),
                              (owner.input_speed.value(), owner.input_alt.value(), owner.input_aoa.value(), 0)):
            edit = QLineEdit(str(val))
            edit.textChanged.connect(self.invalidate)
            self.inputs.append(edit)
            form.addRow(title, edit)
        bar = QHBoxLayout()
        box.addLayout(bar)
        from ui.guide_buttons import dialog_help
        dialog_help(self, layout=bar)
        for title, fn in (("Сформировать", self.generate), ("Уточнить Cl max", self.refine),
                          ("Подобрать α по Cl", self.target), ("Импорт CSV / XLSX", self.load)):
            btn = QPushButton(title)
            btn.clicked.connect(fn)
            bar.addWidget(btn)
        box.addWidget(QLabel("Импорт с заголовком. Столбцы по порядку — V, H, α, β."))
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["V, м/с", "H, м", "α, °", "β, °"])
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        box.addWidget(self.table)
        self.start = QPushButton()
        self.start.clicked.connect(self.accept)
        box.addWidget(self.start)
        self.generate()

    def invalidate(self):
        self.points = []
        self.table.setRowCount(0)
        self.start.setText("Сформируйте план")
        self.start.setEnabled(False)

    def display(self, points):
        self.points = points
        self.table.setRowCount(len(points))
        for i, row in enumerate(points):
            for j, val in enumerate(row.values()):
                self.table.setItem(i, j, QTableWidgetItem(str(val)))
        self.start.setText(f"Запустить серию · точек {len(points)}")
        self.start.setEnabled(True)

    def generate(self):
        try:
            self.display(grid([edit.text() for edit in self.inputs]))
        except ValueError as exc:
            self.invalidate()
            QMessageBox.warning(self, "План", str(exc))

    def from_polar(self, values):
        key = self.parent().mode_box.currentData()
        if key and key[0] is not None:
            for i, v in zip((0, 1, 3), key):
                self.inputs[i].setText(str(v))
        self.inputs[2].setText(" ".join(map(str, values)))
        self.generate()

    def target(self):
        from postprocessing import build_polar
        from postprocessing.engineering import target_angles
        cl, ok = QInputDialog.getDouble(self, "Подбор по текущей поляре",
                                        "Cl для проверочного расчёта", .5, -50, 50, 5)
        if ok:
            p = build_polar(self.parent()._results_rows())
            values = target_angles(p, cl)
            if values:
                self.from_polar(values)
            else:
                QMessageBox.information(self, "Целевой Cl", "Нет пересечений с текущей полярой.")

    def refine(self):
        try:
            self.from_polar(refine(self.parent()._results_rows(), 0.25))
        except ValueError as exc:
            QMessageBox.warning(self, "Уточнение", str(exc))

    def load(self):
        path, _ = QFileDialog.getOpenFileName(self, "План", "", "CSV / Excel (*.csv *.xlsx)")
        if path:
            try:
                self.display(read_plan(path))
            except Exception as exc:
                self.invalidate()
                QMessageBox.warning(self, "План", str(exc))

"""Анализ завершённых режимов в отдельном окне."""
from pathlib import Path
from PyQt5.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
                             QTableWidget, QTableWidgetItem, QDoubleSpinBox,
                             QTabWidget, QLineEdit, QPlainTextEdit, QWidget, QFileDialog,
                             QMessageBox, QAbstractItemView, QHeaderView, QGridLayout, QCheckBox)
from ui.i18n import Combo as QComboBox
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg, NavigationToolbar2QT
from matplotlib.figure import Figure
from postprocessing import engineering as eng
from postprocessing import exports
from postprocessing.report import make_report

HEADERS = dict(aoa="α, °", speed="V, м/с", k="K", drag="Тяга, Н", required="P потр., Вт",
               available="P расп., Вт", climb="Набор, м/с", glide="V план., м/с",
               angle="Угол, °", sink="Снижение, м/с", distance="План., м",
               hours="Время, ч", km="Путь, км")
CURVES = {"Поляра": ("cd", "cl"), "Cl(α)": ("aoa", "cl"), "Cd(α)": ("aoa", "cd"),
          "K(α)": ("aoa", "k"), "Cm(α)": ("aoa", "cm")}


def table():
    t = QTableWidget()
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setAlternatingRowColors(True)
    return t


def fill(t, headers, rows):
    t.setColumnCount(len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.setRowCount(len(rows))
    for i, row in enumerate(rows):
        for j, v in enumerate(row):
            text = "—" if v is None else f"{v:.5g}" if isinstance(v, float) else str(v)
            t.setItem(i, j, QTableWidgetItem(text))
    t.horizontalHeader().setMinimumSectionSize(65)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)


def button(title, fn):
    b = QPushButton(title)
    b.clicked.connect(fn)
    return b


class Engineering(QDialog):
    def __init__(self, owner):
        super().__init__(owner)
        self.setProperty("manualTopic", "reports")
        self.setWindowTitle("AeroOpt · анализ результатов")
        self.resize(1060, 770)
        self.rows = owner._results_rows()
        self.params = owner._report_params()
        self.ar = owner._aspect_ratio_from_ui()
        self.flight = []
        self.inputs = {}
        self.sets = [("Текущий · "+owner.mode_box.currentText(), self.rows)]
        for run in reversed(owner.run_history):
            for key, rows in groups(run["rows"]).items():
                if len(eng.build_polar(rows)["aoa"]):
                    self.sets.append((run["name"]+" · "+eng.label(key), rows))
        outer = QVBoxLayout(self)
        self.tabs = QTabWidget()
        outer.addWidget(self.tabs)
        from ui.guide_buttons import dialog_help
        dialog_help(self, tabs=self.tabs)
        plots = self.page("Сравнение")
        controls = QHBoxLayout()
        plots.addLayout(controls)
        self.curve = QComboBox()
        self.curve.addItems(CURVES)
        self.other = QComboBox()
        self.other.addItem("Без сравнения")
        self.other.addItems([name for name, _ in self.sets[1:]])
        controls.addWidget(self.curve)
        controls.addWidget(self.other, 1)
        self.comparison = table()
        self.comparison.setMaximumHeight(130)
        plots.addWidget(self.comparison)
        self.note = QLabel()
        self.note.setWordWrap(True)
        plots.addWidget(self.note)
        self.chart = self.canvas(plots)
        self.curve.currentIndexChanged.connect(self.compare)
        self.other.currentIndexChanged.connect(self.compare)
        self.compare()
        trends = self.page("Ход расчёта")
        self.traces = [r for r in owner.all_results if r.get("trace")]
        self.point = QComboBox()
        self.point.addItems([f"{eng.label(eng.condition(r))} · α={r['aoa']:g}°" for r in self.traces])
        trends.addWidget(self.point)
        self.trace_metric = QComboBox()
        self.trace_metric.addItems(["Cl", "Cd", "Cm", "log RMS", "K(V) по сериям"])
        trends.addWidget(self.trace_metric)
        self.trend = self.canvas(trends)
        self.point.currentIndexChanged.connect(self.history)
        self.trace_metric.currentIndexChanged.connect(self.history)
        self.history()

        flight = self.page("Лётные характеристики")
        self.form = QGridLayout()
        flight.addLayout(self.form)
        selected = owner._active_rows()[0]
        for key, title, default in (
                ("mass", "Масса, кг", self.params["weight"]),
                ("area", "S, м²", selected.get("area") or self.params["s_ref"]),
                ("rho", "ρ, кг/м³", selected.get("rho") or self.params["rho"]),
                ("power", "Мощность на валу, Вт", 100000),
                ("efficiency", "КПД винта", 0.8), ("energy", "Энергия на валу, Вт·ч", 50000),
                ("height", "Запас высоты, м", 1000), ("target", "Целевой Cl", 0.5)):
            self.input(key, title, default)
        self.flight_text = QLabel()
        self.flight_text.setWordWrap(True)
        flight.addWidget(self.flight_text)
        self.flight_table = table()
        flight.addWidget(self.flight_table)
        self.metric = QComboBox()
        for key in ("drag", "required", "climb", "sink", "k", "hours", "km"):
            self.metric.addItem(HEADERS[key], key)
        flight.addWidget(self.metric)
        self.flight_chart = self.canvas(flight)
        self.metric.currentIndexChanged.connect(self.calculate)
        self.calculate()

        check = self.page("Качество и устойчивость")
        diagnostic = table()
        fill(diagnostic, ["Режим", "α", "Итерации", "Контроль за 20 последних итераций"],
             [[eng.label(eng.condition(r)), r["aoa"], r.get("iters"), eng.quality(r)]
              for r in owner.all_results])
        check.addWidget(diagnostic)
        hint = QLabel("Δ — размах коэффициента. Малый разброс сам по себе не доказывает "
                      "сходимость. Производные — линейная оценка по всем точкам, "
                      "интерпретируйте только на линейном участке.")
        hint.setWordWrap(True)
        check.addWidget(hint)
        self.derivatives = eng.stability(self.rows)+eng.lateral(owner.all_results)
        slopes = QPlainTextEdit("\n".join(self.derivatives) or "Недостаточно данных")
        slopes.setReadOnly(True)
        check.addWidget(slopes)
        check.addWidget(QLabel("GCI · один режим, три подобные 3D-сетки от грубой к точной. "
                               "Введите значения через пробел."))
        bar = QHBoxLayout()
        self.counts = QLineEdit()
        self.counts.setPlaceholderText("Числа ячеек")
        self.values = QLineEdit()
        self.values.setPlaceholderText("Значения Cl или Cd")
        bar.addWidget(self.counts)
        bar.addWidget(self.values)
        bar.addWidget(button("Оценить GCI", self.gci))
        check.addLayout(bar)
        self.verdict = QLabel()
        check.addWidget(self.verdict)
        actions = QHBoxLayout()
        self.include_flight = QCheckBox("Лётные оценки в документ")
        actions.addWidget(self.include_flight)
        actions.addWidget(button("График PNG / SVG", self.image))
        actions.addWidget(button("Excel · все режимы", self.excel))
        actions.addWidget(button("Отчёт PDF / Word", self.report))
        outer.addLayout(actions)

    def page(self, name):
        page = QWidget()
        self.tabs.addTab(page, name)
        return QVBoxLayout(page)

    def canvas(self, layout):
        canvas = FigureCanvasQTAgg(Figure(figsize=(6, 2), tight_layout=True))
        layout.addWidget(NavigationToolbar2QT(canvas, self))
        layout.addWidget(canvas, 2)
        return canvas

    def input(self, key, title, default):
        i = len(self.inputs)
        w = QDoubleSpinBox()
        w.setDecimals(5)
        w.setRange(-100 if key == "target" else 0, 1 if key == "efficiency" else 1e10)
        w.setValue(default)
        self.inputs[key] = w
        self.form.addWidget(QLabel(title), i//4, 2*(i%4))
        self.form.addWidget(w, i//4, 2*(i%4)+1)
        w.valueChanged.connect(self.calculate)

    def history(self):
        self.trend.figure.clear()
        ax = self.trend.figure.subplots()
        col = self.trace_metric.currentIndex()+1
        self.point.setEnabled(col != 5)
        if col == 5:
            curves = eng.speed_curves(self.parent().all_results)
            for title, pairs in curves.items():
                ax.plot(*zip(*pairs), ".-", label=title)
            ax.set(xlabel="V, м/с", ylabel="K")
            if curves:
                ax.legend(fontsize=8)
            else:
                ax.set_title("Нужны разные скорости при одинаковых H, α, β")
        elif self.traces:
            trace = self.traces[self.point.currentIndex()]["trace"]
            ax.plot([r[0] for r in trace], [r[col] for r in trace])
            ax.set(xlabel="Номер записи истории", ylabel=self.trace_metric.currentText())
        else:
            ax.set_title("История итераций недоступна")
        ax.grid(alpha=.25)
        self.trend.draw_idle()

    def compare(self):
        self.chart.figure.clear()
        ax = self.chart.figure.subplots()
        x, y = CURVES[self.curve.currentText()]
        rows = []
        i = self.other.currentIndex()
        for name, data in [self.sets[0]] + ([self.sets[i]] if i else []):
            p = eng.build_polar(data)
            ax.plot(p[x], p[y], ".-", label=name)
            rows.append([name]+eng.summary(data, self.ar))
        if i:
            rows.append(["Δ к текущему, %"] + [
                f"{100*(b-a)/abs(a):+.2f}" if a else "—"
                for a, b in zip(rows[0][1:4], rows[1][1:4])] + ["—"])
        fill(self.comparison, ["Вариант", "Cl max", "Cd min", "K max", "α при K max"], rows)
        note = "Для сравнения сохраните вариант в меню «Расчёты»."
        if i:
            current = self.parent()._active_rows()[0]
            other = self.sets[i][1]
            differences = [name for key, name in (("speed", "скорость"), ("altitude", "высота"),
                           ("beta", "скольжение"), ("area", "площадь"), ("solver", "решатель"),
                           ("nodes", "число узлов")) if current.get(key) != other[0].get(key)]
            if set(eng.build_polar(other)["aoa"]) != set(eng.build_polar(self.rows)["aoa"]):
                differences.append("углы атаки")
            note = ("Условия различаются — " + ", ".join(differences) if differences
                    else "Проверьте геометрию, сетку и опорные величины перед сравнением.")
        self.note.setText(note)
        ax.set(xlabel="α, °" if x == "aoa" else "Cd", ylabel=y.upper())
        ax.grid(alpha=.25)
        ax.legend(fontsize=8)
        self.chart.draw_idle()

    def calculate(self):
        args = {k: w.value() for k, w in self.inputs.items()}
        angles = eng.target_angles(eng.build_polar(self.rows), args.pop("target"))
        text = "Целевой Cl → α: " + (", ".join(f"{a:.2f}°" for a in angles) or "нет пересечения")
        self.flight_chart.figure.clear()
        try:
            self.flight = eng.performance(self.rows, **args)
            best = max(self.flight, key=lambda r: r["k"])
            econ = min(self.flight, key=lambda r: r["required"])
            text += (f" · Лучшее K при {best['speed']:.2f} м/с · минимум мощности при "
                     f"{econ['speed']:.2f} м/с. Оценка по точкам одной поляры, штиль, "
                     "постоянный КПД. Прочерк — мощности недостаточно для горизонтального полёта.")
            key = self.metric.currentData()
            ax = self.flight_chart.figure.subplots()
            x = "glide" if key == "sink" else "speed"
            ax.plot([r[x] for r in self.flight], [r[key] for r in self.flight], ".-")
            ax.set(xlabel=HEADERS[x], ylabel=HEADERS[key])
            ax.grid(alpha=.25)
        except ValueError as exc:
            text += " · " + str(exc)
            self.flight = []
        self.flight_text.setText(text)
        fill(self.flight_table, list(HEADERS.values()), [[r[k] for k in HEADERS] for r in self.flight])
        self.flight_chart.draw_idle()

    def gci(self):
        try:
            p, g = eng.gci(list(map(int, self.counts.text().split())),
                           list(map(float, self.values.text().replace(",", ".").split())))
            self.verdict.setText(f"Наблюдаемый порядок {p:.3f} · GCI точной сетки {g:.3g}%")
        except ValueError as exc:
            self.verdict.setText(str(exc))

    def figure(self):
        return {1: self.trend, 2: self.flight_chart}.get(self.tabs.currentIndex(), self.chart).figure

    def save(self, filters, fn):
        path, selected = QFileDialog.getSaveFileName(self, "Сохранить как", "AeroOpt", filters)
        if not path:
            return
        if not Path(path).suffix:
            path += selected.split("*")[1].rstrip(")")
            if Path(path).exists() and QMessageBox.question(
                    self, "Сохранить", f"Заменить {path}?", QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No) != QMessageBox.Yes:
                return
        try:
            if "*" + Path(path).suffix.lower() + ")" not in filters:
                raise ValueError("Неподдерживаемое расширение")
            fn(path)
        except ImportError:
            QMessageBox.warning(self, "Экспорт", "Для Word и Excel установите пакеты из requirements-office.txt.")
        except Exception as exc:
            QMessageBox.warning(self, "Экспорт", str(exc))

    def image(self):
        self.save("PNG (*.png);;SVG (*.svg)", lambda path: self.figure().savefig(path, dpi=180))

    def excel(self):
        self.save("Excel (*.xlsx)", lambda path: exports.workbook(
            path, self.parent().all_results, self.flight, HEADERS))

    def report(self):
        params = self.params
        rows = self.parent()._active_rows()
        r = rows[0]
        info = {"Проект": params["project_name"], "Режим": eng.label(eng.condition(r)),
                "Решатель": r.get("solver", "—"), "Узлов": r.get("nodes", "—"),
                "Площадь, м²": r.get("area", params["s_ref"]),
                "Плотность, кг/м³": r.get("rho", params["rho"])}
        sections = ["КОНТРОЛЬ · размах за последние 20 итераций"] + [
            f"α={row['aoa']:g}°  {eng.quality(row)}" for row in rows]
        sections += self.derivatives
        from physics import aeroelastic, structural, balance
        for key, module in (("_last_aeroelastic", aeroelastic), ("_last_structural", structural),
                            ("_last_balance", balance)):
            result = getattr(self.parent(), key, None)
            if result:
                sections.append(module.format_report(result))
        if self.include_flight.isChecked():
            sections += [self.flight_text.text()] + [
                f"{self.form.itemAtPosition(i//4, 2*(i%4)).widget().text()} = {w.value()}"
                for i, w in enumerate(self.inputs.values())]
            sections += [f"V={v['speed']:.2f} м/с   D={v['drag']:.2f} Н   P={v['required']:.1f} Вт"
                         for v in self.flight]
        text = make_report(self.rows, params["span"]**2/(r.get("area") or params["s_ref"]), "полный", info,
                           params["weight"]*9.80665, r.get("rho") or params["rho"],
                           r.get("area") or params["s_ref"], r.get("mach", params["mach"]),
                           sections=sections)
        self.save("PDF (*.pdf);;Word (*.docx)", lambda path: exports.document(
            path, text, self.figure() if self.include_flight.isChecked() else self.chart.figure))


def groups(rows):
    by_mode = {}
    for row in rows:
        by_mode.setdefault(eng.condition(row), []).append(row)
    return by_mode

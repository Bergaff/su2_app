"""Extended beam calculation. Inputs are saved separately from the legacy spar."""
import csv
from PyQt5.QtWidgets import (QDialog, QHBoxLayout, QVBoxLayout, QFormLayout, QLabel,
                             QPushButton, QComboBox, QDoubleSpinBox, QFileDialog,
                             QTextEdit, QCheckBox, QMessageBox, QTabWidget)
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from physics.wing_beam import MATERIALS, solve


class WingBeam(QDialog):
    def __init__(self, owner):
        super().__init__(owner)
        self.setProperty("manualTopic", "beam")
        self.setWindowTitle("AeroOpt   /   Лонжерон и распределённые нагрузки    ·    F1")
        self.resize(1110, 780)
        self.owner = owner
        self.result = None
        self.values = {}
        saved = owner.beam_settings
        layout = QHBoxLayout(self)
        left = QVBoxLayout()
        layout.addLayout(left)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        self.graph = FigureCanvasQTAgg(Figure(figsize=(6, 6), tight_layout=True))
        self.summary = QTextEdit()
        self.summary.setReadOnly(True)
        self.tabs.addTab(self.graph, "Эпюры  ·  правая консоль")
        self.tabs.addTab(self.summary, "Ведомость и диагностика")
        form = QFormLayout()
        left.addLayout(form)

        def choice(key, title, names, default):
            field = self.values[key] = QComboBox()
            field.addItems(names)
            field.setCurrentText(str(saved.get(key, default)))
            form.addRow(title, field)
            return field

        def number(key, title, default):
            field = self.values[key] = QDoubleSpinBox()
            field.setDecimals(3)
            field.setRange(.001, .999 if key == "position" else 1e6)
            field.setValue(float(saved.get(key, default)))
            form.addRow(title, field)

        material = choice("material", "Образец материала", list(MATERIALS), "Al 2024-T3")
        form.addRow(QLabel("Ориентировочные свойства · уточните по паспорту"))
        self.props = ("modulus", "density", "bending", "shear")
        for key, label, value in zip(self.props, ("E вдоль, ГПа", "Плотность, кг/м³",
                "Предел изгиба, МПа", "Предел сдвига, МПа"), MATERIALS[material.currentText()]):
            number(key, label, value)
        material.currentTextChanged.connect(self.preset)
        form.addRow(QLabel("Двутавр постоянного сечения"))
        for key, label, value in (("height", "Общая высота, мм", 80),
                ("width", "Ширина полки, мм", 50), ("cap", "Толщина полки, мм", 6),
                ("web", "Толщина стенки, мм", 3), ("position", "Положение x/c", .3)):
            number(key, label, value)
        self.mode = choice("mode", "Нагрузка", ["elliptic", "uniform", "triangular", "SU2"],
                           owner.st_w["dist"].currentText())
        choice("side", "Консоль SU2", ["Правая (+Y)", "Левая (−Y)"], "Правая (+Y)")
        choice("field", "Поле SU2", ["Cp", "Pressure"], "Cp")
        number("ambient", "p∞ для Pressure, Па", 101325)
        self.browse = QPushButton("Открыть поверхность крыла…")
        self.browse.clicked.connect(self.pick)
        form.addRow(self.browse)
        self.path = ""
        self.confirm = QCheckBox("Только крыло · метры · режим SU2 сверен")
        form.addRow(self.confirm)
        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.setMaximumWidth(375)
        left.addWidget(self.info)
        left.addStretch()
        run = QPushButton("Рассчитать и проверить")
        run.clicked.connect(self.calculate)
        left.addWidget(run)
        self.export = QPushButton("Сохранить эпюры CSV…")
        self.export.clicked.connect(self.save)
        left.addWidget(self.export)
        for field in self.values.values():
            signal = field.currentTextChanged if isinstance(field, QComboBox) else field.valueChanged
            signal.connect(self.changed)
        self.confirm.toggled.connect(self.invalidate)
        self.initial = self.settings()
        self.changed()
        if self.mode.currentText() != "SU2":
            self.calculate()

    def preset(self, name):
        for key, val in zip(self.props, MATERIALS[name]):
            self.values[key].setValue(val)

    def settings(self):
        return {key: f.currentText() if isinstance(f, QComboBox) else f.value()
                for key, f in self.values.items()}

    def changed(self):
        su = self.mode.currentText() == "SU2"
        for widget in (self.browse, self.confirm, self.values["field"], self.values["side"]):
            widget.setEnabled(su)
        self.values["ambient"].setEnabled(su and self.values["field"].currentText() == "Pressure")
        self.invalidate()

    def invalidate(self):
        self.result = None
        self.export.setEnabled(False)
        self.summary.clear()
        self.tabs.setTabText(1, "Ведомость и диагностика")
        self.graph.figure.clear()
        self.graph.draw_idle()
        self.info.setText("Выполните расчёт. Для SU2 укажите поверхность отдельного крыла.")

    def done(self, code):
        if self.initial != self.settings():
            self.owner.beam_settings = self.settings()
            self.owner.project_saved = False
        super().done(code)

    def pick(self):
        path, _ = QFileDialog.getOpenFileName(self, "Крыло SU2",
            getattr(self.owner, "latest_case_dir", "") or "", "Поверхность (*.vtu *.vtk *.vtp)")
        if path:
            self.path = path
            self.browse.setText(path.replace(chr(92), "/").split("/")[-1])
            self.browse.setToolTip(path)
            self.confirm.setChecked(False)
            self.invalidate()

    def calculate(self):
        self.invalidate()
        owner = self.owner
        st = owner.st_w
        params = self.settings()
        material = params.pop("material")
        try:
            mass, wing, source, incomplete = owner._analysis_masses()
            speed, vd, rho = owner._analysis_speeds()
            geo = owner._wing_geometry_ref() if st["fill_from_model"].isChecked() else None
            if st["fill_from_model"].isChecked():
                span = geo["span"] if geo else owner.w_span.value()
                chord = geo["chord_root"] if geo else owner.w_chord_root.value()
            else:
                span, chord = st["span"].value(), st["chord_root"].value()
            n, sf = st["n_limit"].value(), st["sf"].value()
            su = params["mode"] == "SU2"
            if su and not (self.path and self.confirm.isChecked()):
                raise ValueError("Выберите отдельное крыло и подтвердите единицы и режим.")
            side = -1 if su and params["side"].startswith("Левая") else 1
            params["side"] = side
            self.tabs.setTabText(0, "Эпюры  ·  " + ("правая" if side > 0 else "левая") + " консоль")
            r = solve(span, chord, mass, wing, n, sf, speed=speed, rho=rho, path=self.path, **params)
        except Exception as exc:
            self.info.setText("Проверьте данные. " + str(exc))
            self.summary.setPlainText(self.info.text())
            return
        notes = r["warnings"]
        if incomplete:
            notes.append("Неполная ведомость масс. Проверьте массу крыла и ЛА.")
        if vd < speed:
            notes.append("Vd меньше Vc.")
        if geo and params["width"]/2000 > min(params["position"], 1-params["position"])*geo["chord_tip"]:
            notes.append("Ширина полки выходит за концевую хорду.")
        if params["height"]/1000 > st["t_ratio"].value()*(geo["chord_tip"] if geo else chord):
            notes.append("Высота больше оценочной толщины профиля. Проверьте установку.")
        cl = st["cl_max"].value()
        if cl and geo and .5*rho*speed**2*geo["s_ref"]*cl < mass*9.80665:
            notes.append("При заданном CLmax скорости недостаточно для 1 g.")
        values = tuple(params[k] for k in self.props)
        tag = " · изменён" if values != MATERIALS[material] else ""
        summary = (f"Q₀ = {r['Q'][0]:,.1f} Н    M₀ = {r['M'][0]:,.1f} Н·м\n"
                   f"σ max = {r['sigma']:.2f} МПа    τ max = {r['tau']:.2f} МПа\n"
                   f"Прогиб конца {r['w'][-1]*1000:.2f} мм    Два лонжерона {r['spar']:.2f} кг")
        self.info.setText(summary + f"\nЗамечаний в ведомости: {len(notes)}")
        self.tabs.setTabText(1, f"Ведомость и диагностика ({len(notes)})")
        diag = r["diag"]
        compare = (f"Обе консоли {diag['total']:.1f} Н   ·   противоположная {diag['opposite']:.1f} Н"
                   f"   ·   M без разгрузки {diag['opposite_m']:.1f} Н·м" if diag else "")
        self.summary.setPlainText("\n".join([
            "ИСХОДНЫЕ ДАННЫЕ   /   СИММЕТРИЧНЫЙ РЕЖИМ", source,
            f"ЛА {mass:g} кг   ·   крыло {wing:g} кг   ·   n = {n:g}   ·   коэффициент {sf:g}",
            f"Размах {span:.4g} м   ·   хорда корня {chord:g} м   ·   x/c = {params['position']:g}",
            f"Vc {speed:g} м/с   ·   Vd {vd:g} м/с   ·   ρ {rho:.5g} кг/м³",
            f"Источник {params['mode']}   ·   равномерная инерционная разгрузка",
            f"{self.path}   ·   {params['field']}   ·   p∞ {params['ambient']:g} Па" if su else "",
            f"Fz ({'+Y' if side > 0 else '−Y'}) {r['Fz'][0]:.1f} Н   ·   2Fz/(mg) = {r['actual']:.3f}", compare,
            "", material + tag,
            f"E {values[0]:g} ГПа   ·   ρ {values[1]:g} кг/м³   ·   пределы σ / τ {values[2]:g} / {values[3]:g} МПа",
            f"H × B × t × d, мм    {params['height']} × {params['width']} × {params['cap']} × {params['web']}",
            f"I = {r['I']:.5g} м⁴   ·   EI = {r['EI']:.5g} Н·м²", "", summary, "",
            "ДИАГНОСТИКА", *["• "+note for note in notes],
            "Проверьте вписывание в профиль, устойчивость стенки и свойства материала.",
            "Только изгиб и сдвиг. Для слоистых материалов требуется расчёт пакета."]))
        for ax, key, label, color in zip(self.graph.figure.subplots(3, 1, sharex=True),
                ("Q", "M", "w"), ("Q, кН", "M, кН·м", "Прогиб, мм"), ("#146999", "#008476", "#aa5917")):
            z = r[key]*(1000 if key == "w" else .001)
            ax.fill_between(r["y"], z, color=color, alpha=.12)
            ax.plot(r["y"], z, color=color, lw=2)
            ax.set_ylabel(label)
            ax.grid(alpha=.22)
            ax.margins(x=0)
        ax.set_xlabel("От плоскости симметрии, м")
        self.graph.draw_idle()
        self.side = side
        self.result = r
        self.export.setEnabled(True)

    def save(self):
        name, _ = QFileDialog.getSaveFileName(self, "Эпюры", "wing.csv", "CSV (*.csv)")
        if name:
            try:
                with open(name, "w", newline="", encoding="utf-8-sig") as file:
                    writer = csv.writer(file)
                    writer.writerow(["y_m", "Fz_outboard_N", "Q_N", "M_Nm", "w_m"])
                    writer.writerows(zip(self.side*self.result["y"], *(self.result[k] for k in ("Fz", "Q", "M", "w"))))
            except OSError as exc:
                QMessageBox.warning(self, "Ошибка записи", str(exc))

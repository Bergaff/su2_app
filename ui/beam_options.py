"""Editable inputs shared by the spar dialog and project JSON."""
from pathlib import Path
import json
import numpy as np
from PyQt5.QtCore import QSignalBlocker
from PyQt5.QtWidgets import (QWidget, QFormLayout, QLineEdit, QCheckBox,
                             QGridLayout, QLabel, QVBoxLayout, QTextEdit, QPushButton,
                             QFileDialog, QDoubleSpinBox, QGroupBox, QMessageBox)
from ui.i18n import Combo as QComboBox
from physics.laminate import IM7
from physics.wing_beam import tip_test


class Options(QWidget):
    def __init__(self, beam, saved):
        super().__init__()
        self.beam = beam
        layout = QVBoxLayout(self)
        self.fields = {}
        taper = QGroupBox("Геометрия   /   линейное изменение от корня")
        layout.addWidget(taper)
        from ui.guide_buttons import dialog_help
        dialog_help(beam, group=taper, section='Переменное сечение и паспорт материала')
        grid = QGridLayout(taper)
        self.vary = QCheckBox("Задать размеры у законцовки, мм")
        self.fields["vary"] = self.vary
        grid.addWidget(self.vary, 0, 0, 1, 4)
        for i, (key, label) in enumerate(zip(("height", "width", "cap", "web"),
                                         ("H · высота", "B · полка", "t · полка", "d · стенка"))):
            value = self.fields[key] = QDoubleSpinBox()
            value.setDecimals(3)
            value.setRange(.001, 1e5)
            value.setValue(beam.values[key].value())
            grid.addWidget(QLabel(label), 1, i)
            grid.addWidget(value, 2, i)
        self.source = QLineEdit()
        self.source.setPlaceholderText("Паспорт материала, партия, условия, источник")
        self.fields["source"] = self.source
        grid.addWidget(self.source, 3, 0, 1, 2)
        for i, label in enumerate(("Загрузить паспорт", "Сохранить паспорт")):
            button = QPushButton(label)
            button.clicked.connect(lambda _, save=bool(i): self.passport(save))
            grid.addWidget(button, 3, i+2)

        box = QGroupBox("Композит   /   IM7-8552 по NASA CompDam или свои данные")
        layout.addWidget(box)
        dialog_help(beam, group=box, section='Как проверить пакет слоёв')
        grid = QGridLayout(box)
        self.clt = self.fields["clt"] = QCheckBox("Считать пакеты вместо материала слева")
        grid.addWidget(self.clt, 0, 0, 1, 5)
        for i, key in enumerate(IM7):
            label = {"density":"ρ, кг/м³", "nu12":"ν12"}.get(
                key, key + (", ГПа" if key in ("E1", "E2", "G12") else ", МПа"))
            value = self.fields[key] = QDoubleSpinBox()
            value.setDecimals(4)
            value.setRange(-1 if key == 'nu12' else .0001, 1 if key == 'nu12' else 1e6)
            value.setValue(IM7[key])
            grid.addWidget(QLabel(label), 1+2*(i//5), i%5)
            grid.addWidget(value, 2+2*(i//5), i%5)
        for i, (key, name, default) in enumerate((
                ('flange', 'Полки, °', '0 0 45 -45 90 90 -45 45 0 0'),
                ('wall', 'Стенка, °', '45 -45 0 90 90 0 -45 45'))):
            self.fields[key] = QLineEdit(default)
            grid.addWidget(QLabel(name), 5+i, 0)
            grid.addWidget(self.fields[key], 5+i, 1, 1, 4)
        grid.addWidget(QLabel("0° вдоль размаха. Толщина слоя = (t или d) / число слоёв. Углы через пробел."), 7, 0, 1, 5)
        box = QGroupBox("SU2   /   выделение крыла в файле самолёта")
        layout.addWidget(box)
        dialog_help(beam, group=box, section='Как перенести давление')
        form = QFormLayout(box)
        self.select = self.fields["select"] = QComboBox()
        self.select.addItems(["Отдельное крыло", "Связное тело по размаху",
                              "Метка ячеек", "Ближайшая поверхность модели"])
        form.addRow("Способ", self.select)
        self.fields["marker"] = QLineEdit("MarkerID=1")
        form.addRow("Поле и значение", self.fields["marker"])
        layout.addStretch()
        for key, f in self.fields.items():
            if isinstance(f, QLineEdit):
                setter, signal = f.setText, f.textChanged
            elif isinstance(f, QCheckBox):
                setter, signal = f.setChecked, f.toggled
            elif isinstance(f, QComboBox):
                setter, signal = f.setCurrentText, f.currentTextChanged
            else:
                setter, signal = f.setValue, f.valueChanged
            if key in saved:
                setter(saved[key])
            signal.connect(self.change)
        for k in (*IM7, *beam.props):
            (self.fields if k in IM7 else beam.values)[k].valueChanged.connect(self.source.clear)
        self.clt.toggled.connect(self.source.clear)
        for k in ("cap", "web"):
            beam.values[k].valueChanged.connect(self.toggle)
        self.toggle()

    def passport(self, save):
        picker = QFileDialog.getSaveFileName if save else QFileDialog.getOpenFileName
        path, _ = picker(self, "Паспорт материала", "", "AeroOpt (*.json)")
        if not path:
            return
        try:
            if save:
                if not self.source.text().strip():
                    raise ValueError("Укажите источник, партию и условия.")
                clt = self.clt.isChecked()
                fields = self.fields if clt else self.beam.values
                props = {k: fields[k].value() for k in (IM7 if clt else self.beam.props)}
                data = dict(format="AeroOpt-SI-GPa-MPa-1", source=self.source.text(),
                            kind="ply" if clt else "beam", properties=props)
                Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            else:
                data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
                if (not isinstance(data, dict) or data.get("format") != "AeroOpt-SI-GPa-MPa-1"
                        or data.get("kind") not in ("beam", "ply")
                        or not isinstance(data.get("source"), str) or not data["source"].strip()):
                    raise ValueError("Проверьте формат и источник паспорта.")
                clt = data["kind"] == "ply"
                fields = self.fields if clt else self.beam.values
                props = data["properties"]
                if not isinstance(props, dict) or set(props) != set(IM7 if clt else self.beam.props):
                    raise ValueError("Неполный набор параметров.")
                for k, v in props.items():
                    if type(v) not in (int, float) or not fields[k].minimum() <= v <= fields[k].maximum():
                        raise ValueError("Проверьте значение " + k)
                self.clt.setChecked(clt)
                for k, v in props.items():
                    fields[k].setValue(v)
                self.source.setText(data["source"])
        except (ValueError, KeyError, OSError, TypeError) as exc:
            QMessageBox.warning(self, "Паспорт материала", str(exc))

    def toggle(self):
        for key in ("height", "width", "cap", "web"):
            self.fields[key].setEnabled(self.vary.isChecked() and
                                        (key not in ("cap", "web") or not self.clt.isChecked()))
        for key in (*IM7, "flange", "wall"):
            self.fields[key].setEnabled(self.clt.isChecked())
        for key in (*self.beam.props, "material"):
            self.beam.values[key].setEnabled(not self.clt.isChecked())
        if self.clt.isChecked() and self.vary.isChecked():
            for k in ("cap", "web"):
                with QSignalBlocker(self.fields[k]):
                    self.fields[k].setValue(self.beam.values[k].value())
        self.fields["marker"].setEnabled(self.select.currentIndex() == 2)

    def change(self):
        self.toggle()
        self.beam.confirm.setChecked(False)
        self.beam.invalidate()

    def data(self):
        return {key: f.text() if isinstance(f, QLineEdit) else
                f.currentText() if isinstance(f, QComboBox) else
                f.isChecked() if isinstance(f, QCheckBox) else f.value()
                for key, f in self.fields.items()}

    def inputs(self, su):
        data = self.data()
        tip = None
        if data['vary']:
            tip = [data[k] for k in ("height", "width", "cap", "web")]
            if data['clt']:
                tip[2:] = [self.beam.values[k].value() for k in ("cap", "web")]
        composite = None
        if data['clt']:
            composite = dict(props={k: data[k] for k in IM7}, cap=data['flange'], web=data['wall'])
        selection = None
        if su:
            method = self.select.currentIndex()
            if method == 1:
                selection = 'span'
            elif method == 2:
                field, value = data["marker"].split('=')
                selection = dict(marker=(field.strip(), int(value)))
            elif method == 3:
                selection = dict(bodies=[(b.get("role") == "wing", b["mesh"])
                                         for b in self.beam.owner.bodies if b.get("mesh") is not None])
        return dict(tip=tip, composite=composite, selection=selection)


def layer_report(r):
    parts = []
    for key, label in (("cap", "ПОЛКИ"), ("web", "СТЕНКА")):
        rec = r["plies"][key]
        s = rec["stack"]
        t = r["sizes"][0, 2 if key == "cap" else 3]/len(s["angles"])
        parts += [f"{label}   ·   Ex {s['Ex']/1e9:.3f} ГПа   ·   Gxy {s['Gxy']/1e9:.3f} ГПа",
                  f"Толщина слоя {t:.4f} мм    Цай–Ву max {rec['peak']:.4f}    "
                  f"Слой {rec['layer']}    |y| {rec['station']:.4g} м",
                  "Слой     Угол, °     Цай–Ву max с коэффициентом запаса"]
        parts += [f"{i:4d}     {a:7g}     {f:10.4f}" for i, (a, f) in
                  enumerate(zip(s['angles'], rec['layers']), 1)]
        parts += ["ABD  ·  A [Н/м], B [Н], D [Н·м]",
                  np.array2string(s['ABD'], precision=3, max_line_width=100), ""]
    return '\n'.join(parts)


class Bench(QWidget):
    def __init__(self, beam):
        super().__init__()
        self.beam = beam
        layout = QVBoxLayout(self)
        label = QLabel("Статический изгиб. Приложите к модели сосредоточенную силу на конце "
                       "консоли. CSV со столбцами force_N,tip_mm должен содержать приращения "
                       "относительно нулевого опыта. Нагрузка и прогиб положительны в одном направлении. "
                       "Здесь используются только текущие EI и длина. Полётные нагрузки исключены.")
        label.setWordWrap(True)
        layout.addWidget(label)
        self.button = QPushButton("Сравнить с измерениями CSV…")
        self.button.clicked.connect(self.open)
        layout.addWidget(self.button)
        reference = QPushButton("Контрольный опыт Pazy · 15 нагрузок")
        reference.clicked.connect(lambda: self.text.setPlainText(reference_report()))
        layout.addWidget(reference)
        self.text = QTextEdit()
        self.text.setStyleSheet("font-family: monospace")
        self.text.setReadOnly(True)
        layout.addWidget(self.text)

    def open(self):
        path, _ = QFileDialog.getOpenFileName(self, "Испытания", "", "CSV (*.csv)")
        if path:
            try:
                self.text.setPlainText(compare(path, self.beam.result))
            except Exception as exc:
                self.text.setPlainText("Ошибка измерений. " + str(exc))


def compare(path, result):
    data = np.genfromtxt(path, names=True, delimiter=',', encoding='utf-8-sig', ndmin=1)
    if data.dtype.names != ('force_N', 'tip_mm') or not len(data):
        raise ValueError("Нужны столбцы force_N,tip_mm и хотя бы одно измерение.")
    force, measured = data['force_N'], data['tip_mm']
    if not np.isfinite(force+measured).all():
        raise ValueError("Проверьте значения сил и прогибов.")
    y = result['y']
    linear, nonlinear = tip_test(y, result['stiffness'], force)
    return report(force, measured, 1000*linear, 1000*nonlinear, "Н", "мм")


def report(load, measured, linear, nonlinear, units, value_units):
    lines = [f"Нагрузка, {units}   Опыт    Линейно   С поворотом   Δ лин.    Δ пов.",
             f"Прогиб в {value_units}. Разность = расчёт − опыт."]
    lines.extend(f"{p:10.3f} {a:9.3f} {b:9.3f} {c:11.3f} {b-a:+10.3f} {c-a:+9.3f}"
                 for p, a, b, c in zip(load, measured, linear, nonlinear))
    for label, pred in (("Линейно", linear), ("С поворотом", nonlinear)):
        lines.append(f"{label} · СКО {np.sqrt(np.mean((pred-measured)**2)):.3f} "
                     + ("п.п." if units == "кг" else "мм"))
    lines.append("Сравнение прогибов. Разрушающая нагрузка не определена.")
    return '\n'.join(lines)


def pazy():
    path = Path(__file__).resolve().parents[1]/"docs/reference/pazy_bending.csv"
    mass, observed, ends, ei = np.loadtxt(path, delimiter=",", skiprows=1).T
    length = .549843728
    y = np.linspace(0, length, 601)
    linear, nonlinear = tip_test(y, ei[np.searchsorted(ends[:-1], y/length)], -9.80665*mass)
    return mass, observed, 100*linear/length, 100*nonlinear/length


def reference_report():
    try:
        return ("PAZY   /   Полуразмах 549,844 мм · 15 участков EI\n"
                "Отдельный эталон. Параметры текущего самолёта не участвуют.\n\n"
                + report(*pazy(), "кг", "% полуразмаха"))
    except (OSError, ValueError) as exc:
        return str(exc)

"""Linked surface views, fixed scale, discrete angle sequence and MP4."""
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

import numpy as np
import pyvista as pv
from pyvistaqt import QtInteractor
from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
                             QCheckBox, QFileDialog, QSlider, QMessageBox)
from ui.i18n import Combo as QComboBox
from PyQt5.QtCore import Qt
from postprocessing.fields import flow_fields, point_scalar, delta_cp, result_note


def angle(path):
    cfg = path.parent / "config.cfg"
    text = cfg.read_text(errors="replace") if cfg.is_file() else ""
    match = re.search(r"^\s*AOA\s*=\s*([-+.\deE]+)", text, re.M)
    return float(match[1]) if match else None


class Compare(QDialog):
    def __init__(self, owner, files):
        super().__init__(owner)
        self.setProperty("manualTopic", "fields")
        self.setWindowTitle("AeroOpt   /   Поля на поверхности · общая шкала")
        self.resize(1120, 670)
        self.paths = [Path(p) for p in files]
        self.notes = [result_note(p) for p in self.paths]
        self.meshes = [pv.read(str(p)) for p in self.paths]
        common = set.intersection(*(set(flow_fields(m)) & set(m.point_data) for m in self.meshes))
        if not common or len(self.meshes) < 2:
            raise ValueError("Нужны две поверхности с общим узловым полем")
        layout = QVBoxLayout(self)
        controls = QHBoxLayout()
        layout.addLayout(controls)
        self.field = QComboBox()
        self.field.addItems(sorted(common))
        self.field.setCurrentText("Cp")
        self.delta = QCheckBox("ΔCp · B − A")
        self.delta.setEnabled("Cp" in common)
        self.play = QPushButton("Серия ▶")
        self.export = QPushButton("Экспорт MP4…")
        self.frame = QSlider(Qt.Horizontal)
        self.frame.setRange(0, len(files)-1)
        self.frame.setValue(1)
        for widget in (self.field, self.delta, self.frame, self.play, self.export):
            controls.addWidget(widget)
        self.caption = QLabel()
        from ui.guide_buttons import dialog_help
        dialog_help(self, layout=controls, section='Сравнение двух поверхностей и запись серии')
        self.caption.setWordWrap(True)
        layout.addWidget(self.caption)
        self.view = QtInteractor(self, shape=(1, 2))
        layout.addWidget(self.view.interactor, 1)
        self.timer = QTimer(self)
        self.timer.setInterval(850)
        self.timer.timeout.connect(self.advance)
        self.play.clicked.connect(self.toggle)
        self.export.clicked.connect(self.movie)
        self.field.currentTextChanged.connect(self.render)
        self.delta.toggled.connect(self.render)
        self.frame.valueChanged.connect(self.render)
        self.finished.connect(self.cleanup)
        self.camera_ready = False
        self.cached_field = None
        self.render()

    def cleanup(self):
        self.timer.stop()
        self.view.close()

    def advance(self):
        self.frame.setValue((self.frame.value()+1) % len(self.paths))

    def toggle(self):
        if self.timer.isActive():
            self.timer.stop()
        else:
            self.timer.start()
        self.play.setText("Пауза" if self.timer.isActive() else "Серия ▶")

    def render(self, *_):
        try:
            self.draw()
            return True
        except Exception as exc:
            self.timer.stop()
            self.play.setText("Серия ▶")
            self.view.clear()
            self.caption.setText(str(exc))
            return False

    def draw(self):
        i = self.frame.value()
        diff = self.delta.isChecked()
        self.field.setEnabled(not diff)
        name = "Cp" if diff else self.field.currentText()
        # Frames share an immutable set of surfaces. Recompute the range
        # and coordinate matching only when switching quantity or mode.
        if self.cached_field != (name, diff):
            values = [point_scalar(m, name) for m in self.meshes]
            lo, hi = min(a.min() for a in values), max(a.max() for a in values)
            if hi == lo:
                hi += 1e-10
            ranges = [(lo, hi)] * 2
            base = values[0]
            if diff:
                values = [delta_cp(self.meshes[0], m) for m in self.meshes]
                peak = max(1e-10, max(abs(d).max() for d in values))
                ranges[1] = (-peak, peak)
            self.base, self.values, self.ranges = base, values, ranges
            self.cached_field = (name, diff)
        arrays = (self.base, self.values[i])
        ranges = self.ranges
        self.view.clear()
        labels = []
        for j,k in enumerate((0,i)):
            mesh = self.meshes[k]
            self.view.subplot(0,j)
            self.view.set_background("white")
            title = "Delta Cp" if diff and j else name
            label = "AB"[j]
            aoa = angle(self.paths[k])
            text = f"{label}   {title}" + (f"   AoA {aoa:g} deg" if aoa is not None else "")
            self.view.add_text(text, font_size=11, color="black")
            if self.notes[k] != "По журналу достигнут критерий SU2":
                self.view.add_text("Check convergence", position="upper_right",
                                   font_size=9, color="darkred")
            self.view.add_mesh(mesh, scalars=arrays[j], clim=ranges[j],
                cmap="RdBu_r" if diff and j else "viridis", reset_camera=False,
                scalar_bar_args={"title": label+" / "+title, "color":"black", "fmt":"%.3g", "height":.12, "position_y":.025, "n_labels":4})
            labels.append(f"{label} · {self.paths[k].parent.name}/{self.paths[k].name} · {self.notes[k]}")
        self.caption.setText("      ".join(labels)+"      · Проверьте сходимость, единицы и опорные величины.")
        if not self.camera_ready:
            self.view.link_views()
            self.view.view_isometric()
            self.view.reset_camera()
            self.view.camera.zoom(.84)
            self.camera_ready = True
        self.view.render()

    def movie(self):
        if not shutil.which("ffmpeg"):
            QMessageBox.warning(self, "MP4", "Установите FFmpeg с libx264 и добавьте в PATH.")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Серия углов", "flow.mp4", "MP4 (*.mp4)")
        if not path:
            return
        if self.timer.isActive():
            self.toggle()
        try:
            self.write_movie(path)
            self.caption.setText("Сохранено · "+path)
        except Exception as exc:
            QMessageBox.warning(self, "MP4", str(exc))

    def write_movie(self, path):
        with tempfile.TemporaryDirectory(dir=Path(path).parent) as tmp:
            for i in range(len(self.meshes)):
                self.frame.blockSignals(True)
                self.frame.setValue(i)
                self.frame.blockSignals(False)
                if not self.render():
                    raise ValueError(self.caption.text())
                self.view.screenshot(str(Path(tmp)/f"{i:04d}.png"))
            out = Path(tmp)/"flow.mp4"
            subprocess.run(["ffmpeg","-v","error","-nostdin","-framerate","1","-i",
                            str(Path(tmp)/"%04d.png"),"-vf","pad=ceil(iw/2)*2:ceil(ih/2)*2",
                            "-c:v","libx264","-pix_fmt","yuv420p","-r","24",str(out)],
                           check=True, timeout=300)
            out.replace(path)

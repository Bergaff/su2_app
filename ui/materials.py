"""Assign a uniform solid material to the selected components."""
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout,
                             QLabel, QMessageBox, QTableWidgetItem)

from geometry.materials import DENSITIES, estimate, properties
from ui.i18n import Combo, tr


def refresh(w):
    masses = []
    for row, body in enumerate(w.bodies):
        mat = body.get('material') or {}
        if not isinstance(mat, dict):
            mat = {}
        mass, _, detail = estimate(body)
        text = '—'
        if mass is not None:
            masses.append(mass)
            text = f'{mass:.6g}'
        item = QTableWidgetItem(text)
        item.setFlags(item.flags() & ~Qt.ItemIsEditable)
        item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        tip = '\n'.join(filter(None, (mat.get('name'), mat.get('source'), detail)))
        item.setToolTip(tip)
        w.bodies_table.setItem(row, 2, item)
        w.bodies_table.item(row, 0).setToolTip(body['name']+'\n'+tip)
    w.mass_summary.setText(tr('Масса деталей') + f'  {sum(masses):.7g} ' + tr('кг')
                           + f'  ·  {len(masses)}/{len(w.bodies)}')
    w.mass_summary.setVisible(bool(w.bodies))


def edit(w):
    bodies = [w.bodies[i.row()] for i in w.bodies_table.selectionModel().selectedRows()]
    if not bodies:
        QMessageBox.information(w, tr('Материал'), tr('Выберите строки компонентов.'))
        return
    dialog = QDialog(w)
    dialog.setWindowTitle(tr('Материал и масса'))
    layout = QFormLayout(dialog)
    layout.addRow(tr('Деталей'), QLabel(str(len(bodies))))
    combo = Combo()
    combo.addItem(tr('Без материала'), None)
    for name, density in DENSITIES.items():
        combo.addItem(name, density)
    combo.addItem(tr('Своя плотность'), -1)
    current = bodies[0].get('material') or {}
    if not isinstance(current, dict) or not current.get('name'):
        current = {}
    if current:
        index = combo.findText(current["name"])
        if index < 0 or combo.itemData(index) != current.get("density"):
            combo.addItem(current["name"], current.get("density") or -1)
            index = combo.count()-1
        combo.setCurrentIndex(index)
    rho = QDoubleSpinBox()
    rho.setDecimals(6)
    rho.setRange(0, 1e7)
    layout.addRow(tr('Материал'), combo)
    layout.addRow(tr('Плотность, кг/м³'), rho)
    volumes, errors = [], []
    for body in bodies:
        try:
            volumes.append(properties(body)[0])
        except (TypeError, ValueError, RuntimeError) as exc:
            errors.append(body['name']+' — '+str(exc))
    preview = QLabel()
    layout.addRow(preview)
    note = QLabel(tr('Сплошное тело. Проверьте масштаб и плотность. Пересечения учитываются повторно.'))
    note.setWordWrap(True)
    layout.addRow(note)
    if errors:
        warning = QLabel('\n'.join(errors[:3]))
        warning.setTextFormat(Qt.PlainText)
        warning.setWordWrap(True)
        layout.addRow(warning)
    buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addRow(buttons)

    def update():
        buttons.button(QDialogButtonBox.Ok).setEnabled(not combo.currentIndex() or rho.value()>0)
        preview.setText(f'V = {sum(volumes):.7g} м³   ·   m = {sum(volumes)*rho.value():.7g} '
                        + tr('кг') + f'   ({len(volumes)}/{len(bodies)})'
                        if rho.value() and volumes else 'm = —')

    def choose():
        rho.setEnabled(bool(combo.currentIndex()))
        rho.setValue(max(0, combo.currentData() or 0))
        update()

    combo.currentIndexChanged.connect(choose)
    rho.valueChanged.connect(update)
    choose()
    if dialog.exec_() != QDialog.Accepted:
        return
    for body in bodies:
        if combo.currentIndex():
            body['material'] = dict(name=combo.currentText(), density=rho.value(),
                                    source=tr('Назначено вручную'))
        else:
            body.pop('material', None)
    refresh(w)
    w.project_saved = False
    w.log_text.append(w.mass_summary.text()+' · '+tr('Для обновления балансировки нажмите «Из модели».'))

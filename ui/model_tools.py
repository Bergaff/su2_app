"""Model manipulation, picking and far-field controls."""
import os
import numpy as np
from PyQt5.QtCore import QEvent, Qt, QTimer
from PyQt5.QtWidgets import (QCheckBox, QDoubleSpinBox, QFormLayout,
                             QGridLayout, QGroupBox, QLabel, QPushButton, QSpinBox)
from ui.i18n import Combo as QComboBox


class HintLabel(QLabel):
    """Qt form layouts can underestimate wrapped rows inside a scroll area."""
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_text()

    def setText(self, text):
        super().setText(text)
        self.fit_text()

    def fit_text(self):
        if self.width()>50:
            self.setMinimumHeight(max(0,self.heightForWidth(self.width())))


def hint(text):
    label = HintLabel(text)
    label.setWordWrap(True)
    return label


def number(value, suffix, minimum=0, maximum=1e6):
    field = QDoubleSpinBox()
    field.setDecimals(4)
    field.setRange(minimum, maximum)
    field.setValue(value)
    field.setSuffix(suffix)
    field.setKeyboardTracking(False)
    return field


def snapped(matrix, center, distance, degrees):
    """One drag moves or rotates about a single world axis."""
    from scipy.spatial.transform import Rotation
    rotation = Rotation.from_matrix(matrix[:3,:3]).as_rotvec(degrees=True)
    out = np.eye(4)
    if np.linalg.norm(rotation) > 1e-6:
        vector = np.round(rotation/degrees)*degrees
        out[:3,:3] = Rotation.from_rotvec(vector, degrees=True).as_matrix()
        out[:3,3] = center - out[:3,:3] @ center
    else:
        out[:3,3] = np.round(matrix[:3,3]/distance)*distance
    return out


class ModelTools:
    _gizmo = None
    _press_at = None

    def transform_controls(self, layout):
        group = QGroupBox('Перемещение и поворот')
        self.transform_group = group
        grid = QGridLayout(group)
        self.move_step = number(.01, ' м', .0001)
        self.angle_step = number(5, ' °', .0001, 180)
        for field in (self.move_step,self.angle_step):
            field.valueChanged.connect(lambda _: setattr(self,'project_saved',False))
        grid.addWidget(QLabel('Шаг сдвига'),0,0,1,2)
        grid.addWidget(self.move_step,0,2,1,3)
        grid.addWidget(QLabel('Шаг поворота'),1,0,1,2)
        grid.addWidget(self.angle_step,1,2,1,3)
        grid.addWidget(QLabel('Сдвиг'),2,1,1,2,Qt.AlignCenter)
        grid.addWidget(QLabel('Поворот'),2,3,1,2,Qt.AlignCenter)
        for i,axis in enumerate('XYZ'):
            grid.addWidget(QLabel(axis),i+3,0)
            for col, sign in enumerate((-1,1,-1,1),1):
                b = QPushButton(('−' if sign < 0 else '+') if col < 3 else ('↶' if sign < 0 else '↷'))
                b.setToolTip(('Сдвиг' if col < 3 else 'Поворот')+f' {axis} на {sign:+d} шаг')
                b.clicked.connect(lambda _, a=i, s=sign, r=col>2: self.nudge(a,s,r))
                grid.addWidget(b,i+3,col)
        grid.addWidget(hint('Выберите деталь. Тяните стрелку для сдвига, дугу для поворота. При отпускании движение округляется до шага.'),6,0,1,5)
        layout.addWidget(group)

    def mesh_controls(self, layout):
        group = QGroupBox('Внешняя граница области')
        form = QFormLayout(group)
        self.domain_shape = QComboBox()
        for title, key in [('Авто · короб','auto'),('Куб','cube'),('Сфера','sphere'),('Цилиндр вдоль X','cylinder')]:
            self.domain_shape.addItem(title,key)
        form.addRow('Форма', self.domain_shape)
        self.domain_length = number(0,' м')
        self.domain_radius = number(0,' м')
        for field in (self.domain_length,self.domain_radius):
            field.setSpecialValueText('Авто')
            field.valueChanged.connect(self.domain_changed)
        form.addRow('Сторона / длина X', self.domain_length)
        form.addRow('Радиус',self.domain_radius)
        form.addRow(hint('Центр задан по габаритам модели. Для ручных форм «Авто» задаёт длину в 8 габаритов и радиус в 4.'))
        self.repair = QCheckBox('Приближённое восстановление STL')
        form.addRow(self.repair)
        self.samples = QSpinBox()
        self.samples.setRange(64,320)
        self.samples.setValue(220)
        form.addRow('Ячеек вдоль модели',self.samples)
        self.repair_warning = hint('Для черновой проверки. Остаётся крупнейшая оболочка каждого файла. Могут исчезнуть тонкие детали и зазоры. Сверьте сетку с оригиналом.')
        form.addRow(self.repair_warning)
        layout.addWidget(group)
        self.domain_changed()
        self.domain_shape.currentIndexChanged.connect(self.domain_changed)
        self.repair.toggled.connect(self.domain_changed)
        self.samples.valueChanged.connect(self.domain_changed)

    def domain_changed(self,*args):
        mode = self.domain_shape.currentData()
        self.domain_length.setEnabled(mode in ('cube','cylinder'))
        self.domain_radius.setEnabled(mode in ('sphere','cylinder'))
        self.samples.setEnabled(self.repair.isChecked())
        self.repair_warning.setVisible(self.repair.isChecked())
        if args:
            self.project_saved = False
            if self._meshing or self.mesh_ready:
                self.invalidate_mesh('изменена расчётная область')

    def domain_options(self):
        return dict(shape=self.domain_shape.currentData(), length=self.domain_length.value(),
                    radius=self.domain_radius.value(), rebuild=self.samples.value() if self.repair.isChecked() else 0)

    def nudge(self,axis,sign,rotate):
        i = self.bodies_table.currentRow()
        if not 0 <= i < len(self.bodies):
            self.statusBar().showMessage('Выберите компонент в списке или на модели',4000)
            return
        from scipy.spatial.transform import Rotation
        mat = np.eye(4)
        vec = np.eye(3)[axis]*sign
        if rotate:
            mat[:3,:3] = Rotation.from_rotvec(vec*self.angle_step.value(),degrees=True).as_matrix()
        else:
            mat[:3,3] = vec*self.move_step.value()
        self.commit_pose(self.bodies[i],mat)

    def commit_pose(self, body, matrix):
        actor = body.get('actor')
        if actor is None or not any(b is body for b in self.bodies):
            return
        actor.user_matrix = np.eye(4)
        if self._meshing or self.unified_actor is not None:
            self.statusBar().showMessage('Редактирование доступно в раздельном виде до построения сетки',4000)
            return
        matrix = snapped(matrix,np.asarray(body['mesh'].center),self.move_step.value(),self.angle_step.value())
        if not np.allclose(matrix,np.eye(4)):
            mesh = body['mesh'].transform(matrix, inplace=False)
            actor.mapper.dataset = mesh
            body['mesh'] = mesh
            body['pose'] = (matrix @ np.asarray(body.get('pose',np.eye(4)))).tolist()
            self.project_saved = False
            self.invalidate_mesh('изменено положение компонента')
            self.update_flow_arrow()
            if self._symmetry_planes:
                self._update_symmetry_3d()
        self.show_gizmo(body)
        self.plotter.render()

    def hide_gizmo(self):
        if self._gizmo is not None:
            self._gizmo.remove()
            self._gizmo = None

    def show_gizmo(self, body):
        self.hide_gizmo()
        actor = body.get('actor')
        if (actor is None or not actor.GetVisibility() or self._meshing
                or self.probe.isChecked() or self.unified_actor is not None):
            return
        def released(mat):
            if not np.allclose(mat,np.eye(4)):
                QTimer.singleShot(0,lambda: self.commit_pose(body,mat.copy()))
        try:
            self._gizmo = self.plotter.add_affine_transform_widget(
                actor, origin=tuple(body['mesh'].center), scale=.26, release_callback=released)
        except Exception as exc:
            self.log_text.append(f'Манипулятор недоступен ({exc}). Используйте кнопки XYZ.')

    def eventFilter(self, obj, event):
        if obj is getattr(self,'_plot_interactor',None):
            if event.type() == QEvent.MouseButtonPress and event.button()==Qt.LeftButton:
                self._press_at = event.pos()
            elif event.type() == QEvent.MouseButtonRelease and event.button()==Qt.LeftButton:
                if self._press_at is not None and (event.pos()-self._press_at).manhattanLength()<4:
                    pos = event.pos()
                    QTimer.singleShot(0,lambda: self.pick_component(pos))
                self._press_at = None
        return super().eventFilter(obj,event)

    def pick_component(self, pos):
        from vtkmodules.vtkRenderingCore import vtkCellPicker
        if self._meshing:
            return
        picker = vtkCellPicker()
        widget = self._plot_interactor
        scale = self.plotter.window_size[0]/max(1,widget.width())
        if not picker.Pick(pos.x()*scale,(widget.height()-1-pos.y())*scale,0,self.plotter.renderer):
            self.hide_gizmo()
            return
        if self.probe.isChecked() and self.probe_mesh is not None:
            self.on_3d_pick(picker.GetPickPosition())
            return
        for i, body in enumerate(self.bodies):
            if body.get('actor') is not None and picker.GetActor() == body['actor']:
                if i < len(self.part_nodes):
                    self.item_components.setExpanded(True)
                    if self.tree.currentItem() is self.part_nodes[i]:
                        from ui.studio import select_part
                        select_part(self, i)
                    else:
                        self.tree.setCurrentItem(self.part_nodes[i])
                    self.tree.scrollToItem(self.part_nodes[i])
                else:
                    self.tree.setCurrentItem(self.item_components)
                    self.bodies_table.selectRow(i)
                    self.select_and_highlight_body(i)
                break

    def dropped_paths(self,event):
        from ui.main_window import CAD_EXTENSIONS
        return [p for u in event.mimeData().urls() if u.isLocalFile()
                for p in [u.toLocalFile()] if os.path.isfile(p) and
                (p.lower().endswith('.stl') or os.path.splitext(p)[1].lower() in CAD_EXTENSIONS)]

    def dragEnterEvent(self,event):
        if not self._meshing and self.dropped_paths(event):
            event.setDropAction(Qt.CopyAction)
            event.accept()

    def dropEvent(self,event):
        paths = self.dropped_paths(event)
        if self._meshing or not paths:
            return
        event.setDropAction(Qt.CopyAction)
        event.accept()
        before = len(self.bodies)
        for p in paths:
            self._add_body(p,'import')
        if len(self.bodies)>before:
            self.tree.setCurrentItem(self.item_components)
            self.bodies_table.selectRow(before)
            self.update_flow_arrow()
            self.plotter.reset_camera()
            self.select_and_highlight_body(before)

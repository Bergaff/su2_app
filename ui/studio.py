"""Desktop controls around the model viewport. Scene visibility is presentation only."""
import re

from PyQt5.QtCore import Qt, QEvent, QTimer, QSize, QSignalBlocker
from PyQt5.QtGui import QKeySequence, QColor, QIcon, QPixmap, QPainter
from PyQt5.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QFrame, QLineEdit, QListWidget, QTreeWidgetItem, QToolButton, QAbstractSpinBox,
    QSpinBox, QDoubleSpinBox, QAbstractScrollArea)

from ui.i18n import tr, english, NODES


def text(ru, en):
    return en if english() else ru


def inspector(w, show):
    w.settings_container.setVisible(show)
    if show:
        w.outer_splitter.setSizes(w.inspector_sizes)
    else:
        w.outer_splitter.setSizes([w.tree.width(), w.outer_splitter.width()-w.tree.width()])


def toggle_inspector(w):
    if not w.settings_container.isHidden():
        w.inspector_sizes = w.outer_splitter.sizes()
    inspector(w, w.settings_container.isHidden())


def offer(w):
    if w.navigation.settings.value('tourAnswered', False, type=bool):
        return
    if getattr(w, 'invitation', None) is not None:
        return
    bar = QFrame()
    bar.setObjectName('invitation')
    row = QHBoxLayout(bar)
    row.setContentsMargins(12, 6, 8, 6)
    row.addWidget(QLabel('Показать, как пройти от модели до расчёта за 5 шагов?'), 1)
    accept = QPushButton('Начать обзор')
    accept.setObjectName('primary')
    skip = QPushButton('Нет, спасибо')
    row.addWidget(skip)
    row.addWidget(accept)
    w.centralWidget().layout().insertWidget(1, bar)
    w.invitation = bar
    w.accept_tour = accept
    w.decline_tour = skip
    skip.clicked.connect(lambda: dismiss(w))
    from ui.workspace import start_tour
    accept.clicked.connect(lambda: start_tour(w))


def dismiss(w):
    if getattr(w, 'invitation', None) is not None:
        w.invitation.hide()
        w.navigation.settings.setValue('tourAnswered', True)


class Commands(QDialog):
    def __init__(self, w):
        super().__init__(w)
        from ui.workspace import navigate, start_tour, fit_model
        self.setWindowTitle(text('Поиск команд', 'Command search'))
        self.resize(450, 365)
        layout = QVBoxLayout(self)
        self.query = QLineEdit()
        self.query.setPlaceholderText(text('Найти раздел или действие…', 'Find a page or action…'))
        self.results = QListWidget()
        layout.addWidget(self.query)
        layout.addWidget(self.results)
        self.commands = []
        for key, names in NODES.items():
            node = getattr(w, 'item_'+key)
            self.commands.append((names, lambda n=node: navigate(w, n)))
        self.commands.extend([
            (('Открыть проект','Open project'), lambda: w.load_project()),
            (('Сохранить проект','Save project'), w.save_project),
            (('Сохранить как…','Save as…'), w.save_project_as),
            (('Вписать модель','Fit model'), lambda: fit_model(w)),
            (('Показать все детали','Show all parts'), lambda: show_all(w)),
            (('Изометрия','Isometric'), lambda: w.plotter.view_isometric()),
            (('Рёбра модели','Model edges'), w.scene_bar.edges.click),
            (('Импорт модели','Import model'), lambda: (navigate(w, w.item_components), w.load_stl_import())),
            (('Обзор интерфейса','Guided tour'), lambda: start_tour(w)),
            (('Тёмная тема','Dark theme'), w.theme_action.trigger),
            (('Панель настроек','Settings panel'), w.panel_button.click),
        ])
        self.query.textChanged.connect(self.filter)
        self.query.returnPressed.connect(self.choose)
        self.results.itemActivated.connect(self.choose)
        self.results.itemClicked.connect(self.choose)
        self.filter('')
        self.query.setFocus()

    def filter(self, query):
        self.results.clear()
        self.matches = []
        for names, callback in self.commands:
            if all(word in ' '.join(names).casefold() for word in query.casefold().split()):
                self.results.addItem(names[int(english())])
                self.matches.append(callback)
        self.results.setCurrentRow(0)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Down, Qt.Key_Up) and self.matches:
            direction = 1 if event.key() == Qt.Key_Down else -1
            self.results.setCurrentRow((self.results.currentRow()+direction) % len(self.matches))
        else:
            super().keyPressEvent(event)

    def choose(self):
        index = self.results.currentRow()
        if index >= 0 and self.isVisible():
            self.accept()
            self.matches[index]()


def parts(w):
    if 'part_nodes' not in vars(w):
        return
    w.update_mesh_buttons()
    blocker = QSignalBlocker(w.tree)
    parent = w.item_components
    expanded = parent.isExpanded()
    if w.tree.currentItem() in w.part_nodes:
        w.tree.setCurrentItem(parent)
        w.lbl_settings_header.setText(parent.text(0))
    parent.takeChildren()
    w.part_nodes = []
    for body in w.bodies:
        item = QTreeWidgetItem(parent, [body['name']])
        item.setCheckState(0, Qt.Unchecked if body.get('scene_hidden') else Qt.Checked)
        item.setToolTip(0, body['name']+'\n'+tr('Скрытие в сцене не меняет расчёт'))
        w.part_nodes.append(item)
        if body.get('scene_hidden') and body.get('actor') is not None:
            body['actor'].SetVisibility(False)
    parent.setExpanded(expanded)
    del blocker
    indicators(w)


def visibility(w, item):
    if item.parent() is not w.item_components:
        return
    i = w.item_components.indexOfChild(item)
    if not 0 <= i < len(w.bodies):
        return
    body = w.bodies[i]
    hidden = item.checkState(0) != Qt.Checked
    if hidden == body.get('scene_hidden', False):
        return
    body['scene_hidden'] = hidden
    if hidden and w.current_selected_body_index == i:
        w.hide_gizmo()
    if body.get('actor') is not None and w.unified_actor is None:
        body['actor'].SetVisibility(not hidden and body.get('visible', True))
        w.plotter.render()


def show_all(w):
    for item in w.part_nodes:
        item.setCheckState(0, Qt.Checked)


def select_part(w, index):
    if w.settings_container.isHidden():
        inspector(w, True)
    w.settings_stack.setCurrentWidget(w.page_components)
    w.lbl_settings_header.setText(w.bodies[index]['name'])
    w.lbl_settings_header.setToolTip(w.bodies[index]['name'])
    w.bodies_table.selectRow(index)
    w.select_and_highlight_body(index)
    w._settings_scroll.ensureWidgetVisible(w.transform_group)
    QTimer.singleShot(0, lambda: w._settings_scroll.ensureWidgetVisible(w.transform_group))


def dot(color):
    pix = QPixmap(24, 24)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    p.drawEllipse(4, 4, 16, 16)
    p.end()
    return QIcon(pix)


def compact_number(field):
    """Allow room for the sign, decimal places and suffix, independent of pane width."""
    field.setButtonSymbols(QAbstractSpinBox.NoButtons)
    if not hasattr(field, '_width_cap'):
        field._width_cap = field.maximumWidth()
    metrics = field.fontMetrics()
    strings = [field.specialValueText(), field.text()]
    for value in (field.minimum(), field.maximum()):
        number = (field.locale().toString(value, 'f', field.decimals())
                  if isinstance(field, QDoubleSpinBox) else str(value))
        strings.append(field.prefix() + number + field.suffix())
    width = max(metrics.horizontalAdvance(t) for t in strings) + 22
    field.setMaximumWidth(min(field._width_cap, max(metrics.horizontalAdvance('000000')+22, width)))


def stage_number(number, state, dark):
    # Draw at double resolution so the labels also stay sharp at 150% scaling.
    circle, ink = {
        'active': ('#ffffff', '#08675f'),
        'ready': ('#137b68', '#ffffff'),
        'waiting': ('#394b5e', '#c4d2df') if dark else ('#e1e8ee', '#51677b'),
    }[state]
    pix = QPixmap(48, 40)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(circle))
    painter.drawEllipse(0, 0, 40, 40)
    font = painter.font()
    font.setBold(True)
    font.setPixelSize(24)
    painter.setFont(font)
    painter.setPen(QColor(ink))
    painter.drawText(pix.rect().adjusted(0, 0, -8, 0), Qt.AlignCenter, str(number))
    painter.end()
    pix.setDevicePixelRatio(2)
    return QIcon(pix)


def update_steps(w):
    if not hasattr(w, 'theme_action'):
        return
    node = w.tree.currentItem()
    active = None
    while node is not None:
        if node is w.item_mesh:
            active = 2
        elif node is w.item_component:
            active = 0
        elif node is w.item_presets or node is w.item_study or node is w.item_results:
            active = 3
        elif node is w.item_global_defs:
            active = 1
        if active is not None:
            break
        node = node.parent()
    model = any(b.get('visible', True) for b in w.bodies)
    applied = not w.btn_apply_flight.isEnabled()
    ready = (model, model and applied, w.mesh_ready, w.btn_run.isEnabled())
    dark = w.theme_action.isChecked()
    paused = w.btn_resume.isEnabled()
    running = w.btn_cancel.isEnabled()
    key = (active, ready, dark, english(), applied, w._meshing, paused, running)
    if key == getattr(w, '_step_key', None):
        return
    w._step_key = key
    hints = [
        text('Модель загружена', 'Model loaded') if model else
        text('Импортируйте или создайте модель', 'Import or create a model'),
        text('Условия применены', 'Conditions applied') if applied else
        text('Примените изменения условий полёта', 'Apply the changed flight conditions'),
        text('Построение сетки', 'Building mesh') if w._meshing else
        text('Сетка готова', 'Mesh ready') if w.mesh_ready else
        text('Выберите качество и постройте сетку', 'Choose quality and build the mesh') if model else
        text('Для построения нужна модель', 'A model is required to build a mesh'),
        text('На паузе', 'Paused') if paused else text('Идёт расчёт', 'Running') if running else
        text('Запуск доступен', 'Run enabled') if w.btn_run.isEnabled() else
        text('Настройки решателя доступны. Для запуска нужна проверенная сетка.',
             'Solver settings are available. Running requires a validated mesh.')]
    for index, btn in enumerate(w.steps):
        completed = ready[index] and (active is None or index < active)
        state = 'active' if index == active else 'ready' if completed else 'waiting'
        btn.setToolTip(hints[index])
        btn.setAccessibleName(f'{index+1} {btn.text()}')
        btn.setAccessibleDescription(hints[index])
        btn.setProperty('stage', state)
        btn.setIcon(stage_number(index + 1, state, dark))
        btn.style().unpolish(btn)
        btn.style().polish(btn)
        btn.update()


def indicators(w):
    update_steps(w)
    n = len(w.bodies)
    running = w.btn_cancel.isEnabled()
    paused = w.btn_resume.isEnabled()
    key = (n, w._meshing, w.mesh_ready, running, paused, w.btn_run.isEnabled(), len(w.all_results), english())
    if key == getattr(w, '_indicator_key', None):
        return
    w._indicator_key = key
    states = [
        (w.item_component, int(bool(n)), text(f'Деталей: {n}', f'Parts: {n}')),
        (w.item_mesh, 2 if w._meshing else int(w.mesh_ready),
         text('Построение','Building') if w._meshing else
         text('Сетка готова','Mesh ready') if w.mesh_ready else text('Нужна сетка','Mesh required')),
        (w.item_solver, 2 if running or paused else int(w.btn_run.isEnabled()),
         text('Пауза','Paused') if paused else text('Идёт расчёт','Running') if running else
         text('Запуск доступен','Run enabled') if w.btn_run.isEnabled() else text('Ожидание','Idle')),
        (w.item_results, int(bool(w.all_results)), text('Точек','Points')+f': {len(w.all_results)}')]
    for node, state, hint in states:
        node.setIcon(0, w.state_icons[state])
        node.setToolTip(0, hint)


class SceneBar(QFrame):
    def __init__(self, w):
        super().__init__(w.plotter_widget)
        self.setObjectName('sceneBar')
        row = QHBoxLayout(self)
        row.setContentsMargins(4, 3, 4, 3)
        row.setSpacing(2)
        for label, tip, callback in [
            ('ISO','Изометрия',lambda: w.plotter.view_isometric()),
            ('XY','Сверху',lambda: w.plotter.view_xy()),
            ('XZ','Сбоку',lambda: w.plotter.view_xz()),
            ('YZ','Спереди (−X)',lambda: w.plotter.view_yz(negative=True)),
            ('F','Вписать модель',lambda: fit_model(w))]:
            btn = QToolButton()
            btn.setText(label)
            btn.setToolTip(tip)
            btn.clicked.connect(callback)
            row.addWidget(btn)
        self.edges = QToolButton()
        self.edges.setText('△')
        self.edges.setToolTip(tr('Рёбра модели'))
        self.edges.setCheckable(True)
        self.edges.setChecked(w.model_edges)
        self.edges.toggled.connect(lambda checked: set_edges(w, checked))
        row.addWidget(self.edges)
        self.adjustSize()
        w.plotter_widget.installEventFilter(self)
        self.raise_()

    def eventFilter(self, obj, e):
        if e.type() in (QEvent.Resize, QEvent.Show):
            self.adjustSize()
            self.move(max(4, obj.width()-self.width()-10), 34)
            self.setVisible(obj.height() > 155)
        return False


def set_edges(w, checked):
    w.model_edges = checked
    w.navigation.settings.setValue('modelEdges', checked)
    for body in w.bodies:
        if body.get('actor') is not None:
            body['actor'].GetProperty().SetEdgeVisibility(checked)
    w.plotter.render()


def theme_styles(dark):
    bg, card, edge, ink, soft, selected, accent = (
        ('#131d29','#1c2938','#384c61','#deebf3','#27384b','#244f57','#5ce1c3') if dark else
        ('#dbe4eb','#ffffff','#adbecb','#22394b','#e6edf2','#cfefea','#096c63'))
    scroll_css = f"""
        QScrollBar {{background:transparent; border:none; margin:0px}}
        QScrollBar:vertical {{width:12px}}
        QScrollBar:horizontal {{height:12px}}
        QScrollBar::handle {{background:{"#5b7287" if dark else "#a5b7c5"};border-radius:3px}}
        QScrollBar::handle:vertical {{margin:1px 3px;min-height:30px}}
        QScrollBar::handle:horizontal {{margin:3px 1px;min-width:30px}}
        QScrollBar::handle:hover {{background:{accent}}}
        QScrollBar::handle:pressed {{background:#129984}}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{height:0px;background:none;border:none}}
        QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{width:0px;background:none;border:none}}
        QScrollBar::up-arrow, QScrollBar::down-arrow, QScrollBar::left-arrow, QScrollBar::right-arrow {{
            width:0px;height:0px;image:none;background:none;border:none}}
        QScrollBar::add-page, QScrollBar::sub-page {{background:transparent;border:none}}
    """
    css = f"""
        QTreeWidget, QGroupBox, QLabel, QPushButton, QTableWidget, QHeaderView::section, QTabBar::tab {{
            font-family:"Segoe UI",sans-serif; font-size:11px}}
        QSplitter::handle {{background:{bg}}}
        QSplitter::handle:hover {{background:{accent}}}
        QStatusBar::item {{border:none}}
        QTableWidget {{gridline-color:{edge}}}
        QHeaderView::section {{padding:4px; font-weight:bold}}
        QTabBar::tab {{padding:6px 12px; margin-right:2px; border-top-left-radius:4px; border-top-right-radius:4px}}
        QMenuBar::item {{padding:6px 7px; background:transparent}}
        QMenuBar QToolButton {{padding:1px; border:none}}
        QGroupBox {{margin-top:20px; font-weight:bold}}
        QGroupBox::title {{subcontrol-origin:margin; subcontrol-position:top left; padding:2px 4px; color:{accent}}}
        QGroupBox[guideTitle="true"]::title {{padding-left:26px}}
        QPushButton {{padding:5px 10px}}
        QPushButton:disabled {{background:{soft};color:{"#afbfce" if dark else "#4a6073"};border:1px solid {edge}}}
        QPushButton:pressed {{background:{selected}}}
        QMainWindow, QDialog, QStatusBar, QSplitter, QScrollArea, QTabWidget::pane {{background:{bg}; color:{ink}}}
        QWidget {{color:{ink}; selection-background-color:#157b73; selection-color:white}}
        QFrame#commands, QFrame#sceneBar, QFrame#invitation, QMenuBar, QMenu, QTreeWidget,
        QTableWidget, QListWidget, QStackedWidget, QGroupBox, QAbstractItemView {{
            background:{card}; alternate-background-color:{soft}; color:{ink}; border:1px solid {edge}; border-radius:5px}}
        QMenuBar::item:selected, QMenu::item:selected, QTreeWidget::item:hover, QToolButton:hover, QToolButton:checked {{
            background:{selected}; color:{ink}}}
        QTreeWidget::item {{padding:4px 1px; border-radius:3px}}
        QTreeWidget::item:selected {{background:{selected};color:{accent}}}
        QLabel, QCheckBox, QRadioButton {{color:{ink}}}
        QHeaderView::section, QTabBar::tab, QWidget#inspectorTitle {{background:{soft};color:{ink};border:1px solid {edge}}}
        QTabBar::tab:selected {{color:{accent}; background:{card};border-top:2px solid {accent}}}
        QLineEdit, QAbstractSpinBox, QTextEdit, QPlainTextEdit {{
            color:{ink}; background:{card};border:1px solid {edge};border-radius:4px;padding:3px}}
        QComboBox {{color:{ink};background-color:{card};border:1px solid {edge};border-radius:4px;padding:3px}}
        QAbstractSpinBox:disabled {{background:{soft};color:#8190a0}}
        QAbstractSpinBox:hover {{border-color:{accent}}}
        QLineEdit:focus,QComboBox:focus,QAbstractSpinBox:focus {{border:1px solid {accent}}}
        QPushButton {{background:{soft}; color:{ink};border:1px solid {edge};border-radius:4px}}
        QPushButton:hover {{background:{selected};border-color:{accent}}}
        QToolButton {{padding:5px; border:0px; background:transparent; color:{ink}; border-radius:4px;font-size:12px}}
        QToolButton::menu-indicator {{width:0}}
        QToolButton[stage], QToolButton#buildMesh, QToolButton#run, QPushButton#buildMesh, QPushButton#run {{min-height:22px;border-radius:7px; padding:4px 5px; font-weight:600; border:1px solid transparent}}
        QToolButton[stage="waiting"], QToolButton#buildMesh:disabled, QToolButton#run:disabled, QPushButton#buildMesh:disabled, QPushButton#run:disabled {{background:{soft};color:{"#afbfce" if dark else "#4a6073"}}}
        QToolButton[stage="ready"] {{background:{selected};color:{accent}}}
        QToolButton[stage]:hover, QToolButton[stage]:focus {{border-color:{accent};color:{accent}}}
        QToolButton[stage="active"] {{background:#08776c;color:white}}
        QToolButton[stage="active"]:hover {{background:#09635a;color:white}}
        QToolButton[stage]:pressed {{background:#064f4a;color:white}}
        QToolButton#buildMesh:enabled, QPushButton#buildMesh:enabled {{background:{selected};color:{accent};
            border:1.8px solid {accent}; font-weight:800; padding:4px 12px; min-width:92px}}
        QToolButton#buildMesh:enabled:hover, QToolButton#buildMesh:enabled:focus, QPushButton#buildMesh:enabled:hover, QPushButton#buildMesh:enabled:focus {{background:{accent};color:white}}
        QToolButton#buildMesh:enabled:pressed, QPushButton#buildMesh:enabled:pressed {{background:#064f4a;color:white}}
        QPushButton#primary, QToolButton#run:enabled, QPushButton#run:enabled {{background:#08776c;color:white;
            border:1.8px solid #065f56; font-weight:800; padding:4px 12px; min-width:96px}}
        QToolButton#run:enabled:hover, QPushButton#run:enabled:hover, QPushButton#run:enabled:focus {{background:#0a8f81}}
        QToolButton:disabled {{color:#8393a2}}
        QFrame#invitation {{background:{selected}}}
        {scroll_css}
        QAbstractScrollArea::corner {{background:transparent}}
        QToolTip {{color:{ink};background:{card};border:1px solid {edge}}}
    """
    return css, scroll_css, ink, accent, soft


def theme(w, dark):
    w.navigation.settings.setValue('darkMode', dark)
    css, scroll_css, ink, accent, soft = theme_styles(dark)
    w.setStyleSheet(css)
    from PyQt5 import sip
    for label, style in w.label_styles:
        if sip.isdeleted(label):
            continue
        label.setStyleSheet(re.sub(r'(?<!-)color:\s*#[0-9a-fA-F]+', 'color:'+ink, style) if dark else style)
    w.orientation.setStyleSheet(f'color:{accent};background:{soft};padding:4px')
    for field in w.findChildren((QSpinBox, QDoubleSpinBox)):
        compact_number(field)
    for area in w.findChildren(QAbstractScrollArea):
        area.verticalScrollBar().setStyleSheet(scroll_css)
        area.horizontalScrollBar().setStyleSheet(scroll_css)
    w.w_naca.setMaximumWidth(w.w_span.maximumWidth())
    update_steps(w)
    w.plotter.set_background('#304258' if dark else '#f7fafc')
    w.plotter.render()


def install(w, view):
    w.inspector_sizes = [530, max(330,w.width()-530)]
    w.tree.itemSelectionChanged.connect(lambda: update_steps(w))
    w.tree.itemClicked.connect(lambda *_: inspector(w, True) if w.settings_container.isHidden() else None)
    w.part_nodes = []
    w.tree.itemChanged.connect(lambda item, _: visibility(w, item))
    w.tree.setIconSize(QSize(12,12))
    w.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    w.tree.header().setStretchLastSection(True)
    w.lbl_settings_header.setMinimumWidth(0)
    w.lbl_settings_header.setTextFormat(Qt.PlainText)
    w.state_icons = [dot(c) for c in ('#97a7b6','#15ac8a','#efa437')]
    for node in (w.item_global_defs, w.item_component, w.item_study, w.item_results):
        font = node.font(0)
        font.setBold(True)
        node.setFont(0, font)
    parts(w)
    w.state_timer = QTimer(w)
    w.state_timer.timeout.connect(lambda: indicators(w))
    w.state_timer.start(500)
    w.model_edges = w.navigation.settings.value('modelEdges',False,type=bool)
    w.scene_bar = SceneBar(w)
    view.addAction('Показать все детали', lambda: show_all(w))
    search = view.addAction('Поиск команд…', lambda: Commands(w).exec_())
    search.setShortcut(QKeySequence('Ctrl+K'))
    w.addAction(search)
    w.search_button.clicked.connect(search.trigger)
    w.theme_action = view.addAction('Тёмная тема')
    w.theme_action.setCheckable(True)
    w.theme_action.setChecked(w.navigation.settings.value('darkMode',False,type=bool))
    w.theme_action.toggled.connect(lambda dark: theme(w,dark))
    offer(w)
    w.label_styles = [(obj,obj.styleSheet()) for obj in w.findChildren(QLabel)
                      if obj.styleSheet() and 'background' not in obj.styleSheet()]
    theme(w,w.theme_action.isChecked())

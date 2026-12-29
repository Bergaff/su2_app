"""Small-screen workspace, touchpad navigation and guided first run."""
import math
from ui import studio
from PyQt5.QtCore import Qt, QEvent, QObject, QTimer, QRect, QPoint, QSettings, QSize
from PyQt5.QtGui import QPainter, QColor, QRegion, QKeySequence
from PyQt5.QtWidgets import (QApplication, QWidget, QLabel, QVBoxLayout, QHBoxLayout,
    QPushButton, QToolButton, QMenu, QStyle, QShortcut, QAbstractSpinBox, QComboBox,
    QSlider, QSpinBox, QDoubleSpinBox, QDialog, QFileDialog, QScrollArea, QPlainTextEdit, QMessageBox,
    QDialogButtonBox, QSizePolicy, QHeaderView, QFrame, QAbstractScrollArea)
from ui.i18n import tr, english, set_language, translate_window


def fit_dialog(dialog):
    if isinstance(dialog, (QFileDialog,QMessageBox)) or not dialog.isVisible():
        return
    screen = dialog.screen().availableGeometry().adjusted(12,34,-12,-12)
    if not getattr(dialog,'_bounded',False):
        dialog._bounded = True
        layout = dialog.layout()
        if layout and (dialog.minimumSizeHint().height()>screen.height() or
                       dialog.minimumSizeHint().width()>screen.width()):
            content = QWidget()
            content.setLayout(layout)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(content)
            scroll.setFrameShape(QFrame.NoFrame)
            dialog.setMinimumSize(0,0)
            QVBoxLayout(dialog).addWidget(scroll)
    dialog.resize(dialog.size().boundedTo(screen.size()))
    pos = dialog.pos()
    dialog.move(max(screen.x(),min(pos.x(),screen.right()-dialog.width())),
                max(screen.y(),min(pos.y(),screen.bottom()-dialog.height())))


def cfd_error(aoa,reason):
    raw=str(reason)
    msg=raw.lower()
    if any(key in msg for key in ('token','лиценз','license')):
        tip=('Проверьте статус лицензии и соединение с сервером перед повторным запуском.',
             'Check license status and connectivity to the license server before retrying.')
    elif 'невязка не улучшалась' in msg:
        tip=('Сравните динамику невязки, Cl и Cd на вкладке «Ход расчёта».',
             'Check the residual, Cl and Cd trends in Progress.')
    elif any(key in msg for key in ('nan','diverg','расход','расходим','floating point')):
        tip=('Проверьте качество ячеек и единицы модели. Повторите точку с меньшим CFL.',
             'Check cell quality and model units. Retry this point with a lower CFL.')
    elif any(key in msg for key in ('marker','маркер','mesh','сетк')):
        tip=('Проверьте сетку и совпадение имён границ с config.cfg.',
             'Check the mesh and compare boundary names with config.cfg.')
    else:
        tip=('Проверьте путь к SU2_CFD и последние строки su2_stdout.log в папке расчёта.',
             'Check the SU2_CFD path and the last lines of su2_stdout.log in the case folder.')
    return f"AoA = {aoa}°\n{tip[int(english())]}\n\n{raw}"


def report_error(owner,title,details):
    box = QDialog(owner)
    box.setWindowTitle(tr(title))
    layout = QVBoxLayout(box)
    heading = QLabel(tr(title))
    heading.setStyleSheet('font-size:15px; font-weight:bold; color:#983e2c')
    layout.addWidget(heading)
    text = QPlainTextEdit()
    text.setReadOnly(True)
    text.setPlainText(str(details))
    layout.addWidget(text)
    row = QDialogButtonBox(QDialogButtonBox.Close)
    row.rejected.connect(box.reject)
    row.addButton(tr('Копировать'), QDialogButtonBox.ActionRole).clicked.connect(
        lambda: QApplication.clipboard().setText(text.toPlainText()))
    import app_logging
    row.addButton(tr('Журналы'),QDialogButtonBox.ActionRole).clicked.connect(
        lambda: app_logging.open_log_folder())
    layout.addWidget(row)
    box.resize(680,420)
    box.exec_()


def touch_scroll(event):
    return (not event.pixelDelta().isNull() or event.phase()!=Qt.NoScrollPhase or
            event.source()!=Qt.MouseEventNotSynthesized or bool(event.angleDelta().y()%120))


class Navigation(QObject):
    def __init__(self,w):
        super().__init__(w)
        self.w = w
        self.settings = QSettings('AeroOpt','Interface')
        self.protect = self.settings.value('protectWheel', True, type=bool)

    def eventFilter(self,obj,e):
        kind = e.type()
        if kind in (QEvent.Show, QEvent.FontChange) and isinstance(obj, (QSpinBox, QDoubleSpinBox)):
            studio.compact_number(obj)
        if kind == QEvent.Wheel and isinstance(obj,(QAbstractSpinBox,QComboBox,QSlider)):
            if isinstance(obj,QComboBox) and obj.view().isVisible():
                return False
            if self.protect or touch_scroll(e):
                parent=obj.parentWidget()
                while parent and not isinstance(parent,QAbstractScrollArea):
                    parent=parent.parentWidget()
                if parent:
                    QApplication.sendEvent(parent.viewport(),e)
                    if e.isAccepted():
                        return True
                e.ignore()
                return True
        if obj is self.w._plot_interactor:
            if kind==QEvent.NativeGesture:
                if e.gestureType()==Qt.ZoomNativeGesture:
                    self.camera(1+e.value(),0)
                    return True
                if e.gestureType()==Qt.RotateNativeGesture:
                    self.camera(1,-e.value())
                    return True
            if kind==QEvent.Gesture:
                pinch=e.gesture(Qt.PinchGesture)
                if pinch:
                    self.camera(pinch.scaleFactor(),pinch.lastRotationAngle()-pinch.rotationAngle())
                    e.accept(pinch)
                    return True
            if kind==QEvent.Wheel and (touch_scroll(e) or e.modifiers() & (Qt.ControlModifier | Qt.ShiftModifier)):
                delta=e.pixelDelta() if not e.pixelDelta().isNull() else e.angleDelta()
                if e.modifiers() & Qt.ShiftModifier:
                    self.camera(1,delta.y()*.1)
                else:
                    self.camera(math.exp(max(-.5,min(.5,delta.y()*.002))),delta.x()*.08)
                return True
        if kind==QEvent.Show and isinstance(obj,QDialog):
            QTimer.singleShot(0,lambda: self.safe_fit(obj))
        return False

    def safe_fit(self,obj):
        from PyQt5 import sip
        if not sip.isdeleted(obj):
            fit_dialog(obj)

    def camera(self,zoom,roll):
        camera = self.w.plotter.camera
        camera.Zoom(max(.5,min(2,zoom)))
        camera.Roll(roll)
        self.w.plotter.reset_camera_clipping_range()
        self.w.plotter.render()


class Tour(QWidget):
    def __init__(self,w,route=0,step=0):
        super().__init__(w)
        self.w = w
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setFocusPolicy(Qt.StrongFocus)
        from ui.guides import catalog, CATEGORIES
        items = catalog(w)
        self.groups = [group for group, _, _ in items]
        self.routes = [(title, steps) for _, title, steps in items]
        self.steps = self.routes[route][1]
        self.panel_hidden = w.settings_container.isHidden()
        self.start_item = w.tree.currentItem() or w.item_rules
        self.start_scroll = w._settings_scroll.verticalScrollBar().value()
        self.card = QFrame(self)
        self.card.setObjectName('tour')
        self.card.setStyleSheet('#tour {background:white;border:1px solid #477995;border-radius:9px;} #tour QLabel {color:#193e51;}')
        layout=QVBoxLayout(self.card)
        self.category = QComboBox()
        self.category.addItem(studio.text('Все направления', 'All categories'), None)
        for key, names in CATEGORIES.items():
            self.category.addItem(studio.text(*names), key)
        self.category.setAccessibleName(self.category.currentText())
        layout.addWidget(self.category)
        self.route = QComboBox()
        for i, (title, _) in enumerate(self.routes):
            self.route.addItem(title, i)
        self.route.setAccessibleName(tr('Пошаговые инструкции'))
        self.route.setMaxVisibleItems(15)
        self.route.setCurrentIndex(route)
        self.route.currentIndexChanged.connect(self.choose)
        self.category.currentIndexChanged.connect(self.filter_routes)
        layout.addWidget(self.route)
        self.title=QLabel()
        self.title.setStyleSheet('font-weight:bold;font-size:14px;color:#0f5269')
        self.info=QLabel()
        self.info.setWordWrap(True)
        layout.addWidget(self.title)
        layout.addWidget(self.info)
        self.open_step = QPushButton(tr('Перейти к этому шагу'))
        self.open_step.clicked.connect(self.follow)
        layout.addWidget(self.open_step)
        row=QHBoxLayout()
        self.back=QPushButton(tr('Назад'))
        self.back.clicked.connect(lambda: self.step(self.index-1))
        self.next=QPushButton()
        self.next.clicked.connect(lambda: self.step(self.index+1))
        quit_button=QPushButton(tr('Закрыть'))
        quit_button.clicked.connect(self.close)
        for btn in (quit_button,self.back,self.next):
            row.addWidget(btn)
        layout.addLayout(row)
        self.setGeometry(w.rect())
        w.tour = self  # Suppress field loading during the first navigation, too.
        self.step(step)
        self.show()
        self.raise_()
        self.setFocus()

    def filter_routes(self):
        key = self.category.currentData()
        current = self.route.currentData()
        self.route.blockSignals(True)
        self.route.clear()
        for i, category in enumerate(self.groups):
            if not key or category == key:
                self.route.addItem(self.routes[i][0], i)
        self.route.setCurrentIndex(max(0, self.route.findData(current)))
        self.route.blockSignals(False)
        if self.route.currentData() != current:
            self.choose()

    def choose(self):
        self.steps = self.routes[self.route.currentData()][1]
        self.step(0)

    def step(self,i):
        if i>=len(self.steps):
            self.close()
            return
        self.index=i
        node,target,description=self.steps[i]
        navigate(self.w,node)
        self.target=target
        self.title.setText(f'{i+1} / {len(self.steps)}   {node.text(0)}')
        self.info.setText(tr(description))
        self.back.setEnabled(i>0)
        self.next.setText(tr('Далее' if i<len(self.steps)-1 else 'Готово'))
        self.position()
        QTimer.singleShot(0,self.position)

    def position(self):
        if self.w._settings_scroll.isAncestorOf(self.target):
            self.w._settings_scroll.ensureWidgetVisible(self.target, 4, 12)
        self.focus_rect=QRect(self.target.mapTo(self.w,QPoint()),self.target.size()).adjusted(-4,-4,4,4)
        if self.w._settings_scroll.isAncestorOf(self.target):
            viewport = self.w._settings_scroll.viewport()
            self.focus_rect = self.focus_rect.intersected(QRect(viewport.mapTo(self.w,QPoint()),viewport.size()))
        self.card.setFixedWidth(min(self.width()-24,355))
        self.card.adjustSize()
        y=self.focus_rect.bottom()+14
        if y+self.card.height()>self.height():
            y=self.focus_rect.top()-self.card.height()-14
        x = self.focus_rect.left()
        if y < 10 and self.focus_rect.right()+self.card.width()+24 < self.width():
            x = self.focus_rect.right()+12
            y = self.focus_rect.top()
        self.card.move(max(10,min(x,self.width()-self.card.width()-10)),max(10,min(y,self.height()-self.card.height()-10)))
        self.update()

    def paintEvent(self,e):
        p=QPainter(self)
        p.setClipRegion(QRegion(self.rect()).subtracted(QRegion(self.focus_rect)))
        p.fillRect(self.rect(),QColor(12,31,45,158))
        p.end()

    def keyPressEvent(self,e):
        if e.key()==Qt.Key_Escape:
            self.close()
        elif e.key() in (Qt.Key_Right,Qt.Key_Return):
            self.step(self.index+1)
        elif e.key()==Qt.Key_Left and self.index:
            self.step(self.index-1)

    def follow(self):
        node, target, _ = self.steps[self.index]
        self.start_item = node
        self.start_scroll = self.w._settings_scroll.verticalScrollBar().value()
        self.panel_hidden = False
        self.close()
        if node is self.w.item_flow_viz:
            self.w._refresh_flow_points()
        if target.isEnabled():
            target.setFocus(Qt.OtherFocusReason)

    def closeEvent(self,e):
        self.w.tree.setCurrentItem(self.start_item if self.start_item.treeWidget() else self.w.item_components)
        self.w._settings_scroll.verticalScrollBar().setValue(self.start_scroll)
        if self.panel_hidden:
            studio.inspector(self.w, False)
        self.w.tour=None
        super().closeEvent(e)


def fit_model(w):
    meshes=[b['mesh'].bounds for b in w.bodies if b.get('visible',True) and not b.get('scene_hidden')]
    if not meshes:
        w.plotter.reset_camera()
        return
    bounds=tuple((min if i%2==0 else max)(b[i] for b in meshes) for i in range(6))
    w.plotter.reset_camera(bounds=bounds)
    w.plotter.reset_camera_clipping_range()
    w.plotter.render()


def toolbar(w,layout):
    bar=QFrame()
    bar.setObjectName('commands')
    row=QHBoxLayout(bar)
    row.setContentsMargins(5,3,5,3)
    row.setSpacing(2)
    def button(text,slot=None,icon=None,tip=None):
        b=QToolButton()
        b.setText(text)
        if icon is not None:
            b.setIcon(w.style().standardIcon(icon))
        if slot:
            b.clicked.connect(slot)
        if tip:
            b.setToolTip(tip)
        row.addWidget(b)
        return b
    w.panel_button=button('☰',lambda:studio.toggle_inspector(w),tip='Показать или скрыть настройки')
    w.save_button = save = QToolButton(w.menuBar())
    save.setAutoRaise(True)
    save.setFixedSize(24,22)
    save.setIcon(w.style().standardIcon(QStyle.SP_DialogSaveButton))
    save.setToolTip('Сохранить · ПКМ — сохранить как…')
    save.setAccessibleName(tr('Сохранить проект'))
    save.clicked.connect(w.save_project)
    w.menuBar().setCornerWidget(save, Qt.TopLeftCorner)
    save.setContextMenuPolicy(Qt.CustomContextMenu)
    save.customContextMenuRequested.connect(lambda _:w.save_project_as())
    w.steps=[]
    def stage(title,slot=None):
        if w.steps:
            arrow=QLabel('›')
            arrow.setStyleSheet('font-size:17px;color:#8296a7')
            row.addWidget(arrow)
        btn=button(title,slot)
        btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        btn.setIconSize(QSize(24,20))
        w.steps.append(btn)
        return btn
    w.model_button=stage('Модель ▾')
    w.model_button.setPopupMode(QToolButton.InstantPopup)
    w.model_button.setMenu(QMenu(w.model_button))
    menu=w.model_button.menu()
    menu.aboutToShow.connect(lambda: navigate(w,w.item_components))
    menu.addAction('Импорт…',w.load_stl_import)
    menu.addAction('Полный самолёт',w.generate_full_aircraft)
    menu.addSeparator()
    for title,key in [('Фюзеляж','fuselage'),('Крыло','wing'),('Оперение','stabilizers'),('Компоненты','components')]:
        menu.addAction(title,lambda *a, k=key: navigate(w,getattr(w,'item_'+k)))
    stage('Полёт',lambda: navigate(w,w.item_rules))
    w.mesh_page_button=stage('Сетка',lambda: navigate(w,w.item_mesh))
    row.addSpacing(5)
    w.build_now=button('Построить',w.make_mesh_from_bodies)
    w.build_now.setObjectName("buildMesh")
    w.ribbon_btn_mesh=w.build_now
    stage('Решатель',lambda: navigate(w,w.item_solver))
    row.addSpacing(5)
    # Стандартная иконка пуска: глиф «▶» в тексте рендерился криво.
    w.ribbon_btn_run=button('Запуск',w.start_calculation,QStyle.SP_MediaPlay,'Запустить расчёт')
    w.ribbon_btn_run.setObjectName('run')
    w.ribbon_btn_pause=button('',w.pause_calculation,QStyle.SP_MediaPause,'Пауза')
    w.ribbon_btn_resume=button('',w.resume_calculation,QStyle.SP_MediaPlay,'Продолжить')
    w.ribbon_btn_cancel=button('',w.cancel_calculation,QStyle.SP_MediaStop,'Остановить расчёт')
    row.addStretch()
    w.search_button=button('Ctrl+K',tip='Поиск команд…')
    # «Вписать» убрано: остаётся клавиша F и пункт меню Вид → «Вписать модель».
    button('?',lambda: start_tour(w),tip='Пошаговые инструкции')
    layout.addWidget(bar)


def navigate(w,node):
    if w.settings_container.isHidden():
        studio.inspector(w, True)
    w.tree.setCurrentItem(node)
    w.tree.scrollToItem(node)
    w._settings_scroll.verticalScrollBar().setValue(0)


def start_tour(w, route=0, target=None, step=0):
    if target is not None:
        from ui.guides import catalog
        try:
            route = next(i for i, (_, _, steps) in enumerate(catalog(w))
                         if steps[0][1] is target)
        except StopIteration:
            route = 0
    try:
        if getattr(w, 'tour', None) is None:
            studio.dismiss(w)
            w.tour = Tour(w, route, step)
        else:
            w.tour.category.setCurrentIndex(0)
            w.tour.route.setCurrentIndex(route)
            w.tour.step(step)
    except Exception:
        # Кнопка «?» обязана что-то открыть всегда: если пошаговый тур
        # не собрался (например, узел дерева ушёл после смены страницы),
        # открываем обычную справку и пишем причину в журнал.
        w.tour = None
        try:
            from app_logging import get_logger
            get_logger().warning("Тур не открылся", exc_info=True)
        except Exception:
            pass
        from ui.context_help import Manual
        Manual(w, 'contents').show()


def install(w):
    from ui.i18n import DisplayLanguage
    w.display_language=DisplayLanguage(w)
    QApplication.instance().installEventFilter(w.display_language)
    w.navigation=Navigation(w)
    QApplication.instance().installEventFilter(w.navigation)
    w._plot_interactor.grabGesture(Qt.PinchGesture)
    w.ribbon_btn_run.setToolTip(tr('Для запуска сначала постройте и проверьте сетку.'))
    QShortcut(QKeySequence('F'),w,activated=lambda:fit_model(w))
    view=w.menuBar().addMenu('Вид')
    view.addAction('Вписать модель',lambda:fit_model(w))
    view.addAction('Изометрия',lambda:w.plotter.view_isometric())
    view.addAction('Спереди (−X)',lambda:w.plotter.view_yz(negative=True))
    view.addAction('Сверху',lambda:w.plotter.view_xy())
    view.addAction('Сбоку',lambda:w.plotter.view_xz())
    view.addAction('Вписать всю сцену',lambda:w.plotter.reset_camera())
    view.addAction('Показать или скрыть настройки',w.panel_button.click)
    wheel=view.addAction('Защитить поля от прокрутки')
    wheel.setCheckable(True)
    wheel.setChecked(w.navigation.protect)
    def change_wheel(value):
        w.navigation.protect=value
        w.navigation.settings.setValue('protectWheel',value)
    wheel.toggled.connect(change_wheel)
    view.addAction('Обзор интерфейса',lambda:start_tour(w))
    language=w.menuBar().addMenu('Язык')
    for title,code in [('Русский','ru'),('English','en')]:
        # addAction(text, callable) вызывает callable БЕЗ аргументов:
        # лямбда с обязательным '_' падала TypeError при смене языка.
        language.addAction(title,lambda *a, c=code:set_language(w,c))
    for splitter in (w.outer_splitter,w.left_panel_splitter,w.right_splitter):
        splitter.setChildrenCollapsible(False)
        splitter.setOpaqueResize(True)
        splitter.setHandleWidth(5)
    w.tree.setIndentation(10)
    w.tree.setRootIsDecorated(False)
    w.tree.setMinimumWidth(163)
    w.tree.setMaximumWidth(245)
    w.settings_container.setMinimumWidth(284)
    w.settings_container.setMaximumWidth(510)
    w.left_panel_splitter.setSizes([192,337])
    w.right_panel_container.setMinimumWidth(240)
    w.right_panel_container.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Expanding)
    w.bottom_tabs.setMinimumHeight(115)
    w.bottom_tabs.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Ignored)
    w._plot_interactor.setMinimumSize(100,100)
    # Give spare width to the scene. Dragging a handle still changes the
    # preferred width of the inspector or tree independently.
    for splitter in (w.outer_splitter, w.left_panel_splitter):
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
    w.outer_splitter.setSizes([530,max(330,w.width()-530)])
    w.right_splitter.setSizes([450,210])
    w.table.horizontalHeader().setMinimumSectionSize(32)
    w.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
    w.table.setWordWrap(False)
    def status_details(row, column):
        cell = w.table.item(row, column)
        if column == 5 and cell:
            report_error(w, 'Статус', cell.toolTip() or cell.text())
    w.table.cellDoubleClicked.connect(status_details)
    w.settings_stack.currentChanged.connect(lambda _:w._settings_scroll.verticalScrollBar().setValue(0))
    w.fuselage_fields=(w.f_length,w.f_diameter,w.f_nose_ratio,w.f_tail_ratio,w.f_pos_x,w.f_pos_y,w.f_pos_z)
    w.fuselage_signature=None
    for field in w.fuselage_fields:
        field.valueChanged.connect(lambda _:sync_fuselage(w))
    sync_fuselage(w)
    from ui import guide_buttons
    guide_buttons.install(w)
    studio.install(w,view)
    from ui.compact_forms import compact_forms
    compact_forms(w.settings_stack)
    translate_window(w)


def sync_fuselage(w):
    if not hasattr(w,'fuselage_fields'):
        return
    built=any(b.get('generated_fuselage') for b in w.bodies)
    w.btn_gen_fuselage.setEnabled(not built or w.fuselage_signature!=tuple(f.value() for f in w.fuselage_fields))
    available=w._get_fuselage_body() is not None
    w.btn_auto_wing.setEnabled(available)
    w.btn_export_fuselage.setEnabled(available)


from PyQt5.QtWidgets import QStackedWidget


class Pages(QStackedWidget):
    """Size the inspector for the current page only."""
    def sync(self,*_):
        page=self.currentWidget()
        if page:
            layout=page.layout()
            h=layout.totalHeightForWidth(self.width()) if layout and layout.hasHeightForWidth() else 0
            self.setMinimumHeight(max(h,page.minimumSizeHint().height())+24)
            self.updateGeometry()

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if event.oldSize().width()!=event.size().width():
            QTimer.singleShot(0,self.sync)

    def sizeHint(self):
        return self.currentWidget().sizeHint() if self.currentWidget() else super().sizeHint()

    def minimumSizeHint(self):
        return self.currentWidget().minimumSizeHint() if self.currentWidget() else super().minimumSizeHint()

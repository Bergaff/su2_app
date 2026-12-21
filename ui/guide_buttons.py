"""Context menus for the inspector and offline help inside modal tools."""
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QGroupBox, QToolButton, QMenu
from ui.guides import CATEGORIES, catalog
from ui.studio import text


def info_button(parent):
    # A plain i in a circle also works on systems without the U+24D8 glyph.
    if isinstance(parent, QGroupBox):
        parent.setProperty("guideTitle", True)
    button = QToolButton(parent)
    button.setObjectName('guideInfo')
    button.setText('i')
    button.setFixedSize(18, 18)
    button.setCursor(Qt.PointingHandCursor)
    button.setStyleSheet('''
        QToolButton#guideInfo { padding:0; color:white; background:#10736b;
            font:bold 13px Georgia; border:1px solid #63b8ad; border-radius:9px }
        QToolButton#guideInfo:hover, QToolButton#guideInfo:focus {background:#17538b}
    ''')
    button.setToolTip(text('Инструкции по разделу', 'Guides for this section'))
    button.setAccessibleName(button.toolTip())
    return button


def populate(menu, w, scope=None, extras=False):
    from ui.workspace import start_tour
    from ui.guides import extra_routes
    menu.clear()
    items = catalog(w)
    if extras:
        titles = {title for _, title, _ in extra_routes(w)}
    if scope in getattr(w, 'part_nodes', []):
        scope = w.item_components
    entries = []
    for index, (category, title, steps) in enumerate(items):
        if extras and title not in titles:
            continue
        step = 0
        if scope is not None:
            step = next((j for j, (node, target, _) in enumerate(steps)
                         if scope is node or scope is node.parent() or scope is target or
                         (isinstance(scope, QGroupBox) and scope.isAncestorOf(target))), None)
            if step is None:
                continue
        entries.append((category, title, index, step))
    # A final remeshing check belongs in its geometry guide, but should not
    # crowd out mesh topics when help is opened from the quality controls.
    if scope is not None:
        def is_wrap_up(entry):
            _, _, index, step = entry
            steps = items[index][2]
            return step == len(steps) - 1 and steps[0][0] is not steps[step][0]

        entries = [entry for entry in entries if not is_wrap_up(entry)] or entries
    grouped = not extras and scope is None
    for key, names in CATEGORIES.items():
        matches = [entry for entry in entries if entry[0] == key]
        if not matches:
            continue
        section = menu.addMenu(text(*names)) if grouped else menu
        for _, title, index, step in matches:
            action = section.addAction(title)
            action.triggered.connect(lambda _, i=index, j=step: start_tour(w, i, step=j))
    if menu.isEmpty() and scope is not None:
        populate(menu, w)


def attach(w, button, scope):
    menu = QMenu(button)
    button.setPopupMode(QToolButton.InstantPopup)
    button.setMenu(menu)
    menu.aboutToShow.connect(lambda: populate(menu, w, scope()))


def install(w):
    header = w.lbl_settings_header.parentWidget()
    w.section_help = info_button(header)
    header.layout().addWidget(w.section_help)
    attach(w, w.section_help, w.tree.currentItem)
    for group in w.settings_stack.findChildren(QGroupBox):
        button = info_button(group)
        button.move(2, 0)
        attach(w, button, lambda g=group: g)
    results = info_button(w.bottom_tabs)
    w.bottom_tabs.setCornerWidget(results)
    attach(w, results, lambda: w.item_results)


def dialog_help(dialog, layout=None, tabs=None, group=None, section=None):
    """Read the current chapter without dismissing a modal dialog or losing edits."""
    from ui.context_help import Manual
    button = info_button(group if group is not None else dialog)
    if group is not None:
        button.move(2, 0)
    elif tabs is not None:
        tabs.setCornerWidget(button)
    else:
        layout.addWidget(button)
    def show():
        topic = dialog.property('manualTopic')
        heading = section
        if topic == 'beam' and tabs is not None:
            heading = ('Чтение эпюр и проверочный пример', 'Подготовка и ведомость',
                       'Переменное сечение и паспорт материала', 'Как проверить пакет слоёв',
                       'Испытания и проверка модели прогиба', 'Как перенести давление',
                       'Нагрузка и изгиб')[tabs.currentIndex()]
        elif topic == 'reports' and tabs is not None:
            if tabs.currentIndex() < 2:
                topic = 'series'
            elif tabs.currentIndex() == 3:
                heading = 'Качество и устойчивость.'
        manual = Manual(dialog, topic)
        manual.show()
        if heading:
            manual.text.find(heading)
            manual.text.ensureCursorVisible()
    button.clicked.connect(show)

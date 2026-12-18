# -*- coding: utf-8 -*-
"""Правовая информация: условия использования и политика конфиденциальности.

Раздел добавлен в интерфейс по требованию «add TOS» / «add privacy policy».
Тексты являются ЗАГОТОВКОЙ: места, которые обязан заполнить владелец
продукта, помечены квадратными скобками вида [НАИМЕНОВАНИЕ ПРАВООБЛАДАТЕЛЯ].
До заполнения показывать раздел конечным пользователям как действующий
документ нельзя.

Оформление окон намеренно нейтральное: без пиктограмм, без скруглений,
без чисто белого фона, один приглушённый акцент.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Заготовки документов
# ---------------------------------------------------------------------------

_PLACEHOLDER_NOTE = (
    "Документ является заготовкой. Поля в квадратных скобках необходимо "
    "заполнить до публикации продукта. Юридическую силу текст приобретает "
    "после проверки юристом в юрисдикции правообладателя."
)

TERMS_OF_SERVICE = """\
УСЛОВИЯ ИСПОЛЬЗОВАНИЯ (TERMS OF SERVICE)

Редакция: [ДАТА]
Правообладатель: [НАИМЕНОВАНИЕ ПРАВООБЛАДАТЕЛЯ]
Юрисдикция: [СТРАНА, ГОРОД]
Контакт: [E-MAIL]

1. ПРЕДМЕТ
1.1. Настоящие условия регулируют использование программы AeroOpt
    (далее — «Программа»), предназначенной для аэродинамического расчёта
    и параметрической оптимизации.
1.2. Программа распространяется по лицензионному ключу. Порядок выдачи,
    активации и прекращения действия ключа определяется лицензионным
    договором.

2. ЛИЦЕНЗИЯ
2.1. Правообладатель предоставляет пользователю неисключительную,
    непередаваемую лицензию на использование Программы в пределах срока
    действия ключа.
2.2. Запрещаются декомпиляция, обратная разработка, снятие ограничений
    лицензии, передача ключа третьим лицам.
2.3. Привязка к оборудованию: [ЧИСЛО] машин на один ключ.

3. ОГРАНИЧЕНИЕ ОТВЕТСТВЕННОСТИ
3.1. Программа предоставляет инженерные оценки. Результаты расчёта не
    являются сертификатом пригодности и не заменяют аттестованный
    расчёт, эксперимент или экспертизу.
3.2. Аэроупругие и прочностные модели носят оценочный характер и
    применимы только на ранних стадиях проектирования.
3.3. Правообладатель не несёт ответственности за решения, принятые на
    основании результатов расчёта.

4. ИНТЕЛЛЕКТУАЛЬНАЯ СОБСТВЕННОСТЬ
4.1. Все права на Программу принадлежат [НАИМЕНОВАНИЕ ПРАВООБЛАДАТЕЛЯ].
4.2. Права на сторонние компоненты принадлежат их владельцам:
    SU2 (LGPL), gmsh (GPL), PyQt5, VTK, NumPy, SciPy, Matplotlib.

5. ПРЕКРАЩЕНИЕ ДЕЙСТВИЯ
5.1. Лицензия прекращается по истечении срока ключа либо при нарушении
    настоящих условий.

6. ИЗМЕНЕНИЕ УСЛОВИЙ
6.1. Правообладатель вправе изменять условия, публикуя новую редакцию.
    Продолжение использования означает согласие с новой редакцией.

7. ПРИМЕНИМОЕ ПРАВО
7.1. [ПРИМЕНИМОЕ ПРАВО И ПОРЯДОК РАЗРЕШЕНИЯ СПОРОВ].

---
""" + _PLACEHOLDER_NOTE

PRIVACY_POLICY = """\
ПОЛИТИКА КОНФИДЕНЦИАЛЬНОСТИ

Редакция: [ДАТА]
Оператор: [НАИМЕНОВАНИЕ ПРАВООБЛАДАТЕЛЯ]
Контакт: [E-MAIL]

1. КАКИЕ ДАННЫЕ ОБРАБАТЫВАЮТСЯ
1.1. Лицензионный ключ, введённый пользователем.
1.2. Идентификатор оборудования (HWID) — производный отпечаток
    конфигурации машины, не позволяющий прямо идентифицировать лицо.
1.3. Служебные данные запросов к серверу лицензий: адрес, время,
    код ответа.
1.4. Журнал работы Программы хранится локально на машине пользователя.

2. ЧТО НЕ СОБИРАЕТСЯ
2.1. Программа не передаёт расчётные модели, геометрию, сетки и
    результаты расчёта на внешние серверы.
2.2. Программа не собирает содержимое документов, контакты и файлы
    пользователя.

3. ЦЕЛИ ОБРАБОТКИ
3.1. Проверка действительности лицензии.
3.2. Ограничение числа активаций на один ключ.
3.3. Диагностика сбоев по обращению пользователя.

4. ПРАВОВЫЕ ОСНОВАНИЯ
4.1. [ПРАВОВОЕ ОСНОВАНИЕ: ДОГОВОР / СОГЛАСИЕ / ЗАКОННЫЙ ИНТЕРЕС].

5. СРОК ХРАНЕНИЯ
5.1. Данные лицензионного учёта хранятся [СРОК] либо до отзыва ключа.
5.2. Локальный журнал хранится на машине пользователя и удаляется им
    самостоятельно.

6. ПЕРЕДАЧА ТРЕТЬИМ ЛИЦАМ
6.1. Сервер лицензий размещён у [ПРОВАЙДЕР / ПЛОЩАДКА].
6.2. Иные передачи данных: [ПЕРЕЧЕНЬ ЛИБО «ОТСУТСТВУЮТ»].

7. ПРАВА СУБЪЕКТА ДАННЫХ
7.1. Доступ к своим данным, уточнение, удаление, отзыв согласия —
    по обращению на [E-MAIL].
7.2. Обжалование — в [НАДЗОРНЫЙ ОРГАН].

8. МЕРЫ ЗАЩИТЫ
8.1. Транспортное шифрование при обмене с сервером лицензий.
8.2. Локальное хранилище лицензии шифруется производным ключом.

9. ИЗМЕНЕНИЯ
9.1. Новая редакция публикуется в Программе и действует с даты,
    указанной в шапке документа.

---
""" + _PLACEHOLDER_NOTE

DOCUMENTS = {
    "tos": ("Условия использования", TERMS_OF_SERVICE),
    "privacy": ("Политика конфиденциальности", PRIVACY_POLICY),
}


# ---------------------------------------------------------------------------
# Окно просмотра
# ---------------------------------------------------------------------------

_DIALOG_STYLE = """
QDialog { background-color: #F2F3F5; }
QTextBrowser {
    background-color: #FBFBFC;
    border: 1px solid #C3CBD5;
    color: #2c4257;
    font-family: Segoe UI, sans-serif;
    font-size: 12px;
    padding: 10px;
}
QLabel { color: #2c4257; font-family: Segoe UI, sans-serif; font-size: 11px; }
QPushButton {
    background-color: #ECEEF1;
    border: 1px solid #B0B9C5;
    padding: 5px 14px;
    color: #1a2d37;
    font-family: Segoe UI, sans-serif;
    font-size: 11px;
}
QPushButton:hover { background-color: #E2E5E9; border-color: #2E5A78; }
"""


def show_legal_document(parent, kind="tos"):
    """Открывает окно с выбранным документом. Возвращает сам диалог."""
    if kind not in DOCUMENTS:
        raise ValueError(f"Неизвестный документ: {kind!r}. "
                         f"Доступны: {', '.join(DOCUMENTS)}")
    title, body = DOCUMENTS[kind]

    from PyQt5.QtWidgets import (QDialog, QHBoxLayout, QLabel, QPushButton,
                                 QTextBrowser, QVBoxLayout)

    dlg = QDialog(parent)
    dlg.setWindowTitle(title)
    dlg.resize(680, 620)
    dlg.setStyleSheet(_DIALOG_STYLE)

    lay = QVBoxLayout(dlg)
    lay.setContentsMargins(12, 12, 12, 12)
    lay.setSpacing(8)

    header = QLabel(title)
    header.setStyleSheet("font-size: 13px; font-weight: bold; color: #22384A;")
    lay.addWidget(header)

    viewer = QTextBrowser()
    viewer.setPlainText(body)
    viewer.setOpenExternalLinks(False)
    lay.addWidget(viewer, 1)

    buttons = QHBoxLayout()
    buttons.addStretch(1)
    btn_close = QPushButton("Закрыть")
    btn_close.clicked.connect(dlg.accept)
    buttons.addWidget(btn_close)
    lay.addLayout(buttons)

    dlg.exec_()
    return dlg


def install_menu(main_window):
    """Добавляет меню «Справка» с разделом правовой информации."""
    try:
        menu_bar = main_window.menuBar()
    except AttributeError:
        return None

    menu = menu_bar.addMenu("Справка")

    if "help_keys" in vars(main_window):
        from ui.workspace import start_tour
        from ui.context_help import Manual
        from ui.guides import basic_routes, extra_routes
        guides = menu.addMenu("Пошаговые инструкции")

        extras = menu.addMenu("Дополнительные функции")

        def populate():
            guides.clear()
            for index, (title, _) in enumerate(basic_routes(main_window)):
                guides.addAction(title, lambda checked=False, i=index: start_tour(main_window, i))

        def populate_extras():
            extras.clear()
            for title, steps in extra_routes(main_window):
                extras.addAction(title, lambda checked=False, target=steps[0][1]: start_tour(main_window, target=target))

        guides.aboutToShow.connect(populate)
        extras.aboutToShow.connect(populate_extras)
        menu.addAction("Руководство AeroOpt", lambda: Manual(main_window, "contents").show())
        menu.addSeparator()

    def _tos():
        show_legal_document(main_window, "tos")

    def _privacy():
        show_legal_document(main_window, "privacy")

    act_tos = menu.addAction("Условия использования")
    act_tos.triggered.connect(_tos)
    act_privacy = menu.addAction("Политика конфиденциальности")
    act_privacy.triggered.connect(_privacy)
    return menu

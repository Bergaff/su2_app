# -*- coding: utf-8 -*-
"""Правовая информация: условия использования и политика конфиденциальности.

Раздел добавлен в интерфейс по требованию «add TOS» / «add privacy policy».
Тексты заполнены нейтрально (юрисдикция — Республика Маврикий, по выбору
владельца продукта). Реквизиты меняются правкой строк ниже.

Оформление окон намеренно нейтральное: без пиктограмм, без скруглений,
без чисто белого фона, один приглушённый акцент.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Документы
# ---------------------------------------------------------------------------

_EDITION = "22 декабря 2026 г."
_OPERATOR = "AeroOpt (правообладатель и оператор программы)"
_CONTACT = ("канал поддержки, через который приобретён лицензионный ключ "
            "(запросы обрабатываются в порядке очереди)")


TERMS_OF_SERVICE = f"""\
УСЛОВИЯ ИСПОЛЬЗОВАНИЯ (TERMS OF SERVICE)

Редакция: {_EDITION}
Правообладатель: {_OPERATOR}
Юрисдикция: Республика Маврикий (нейтральная)
Контакт: {_CONTACT}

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
2.3. Привязка к оборудованию: одна машина на один ключ; перенос на новую
    машину выполняется через отвязку ключа средствами Программы.

3. ОГРАНИЧЕНИЕ ОТВЕТСТВЕННОСТИ
3.1. Программа предоставляет инженерные оценки. Результаты расчёта не
    являются сертификатом пригодности и не заменяют аттестованный
    расчёт, эксперимент или экспертизу.
3.2. Аэроупругие и прочностные модели носят оценочный характер и
    применимы только на ранних стадиях проектирования.
3.3. Программа предоставляется «как есть». Правообладатель не несёт
    ответственности за решения, принятые на основании результатов
    расчёта, и за косвенные убытки в пределах, допускаемых законом.

4. ИНТЕЛЛЕКТУАЛЬНАЯ СОБСТВЕННОСТЬ
4.1. Все права на Программу принадлежат правообладателю.
4.2. Права на сторонние компоненты принадлежат их владельцам:
    SU2 (LGPL), gmsh (GPL), PyQt5, VTK, NumPy, SciPy, Matplotlib.

5. ПРЕКРАЩЕНИЕ ДЕЙСТВИЯ
5.1. Лицензия прекращается по истечении срока ключа либо при нарушении
    настоящих условий.

6. ИЗМЕНЕНИЕ УСЛОВИЙ
6.1. Правообладатель вправе изменять условия, публикуя новую редакцию.
    Продолжение использования означает согласие с новой редакцией.

7. ПРИМЕНИМОЕ ПРАВО
7.1. К настоящим условиям применяется право Республики Маврикий.
7.2. Споры разрешаются путём переговоров, а при недостижении согласия —
    в арбитраже или суде по месту нахождения правообладателя на территории
    Республики Маврикий, без обращения к национальным регламентам третьих
    стран.
"""

PRIVACY_POLICY = f"""\
ПОЛИТИКА КОНФИДЕНЦИАЛЬНОСТИ

Редакция: {_EDITION}
Оператор: {_OPERATOR}
Контакт: {_CONTACT}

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
4.1. Исполнение лицензионного договора (обслуживание ключа и HWID).
4.2. Законный интерес оператора — защита от злоупотреблений лицензией.

5. СРОК ХРАНЕНИЯ
5.1. Данные лицензионного учёта хранятся в течение срока действия ключа
    и 12 месяцев после его окончания, затем удаляются.
5.2. Локальный журнал хранится на машине пользователя и удаляется им
    самостоятельно.

6. ПЕРЕДАЧА ТРЕТЬИМ ЛИЦАМ
6.1. Сервер лицензий размещён на платформе Cloudflare Workers
    (инфраструктура Cloudflare, Inc.).
6.2. Иные передачи данных третьим лицам отсутствуют.

7. ПРАВА СУБЪЕКТА ДАННЫХ
7.1. Доступ к своим данным, уточнение и удаление — по обращению через
    {_CONTACT.lower()}.
7.2. Обжалование обработки — в Комиссию по защите данных Республики
    Маврикий (Office of the Data Protection Commissioner) в соответствии
    с Data Protection Act 2017 Республики Маврикий.

8. МЕРЫ ЗАЩИТЫ
8.1. Транспортное шифрование при обмене с сервером лицензий.
8.2. Локальное хранилище лицензии шифруется производным ключом.

9. ИЗМЕНЕНИЯ
9.1. Новая редакция публикуется в Программе и действует с даты,
    указанной в шапке документа.
"""


# ---------------------------------------------------------------------------
# English editions (shown when the interface language is English)
# ---------------------------------------------------------------------------

TERMS_OF_SERVICE_EN = """\
TERMS OF USE

Edition: 22 December 2026
Owner: AeroOpt (owner and operator of the program)
Jurisdiction: Republic of Mauritius (neutral)
Contact: the support channel used to purchase the license key

1. SUBJECT
1.1. These terms govern the use of the AeroOpt program (the "Program")
    intended for aerodynamic computation and parametric optimisation.
1.2. The Program is distributed by license key. Issuing, activating and
    revoking keys is defined by the license agreement.

2. LICENSE
2.1. The owner grants the user a non-exclusive, non-transferable
    license to use the Program within the key validity period.
2.2. Decompilation, reverse engineering, circumvention of license
    restrictions and key sharing are prohibited.
2.3. Hardware binding: one machine per key; moving to a new machine is
    done through the key unbind procedure in the Program.

3. LIMITATION OF LIABILITY
3.1. The Program provides engineering estimates. Results are not a
    certificate of airworthiness and do not replace certified analysis,
    experiment or expert review.
3.2. Aeroelastic and strength models are screening tools for early
    design stages only.
3.3. The Program is provided "as is". The owner is not liable for
    decisions made on the basis of computed results.

4. INTELLECTUAL PROPERTY
4.1. All rights to the Program belong to the owner.
4.2. Third-party components remain the property of their owners:
    SU2 (LGPL), gmsh (GPL), PyQt5, VTK, NumPy, SciPy, Matplotlib.

5. TERMINATION
5.1. The license ends on key expiry or on breach of these terms.

6. CHANGES
6.1. The owner may amend these terms by publishing a new edition.
    Continued use means acceptance.

7. GOVERNING LAW
7.1. These terms are governed by the law of the Republic of Mauritius.
7.2. Disputes are settled by negotiation, or in arbitration or a court
    at the owner's seat within the Republic of Mauritius.
"""

PRIVACY_POLICY_EN = """\
PRIVACY POLICY

Edition: 22 December 2026
Operator: AeroOpt (owner and operator of the program)
Contact: the support channel used to purchase the license key

1. DATA PROCESSED
1.1. The license key entered by the user.
1.2. Hardware identifier (HWID) — a derived fingerprint of the machine
    configuration that does not directly identify a person.
1.3. Service data of license-server requests: address, time, response
    code.
1.4. The application log is stored locally on the user's machine.

2. WHAT IS NOT COLLECTED
2.1. The Program never sends computed models, geometry, meshes or
    results to external servers.
2.2. The Program does not read user documents, contacts or files.

3. PURPOSES
3.1. License validity checks.
3.2. Limiting activations per key.
3.3. Failure diagnostics on user request.

4. LEGAL BASIS
4.1. Performance of the license agreement (key and HWID servicing).
4.2. Legitimate interest of the operator in preventing license abuse.

5. RETENTION
5.1. License records are kept while the key is valid and for 12 months
    after expiry, then deleted.
5.2. The local log stays on the user's machine and is deleted by the
    user.

6. THIRD PARTIES
6.1. The license server runs on the Cloudflare Workers platform
    (Cloudflare, Inc. infrastructure).
6.2. No other transfers to third parties.

7. DATA SUBJECT RIGHTS
7.1. Access, correction and deletion — on request via the support
    channel.
7.2. Complaints — to the Mauritius Data Protection Commissioner under
    the Data Protection Act 2017.

8. SECURITY
8.1. Transport encryption for license-server traffic.
8.2. The local license store is encrypted with a derived key.

9. CHANGES
9.1. A new edition takes effect on the date in its header.
"""


DOCUMENTS = {
    "tos": ("Условия использования", TERMS_OF_SERVICE),
    "privacy": ("Политика конфиденциальности", PRIVACY_POLICY),
}

DOCUMENTS_EN = {
    "tos": ("Terms of Use", TERMS_OF_SERVICE_EN),
    "privacy": ("Privacy Policy", PRIVACY_POLICY_EN),
}


def _documents_for_language():
    """Тексты и заголовки на языке интерфейса (по ui.i18n.english())."""
    try:
        from ui.i18n import english
        if english():
            return DOCUMENTS_EN
    except Exception:
        pass
    return DOCUMENTS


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
    title, body = _documents_for_language()[kind]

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
        from ui.context_help import Manual
        from ui.guide_buttons import populate
        guides = menu.addMenu("Пошаговые инструкции")
        extras = menu.addMenu("Дополнительные функции")
        guides.aboutToShow.connect(lambda: populate(guides, main_window))
        extras.aboutToShow.connect(lambda: populate(extras, main_window, extras=True))
        menu.addAction("Руководство AeroOpt", lambda: Manual(main_window, "contents").show())
        menu.addSeparator()

    from ui.i18n import tr as _tr, english as _english
    _tos_title = "Terms of Use" if _english() else "Условия использования"
    _priv_title = ("Privacy Policy" if _english()
                   else "Политика конфиденциальности")

    def _tos():
        show_legal_document(main_window, "tos")

    def _privacy():
        show_legal_document(main_window, "privacy")

    act_tos = menu.addAction(_tr(_tos_title))
    act_tos.triggered.connect(_tos)
    act_privacy = menu.addAction(_tr(_priv_title))
    act_privacy.triggered.connect(_privacy)
    return menu

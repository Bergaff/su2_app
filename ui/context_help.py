"""Offline context help. Manual and images are bundled with the executable."""
import re
from pathlib import Path

from PyQt5.QtCore import QEvent, QObject, Qt, QUrl
from PyQt5.QtGui import QImage, QTextDocument
from PyQt5.QtWidgets import (QApplication, QDialog, QHBoxLayout, QListWidget,
                             QTextBrowser, QWidget)

ROOT = Path(__file__).resolve().parents[1]
TOPICS = dict(global_defs="rules", rules="rules", presets="rules", component="model",
              components="geometry", fuselage="model", wing="model", flaps_slats="geometry",
              stabilizers="model", mesh="mesh", study="solver", solver="solver", opt="opt",
              aeroelastic="elastic", structural="strength", balance="balance", results="reports",
              flow_viz="fields", history="opt", specials="reports")


class Manual(QDialog):
    def __init__(self, parent, topic):
        super().__init__(parent)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle("AeroOpt  ·  Справка")
        self.resize(1060, 740)
        layout = QHBoxLayout(self)
        self.index = QListWidget()
        self.index.setFixedWidth(310)
        self.index.setWordWrap(True)
        self.text = QTextBrowser()
        self.text.setOpenLinks(False)
        self.text.anchorClicked.connect(self.navigate)
        layout.addWidget(self.index)
        layout.addWidget(self.text)
        self.pages = []
        self.links = {}
        # Редакция справки по языку интерфейса: EN-мануал компактнее,
        # но закрывает те же темы (якоря совпадают с русской версией).
        from ui.i18n import english as _english
        _manual = "docs/manual_en.md" if _english() else "docs/manual.md"
        for file in (_manual, "README.md", "ENGINEERING.md"):
            path = ROOT / file
            if not path.exists():
                continue
            data = path.read_text(encoding="utf-8")
            parts = (re.split(r'(?=<a id="[^"]+"></a>\s*\n## )', data)[1:]
                     if file.startswith("docs/") else [data])
            for part in parts:
                title = re.search(r'^#+ (.+)', part, re.M)
                self.index.addItem(title.group(1) if title else file)
                for anchor in re.findall(r'<a id="([^"]+)"', part):
                    self.links[anchor] = len(self.pages)
                self.links.setdefault(path.name, len(self.pages))
                self.pages.append((path, part))
        self.index.currentRowChanged.connect(self.render)
        if self.pages:
            self.index.setCurrentRow(self.links.get(topic, 0))
        else:
            self.text.setText("Файлы руководства отсутствуют в сборке.")

    def render(self, row):
        path, part = self.pages[row]
        self.text.document().setBaseUrl(QUrl.fromLocalFile(str(path)))
        self.text.setMarkdown(part)
        doc = self.text.document()
        # Скриншоты пережимаются заранее со сглаживанием: установка
        # только ширины формата заставляла QTextDocument сжимать картинку
        # «быстрым» преобразованием — в справке выглядели мыльными
        # (замечание пользователя: «картинки размыты, плохо сжались»).
        cursor = doc.find("\ufffc")
        while not cursor.isNull():
            fmt = cursor.charFormat().toImageFormat()
            if fmt.isValid():
                # Картинка должна попадать в кэш документа под тем же
                # URL, под которым документ её ищет: и под сырым именем
                # из markdown, и под абсолютным file-URL (QTextDocument
                # резолвит относительные пути через baseUrl). Иначе
                # замена формата не работает и рисунок рисуется
                # «быстрым» преобразованием — выглядело размытым.
                _raw = fmt.name()
                _img_path = path.parent / _raw
                image = QImage(str(_img_path))
                if not image.isNull():
                    target = 700
                    if image.width() > target:
                        image = image.scaledToWidth(
                            target, Qt.SmoothTransformation)
                    doc.addResource(QTextDocument.ImageResource,
                                    QUrl(_raw), image)
                    doc.addResource(QTextDocument.ImageResource,
                                    QUrl.fromLocalFile(str(_img_path)),
                                    image)
                    fmt.setWidth(image.width())
                    fmt.setHeight(image.height())
                    cursor.setCharFormat(fmt)
            cursor = doc.find("\ufffc", cursor)
        self.text.verticalScrollBar().setValue(0)

    def navigate(self, url):
        if url.scheme() in ("http", "https"):
            from PyQt5.QtGui import QDesktopServices
            QDesktopServices.openUrl(url)
            return
        row = self.links.get(url.fragment(), self.links.get(url.fileName()))
        if row is not None:
            self.index.setCurrentRow(row)
            self.text.scrollToAnchor(url.fragment())


class HelpKeys(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        QApplication.instance().installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() != QEvent.KeyPress or event.key() != Qt.Key_F1:
            return False
        active = obj.window() if isinstance(obj, QWidget) else QApplication.activeWindow()
        if not active or isinstance(active, Manual):
            return False
        w = self.window
        if active is not w and not w.isAncestorOf(active) and active.parentWidget() is not w:
            return False
        topic = active.property("manualTopic")
        if not topic:
            topic = next((v for k, v in TOPICS.items()
                          if w.tree.currentItem() is getattr(w, "item_"+k, None)), "contents")
            if w.tree.currentItem() in getattr(w, "part_nodes", []):
                topic = "geometry"
            if w.st_w["btn_vn"].hasFocus():
                topic = "vn"
            elif w.input_speed.hasFocus() or w.input_alt.hasFocus() or w.input_aoa.hasFocus():
                topic = "flight"
        Manual(active, topic).show()
        return True

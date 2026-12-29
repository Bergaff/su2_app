"""Pack adjacent numeric settings without changing their order or signals."""
from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtWidgets import (QFormLayout, QGridLayout, QLabel, QSizePolicy,
                             QSpinBox, QDoubleSpinBox, QWidget)


class NumberRows(QWidget):
    def __init__(self, rows, pages):
        super().__init__()
        self.rows = rows
        self.pages = pages
        self.positions = None
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(8)
        self.grid.setVerticalSpacing(5)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Maximum)
        for label, field in rows:
            label.setWordWrap(True)
            label.setBuddy(field)
        self.arrange(0)

    def arrange(self, width):
        positions = []
        i = 0
        while i < len(self.rows):
            pair = self.rows[i:i+2]
            required = sum(label.fontMetrics().horizontalAdvance(label.text())
                           + min(field.maximumWidth(), field.sizeHint().width())
                           for label, field in pair)
            count = 2 if len(pair) == 2 and required + 36 <= width else 1
            positions.append(count)
            i += count
        if self.positions == positions:
            return
        self.positions = positions
        while self.grid.count():
            self.grid.takeAt(0)
        i = 0
        for row, count in enumerate(positions):
            for col in range(count):
                label, field = self.rows[i]
                # Align an odd last coordinate (e.g. Z) with the left pair.
                orphan = (count == 1 and row > 0 and positions[row-1] == 2
                          and row == len(positions)-1 and required + 12 <= width/2)
                wide = count == 1 and not orphan
                self.grid.addWidget(label, row, 2*col, 1, 3 if wide else 1)
                self.grid.addWidget(field, row, 3 if wide else 2*col+1,
                                    Qt.AlignRight)
                i += 1
        self.grid.setColumnStretch(0, 1)
        self.grid.setColumnStretch(2, 1)
        QTimer.singleShot(0, self.pages.sync)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.arrange(event.size().width())

    def showEvent(self, event):
        super().showEvent(event)
        self.arrange(self.width())


def compact_forms(pages):
    for form in pages.findChildren(QFormLayout):
        groups = []
        for i in range(form.rowCount()):
            label = form.itemAt(i, QFormLayout.LabelRole)
            field = form.itemAt(i, QFormLayout.FieldRole)
            if (label and isinstance(label.widget(), QLabel) and field
                    and isinstance(field.widget(), (QDoubleSpinBox, QSpinBox))):
                if not groups or groups[-1][-1] != i-1:
                    groups.append([])
                groups[-1].append(i)
        for group in reversed(groups):
            if len(group) < 2:
                continue
            rows = []
            for index in reversed(group):
                items = form.takeRow(index)
                rows.append((items.labelItem.widget(), items.fieldItem.widget()))
            form.insertRow(group[0], NumberRows(rows[::-1], pages))


def field_grid(columns, *entries):
    """Keep related fields in fixed columns, with room for translated captions."""
    grid = QGridLayout()
    grid.setHorizontalSpacing(8)
    grid.setVerticalSpacing(3)
    for i, (caption, field) in enumerate(entries):
        field.setProperty("gridField", True)
        field.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        row, col = divmod(i, columns)
        label = QLabel(caption)
        label.setWordWrap(True)
        label.setBuddy(field)
        label.setMinimumHeight(label.fontMetrics().height())
        label.setAlignment(Qt.AlignLeft | Qt.AlignBottom)
        label.setToolTip(field.toolTip())
        grid.setColumnStretch(col, 1)
        grid.addWidget(label, 2*row, col)
        grid.addWidget(field, 2*row+1, col)
    return grid


def xyz_row(x, y, z):
    grid = QGridLayout()
    grid.setHorizontalSpacing(4)
    for i, (axis, field) in enumerate(zip("XYZ", (x, y, z))):
        label = QLabel(axis + ":")
        label.setBuddy(field)
        grid.addWidget(label, 0, 2*i)
        grid.addWidget(field, 0, 2*i+1)
        grid.setColumnStretch(2*i+1, 1)
    return grid

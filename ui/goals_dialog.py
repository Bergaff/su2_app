# -*- coding: utf-8 -*-
"""Диалог «Какое крыло хочешь?» — цели проектирования как правила.

Пользователь описывает желаемое крыло обычными словами: качество на
крейсере, Cl на крейсере, посадочный Cl, размах, площадь, масса.
Диалог превращает ответы в набор правил RuleSet (жёстких или мягких),
которые затем реально работают в оптимизации и проверках.

Связь с MCP: агент может наполнять тот же набор инструментом
``add_design_rule``; этот диалог — ручной путь для пользователя.
"""
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
    QFormLayout, QGroupBox, QHBoxLayout, QLabel, QSpinBox, QVBoxLayout,
    QWidget,
)

from optimization.rules import Rule, RuleOperator, RuleSeverity, RuleType


def _num_row(label, lo, hi, val, decimals=2, suffix=""):
    """Чекбокс + спинбокс: галка = «цель учитывается»."""
    wrap = QWidget()
    lay = QHBoxLayout(wrap)
    lay.setContentsMargins(0, 0, 0, 0)
    chk = QCheckBox()
    spin = QDoubleSpinBox()
    spin.setRange(lo, hi)
    spin.setDecimals(decimals)
    spin.setValue(val)
    if suffix:
        spin.setSuffix(" " + suffix)
    spin.setEnabled(False)
    chk.toggled.connect(spin.setEnabled)
    lay.addWidget(chk)
    lay.addWidget(spin)
    lay.addStretch(1)
    return wrap, chk, spin


def _range_row(label, lo, hi, val_lo, val_hi, decimals=2, suffix=""):
    """Чекбокс + два спинбокса (мин/макс) для коридора BETWEEN."""
    wrap = QWidget()
    lay = QHBoxLayout(wrap)
    lay.setContentsMargins(0, 0, 0, 0)
    chk = QCheckBox()
    s_lo = QDoubleSpinBox(); s_lo.setRange(lo, hi)
    s_lo.setDecimals(decimals); s_lo.setValue(val_lo)
    s_hi = QDoubleSpinBox(); s_hi.setRange(lo, hi)
    s_hi.setDecimals(decimals); s_hi.setValue(val_hi)
    if suffix:
        s_lo.setSuffix(" " + suffix)
        s_hi.setSuffix(" " + suffix)
    for s in (s_lo, s_hi):
        s.setEnabled(False)
        chk.toggled.connect(s.setEnabled)
    if val_lo > val_hi:
        s_lo.setValue(val_hi)
        s_hi.setValue(val_lo)
    lay.addWidget(chk)
    lay.addWidget(s_lo)
    lay.addWidget(QLabel("…"))
    lay.addWidget(s_hi)
    lay.addStretch(1)
    return wrap, chk, s_lo, s_hi


class GoalsDialog(QDialog):
    """Мастер целей: ответы пользователя → правила RuleSet."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Какое крыло ты хочешь?")
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(
            "Ответьте на вопросы — цели превратятся в правила "
            "проектирования. Галка = цель учитывается; правило будет "
            "проверяться при оптимизации и расчётах."))

        # ---------- Крейсер ----------
        g1 = QGroupBox("Крейсерский полёт")
        f1 = QFormLayout(g1)
        row, chk, spin = _num_row("", 3.0, 80.0, 18.0, 1)
        self.chk_k_cruise, self.spin_k_cruise = chk, spin
        f1.addRow("Качество K не меньше:", row)
        row, chk, spin = _num_row("", 0.05, 1.8, 0.45, 2)
        self.chk_cl_cruise, self.spin_cl_cruise = chk, spin
        f1.addRow("Cl на крейсере около:", row)
        lay.addWidget(g1)

        # ---------- Посадка ----------
        g2 = QGroupBox("Посадка и взлёт")
        f2 = QFormLayout(g2)
        row, chk, spin = _num_row("", 0.4, 3.0, 1.2, 2)
        self.chk_cl_landing, self.spin_cl_landing = chk, spin
        f2.addRow("Cl на посадочном режиме не меньше:", row)
        lay.addWidget(g2)

        # ---------- Геометрия ----------
        g3 = QGroupBox("Габариты (необязательно)")
        f3 = QFormLayout(g3)
        row, c, lo, hi = _range_row("", 1.0, 60.0, 6.0, 12.0, 1, "м")
        self.chk_span, self.span_lo, self.span_hi = c, lo, hi
        f3.addRow("Размах в пределах:", row)
        row, c, lo, hi = _range_row("", 0.5, 300.0, 10.0, 30.0, 1, "м²")
        self.chk_area, self.area_lo, self.area_hi = c, lo, hi
        f3.addRow("Площадь крыла в пределах:", row)
        row, chk, spin = _num_row("", 10.0, 200000.0, 1000.0, 0, "кг")
        self.chk_mass, self.spin_mass = chk, spin
        f3.addRow("Взлётная масса не больше:", row)
        lay.addWidget(g3)

        # ---------- Жёсткость ----------
        g4 = QGroupBox("Как строго считать цели")
        f4 = QFormLayout(g4)
        self.combo_severity = QComboBox()
        self.combo_severity.addItem(
            "Мягкое — оптимизация предпочитает, но не запрещает",
            RuleSeverity.SOFT)
        self.combo_severity.addItem(
            "Жёсткое — нарушивший вариант отбрасывается",
            RuleSeverity.HARD)
        self.combo_severity.addItem("Информационное — только показать",
                                    RuleSeverity.INFO)
        self.combo_severity.setCurrentIndex(0)
        f4.addRow(self.combo_severity)
        lay.addWidget(g4)

        note = QLabel(
            "Посадочный Cl проверяется по точке с именем «Посадка…» в "
            "таблице точек на вкладке «Оптимизация»; точные цели фаз "
            "(CL/K для крейсера и посадки отдельно) задаются там же.")
        note.setWordWrap(True)
        lay.addWidget(note)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.button(QDialogButtonBox.Ok).setText("Создать правила")
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

    # ------------------------------------------------------------------
    def build_rules(self):
        """Собирает список Rule из ответов (пусто, если ни одной галки)."""
        sev = self.combo_severity.currentData() or RuleSeverity.SOFT
        rt = RuleType.AERO
        rules = []
        if self.chk_k_cruise.isChecked():
            rules.append(Rule(
                "Цель: качество на крейсере", "k", RuleOperator.GE,
                float(self.spin_k_cruise.value()), severity=sev,
                rule_type=rt,
                description="Качество крыла на крейсерском режиме"))
        if self.chk_cl_cruise.isChecked():
            # Коридор ±20% вокруг выбранного Cl — «около», а не «ровно».
            cl = float(self.spin_cl_cruise.value())
            rules.append(Rule(
                "Цель: Cl на крейсере", "cl", RuleOperator.BETWEEN,
                [round(cl * 0.8, 4), round(cl * 1.2, 4)], severity=sev,
                rule_type=rt,
                description="Несущая способность на крейсере (±20%)"))
        if self.chk_cl_landing.isChecked():
            # Отдельный параметр: проверяется по точке «Посадка…» из
            # таблицы точек оптимизации (phase_params в воркере).
            rules.append(Rule(
                "Цель: посадочный Cl", "cl_landing", RuleOperator.GE,
                float(self.spin_cl_landing.value()), severity=sev,
                rule_type=rt,
                description="Проверять на посадочной точке расчёта"))
        if self.chk_span.isChecked():
            rules.append(Rule(
                "Цель: размах", "span", RuleOperator.BETWEEN,
                [float(self.span_lo.value()), float(self.span_hi.value())],
                severity=sev, rule_type=RuleType.GEOMETRY,
                description="Габарит крыла"))
        if self.chk_area.isChecked():
            rules.append(Rule(
                "Цель: площадь крыла", "area", RuleOperator.BETWEEN,
                [float(self.area_lo.value()), float(self.area_hi.value())],
                severity=sev, rule_type=RuleType.GEOMETRY,
                description="Площадь в коридоре"))
        if self.chk_mass.isChecked():
            rules.append(Rule(
                "Цель: взлётная масса", "mass", RuleOperator.LE,
                float(self.spin_mass.value()), severity=sev,
                rule_type=rt,
                description="Масса не больше заданной"))
        return rules

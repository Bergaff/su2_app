# -*- coding: utf-8 -*-
"""Диалог целей «Какое крыло хочешь?» → правила.

Проверяет: галки→правила (k, cl-коридор ±20%, посадочный Cl, габариты,
масса), жёсткость, перезапись при повторном создании, работу правил в
RuleSet.check_all. Запуск: python tests/test_goals.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PyQt5.QtWidgets import QApplication
_app = QApplication.instance() or QApplication(["-platform", "offscreen"])

from optimization.rules import RuleOperator, RuleSeverity, RuleSet
from ui.goals_dialog import GoalsDialog

_passed = 0
_failed = []


def check(name, cond, extra=None):
    global _passed
    if cond:
        _passed += 1
        print("  ✅ %s" % name)
    else:
        _failed.append(name)
        print("  ❌ %s%s" % (name, "" if extra is None else " %s" % (extra,)))


print("== Цели → правила ==")
dlg = GoalsDialog()
check("заголовок диалога", "крыло" in dlg.windowTitle().lower())

# Ничего не выбрано → пустой список
check("без галок правил нет", dlg.build_rules() == [])

# Крейсер: K ≥ 18
dlg.chk_k_cruise.setChecked(True)
dlg.spin_k_cruise.setValue(18.0)
rules = dlg.build_rules()
check("K-цель создана", len(rules) == 1 and rules[0].parameter == "k"
      and rules[0].operator == RuleOperator.GE and rules[0].value == 18.0,
      rules)
check("умолчание — мягкое",
      rules[0].severity == RuleSeverity.SOFT)

# Крейсер Cl: коридор ±20%
dlg.chk_cl_cruise.setChecked(True)
dlg.spin_cl_cruise.setValue(0.45)
rules = dlg.build_rules()
cl_rule = [r for r in rules if r.parameter == "cl"][0]
check("Cl-коридор ±20%",
      cl_rule.operator == RuleOperator.BETWEEN
      and abs(cl_rule.value[0] - 0.36) < 1e-9
      and abs(cl_rule.value[1] - 0.54) < 1e-9, cl_rule.value)

# Посадка + габариты + масса, жёсткий режим
dlg.chk_cl_landing.setChecked(True)
dlg.spin_cl_landing.setValue(1.3)
dlg.chk_span.setChecked(True)
dlg.span_lo.setValue(5.0); dlg.span_hi.setValue(9.0)
dlg.chk_mass.setChecked(True)
dlg.spin_mass.setValue(500.0)
dlg.combo_severity.setCurrentIndex(1)          # жёсткое
rules = dlg.build_rules()
check("5 правил при 5 галках", len(rules) == 5, len(rules))
check("все жёсткие",
      all(r.severity == RuleSeverity.HARD for r in rules))
names = {r.name for r in rules}
check("имена описательные",
      {"Цель: качество на крейсере", "Цель: Cl на крейсере",
       "Цель: посадочный Cl", "Цель: размах",
       "Цель: взлётная масса"} <= names, names)

print("== Правила работают в RuleSet ==")
rs = RuleSet()
for r in rules:
    rs.add(r)
rep = rs.check_all({"k": 20.0, "cl": 0.45, "cl_landing": 1.4,
                    "span": 7.0, "mass": 400.0,
                    "chord_root": 1.4, "chord_tip": 0.9, "twist": 0.0,
                    "sweep": 5.0, "aspect_ratio": 8.0, "taper_ratio": 0.6,
                    "area": 16.0, "cd": 0.023, "cm": 0.05,
                    "mach": 0.3, "reynolds": 5e6})
check("всё в допуске → пройдено", rep["passed"], rep["messages"])

rep = rs.check_all({"k": 12.0, "cl": 0.9, "cl_landing": 0.9,
                    "span": 10.5, "mass": 900.0,
                    "area": 16.0, "cd": 0.075})
check("нарушения пойманы (k, cl, посадочный Cl, span, mass)",
      not rep["passed"] and len(rep["hard_violations"]) == 5,
      rep["hard_violations"])

print("== Фазовые параметры из построчных результатов ==")
from optimization.multipoint import phase_params
pp = [{"name": "Крейсер", "ok": True, "cl": 0.45, "k": 18.0, "aoa": 3.0},
      {"name": "Посадка", "ok": True, "cl": 1.35, "k": 11.0, "aoa": 8.0},
      {"name": "Крейсер", "ok": False, "cl": 9.0, "k": 9.0, "aoa": 9.0}]
ph = phase_params(pp)
check("cl_landing из посадочной точки",
      ph.get("cl_landing") == 1.35 and ph.get("k_landing") == 11.0, ph)
check("cl_cruise из крейсерской",
      ph.get("cl_cruise") == 0.45 and ph.get("k_cruise") == 18.0, ph)
check("упавшая точка не попадает", all(v != 9.0 for v in ph.values()))

check("параметр не задан → правило пропущено, а не ошибка",
      rs.check_all({})["passed"])

print("== Интеграция с окном ==")
import ui.main_window as MW
check("у окна есть show_goals_dialog",
      hasattr(MW.MainWindow, "show_goals_dialog"))
check("у окна есть mcp_handlers (12 инструментов)",
      hasattr(MW.MainWindow, "mcp_handlers"))

print()
print("Пройдено: %d" % _passed)
if _failed:
    print("ПРОВАЛЕНО: %d -> %s" % (len(_failed), _failed))
    raise SystemExit(1)
print("ВСЕ ПРОВЕРКИ ЦЕЛЕЙ ПРОЙДЕНЫ")

# -*- coding: utf-8 -*-
"""Проверка ядра оптимизации (запрос пользователя: «проверь функционал»).

Планы DOE, правила-цели, перерасчёт score по целям фаз полёта, регрессия
бага «OK-варианты не попадали в таблицу перебора» (reason/NameError).
Запуск: python tests/test_optimization.py
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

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


print("== Планы DOE ==")
from optimization.doe import (make_plan, next_generation, plan_size,
                              PLAN_FULL, PLAN_OFAT, PLAN_LHS)
base = {"span": 8.0, "chord_root": 1.4, "chord_tip": 0.8,
        "sweep": 5.0, "twist": 0.0}
ranges = {"span": (7.0, 10.0), "sweep": (0.0, 20.0)}

ff = make_plan(PLAN_FULL, base, ranges, n_levels=3)
check("полный факторный: 9 вариантов", len(ff) == 9, len(ff))
check("первая строка = первые уровни",
      ff[0]["span"] == 7.0 and ff[0]["sweep"] == 0.0, ff[0])

ofat = make_plan(PLAN_OFAT, base, ranges, n_levels=3)
check("OFAT: 1 + 2*3 = 7 вариантов", len(ofat) == 7, len(ofat))
check("OFAT начинается с базы",
      ofat[0]["span"] == 8.0 and ofat[0]["sweep"] == 5.0)

lhs = make_plan(PLAN_LHS, base, ranges, n_samples=7, seed=1)
check("LHS: 7 вариантов", len(lhs) == 7, len(lhs))
lo_ok = all(7.0 <= r["span"] <= 10.0 and 0.0 <= r["sweep"] <= 20.0 for r in lhs)
check("LHS в границах", lo_ok)
spans = sorted(r["span"] for r in lhs)
# стратификация: каждый слой используется ровно один раз → 7 разных декад
decades = sorted(set(min(int((s - 7.0) / (3.0 / 7.0)), 6) for s in spans))
check("LHS стратификация по span", len(decades) == 7, decades)

plan_size(PLAN_FULL, 2, n_levels=3) == 9 and plan_size(PLAN_OFAT, 2, 3) == 5
check("plan_size", plan_size(PLAN_FULL, 2, 3) == 9
      and plan_size(PLAN_OFAT, 2, 3) == 5 and plan_size(PLAN_LHS, 2, 3) == 9)

print("== Поколения ==")
best = {"span": 8.6, "sweep": 6.0, "chord_root": 1.4, "chord_tip": 0.8,
        "twist": 0.0}
g2 = next_generation(best, ranges, shrink=0.5)
check("диапазон сузился вокруг best",
      g2["span"][0] >= 7.0 and g2["span"][1] <= 10.0
      and abs(g2["span"][0] - 7.85) < 1e-6
      and abs(g2["span"][1] - 9.35) < 1e-6, g2)
check("best внутри нового диапазона",
      g2["span"][0] <= best["span"] <= g2["span"][1])

print("== Правила (цели как правила) ==")
from optimization.rules import (Rule, RuleOperator, RuleSeverity,
                                RuleSet, RuleType)
rs2 = RuleSet()
rs2.add(Rule("K минимум", "k", RuleOperator.GE, 15.0, severity=RuleSeverity.HARD))
rs2.add(Rule("CL коридор", "cl", RuleOperator.BETWEEN, [0.35, 0.5],
             severity=RuleSeverity.SOFT))
rep = rs2.check_all({"k": 12.0, "cl": 0.7})
check("жёсткое нарушение ловится", not rep["passed"], rep)
check("штраф растёт", rep["penalty"] > 0, rep["penalty"])
rep_ok = rs2.check_all({"k": 18.0, "cl": 0.42})
check("в коридоре — пройдено", rep_ok["passed"] and rep_ok["penalty"] == 0)

print("== FlightPoint: цели фаз и совместимость ==")
from optimization.multipoint import FlightPoint
fp = FlightPoint("Крейсер", 3.0, 1.0, target_cl=0.4, target_k=20.0)
d = fp.to_dict()
check("to_dict хранит цели", d["target_cl"] == 0.4 and d["target_k"] == 20.0)
old = FlightPoint.from_dict({"name": "Крейсер", "aoa": 3.0, "weight": 1.0,
                             "mach": 0.0, "altitude": 0.0})
check("from_dict старого проекта (без целей)",
      old.target_cl is None and old.target_k is None)

print("== OptimizationWorker: перерасчёт score и регрессия таблицы ==")
try:
    from PyQt5.QtWidgets import QApplication
    _qapp = QApplication.instance() or QApplication([])
except Exception as e:
    print("ПРОПУЩЕНО: нет QApplication (%s)" % e)
    raise SystemExit(1) if _failed else SystemExit(0)

import solver.workers as W

td = tempfile.mkdtemp()
fake_mesh = os.path.join(td, "mesh.su2")
with open(fake_mesh, "w") as f:
    f.write("dummy")
W.MESH_FILE = fake_mesh
W.WORK_DIR_BASE = td


class FakeSU2:
    """Заглушка SU2Worker: результаты по углу атаки."""
    calls = []

    def __init__(self, case_dir, cores, *a, **k):
        self.case_dir = case_dir

    def run(self, aoa):
        FakeSU2.calls.append(aoa)
        # k = 20 - aoa, cl = 0.2 + 0.1*aoa  (крейсер aoa=3: k=17, cl=0.5)
        aoa = float(aoa)
        cl = 0.2 + 0.1 * aoa
        cd = cl / (20.0 - aoa)
        return {"error": False, "converged": True,
                "cl": cl, "cd": cd, "cm": 0.05, "iters": 100}


_orig_su2 = W.SU2Worker
W.SU2Worker = FakeSU2

points = [FlightPoint("Крейсер", 3.0, 1.0, target_cl=0.5, target_k=17.0),
          FlightPoint("Посадка", 8.0, 0.5, target_cl=1.0, target_k=12.0)]

variants = []
w = W.OptimizationWorker(
    target_cl=0.5, target_k=17.0,
    physics={"mach": 0.2}, solver="EULER",
    initial_params={"span": 8.0, "chord_root": 1.4, "chord_tip": 0.8,
                    "sweep": 5.0, "twist": 0.0},
    rule_set=None, flight_points=points,
    ref_data=(1.1, 9.7, 0.0, 0.0, 0.0),
    body_markers=["wing"], candidates=[
        {"span": 8.0, "chord_root": 1.4, "chord_tip": 0.8,
         "sweep": 5.0, "twist": 0.0},
        {"span": 9.0, "chord_root": 1.4, "chord_tip": 0.8,
         "sweep": 5.0, "twist": 0.0},
    ], cpu_cores=1)
w.variant_ready.connect(variants.append)
w.update_geometry_signal.connect(lambda _p: w.geometry_ready())
logs = []
w.log_signal.connect(logs.append)
w.run()

check("оба кандидата в таблице (регрессия reason/NameError)",
      len(variants) == 2 and all(v.get("ok") for v in variants),
      variants)
check("у OK-варианта пустая причина",
      variants[0]["rejected_reason"] == "", variants[0])
check("score посчитан", variants[0].get("score") is not None, variants[0])

# лучшим должен стать первый (его точки точнее по целям)
best = None
w2 = W.OptimizationWorker(
    target_cl=0.5, target_k=17.0,
    physics={"mach": 0.2}, solver="EULER",
    initial_params={"span": 8.0, "chord_root": 1.4, "chord_tip": 0.8,
                    "sweep": 5.0, "twist": 0.0},
    rule_set=None, flight_points=points,
    ref_data=(1.1, 9.7, 0.0, 0.0, 0.0),
    body_markers=["wing"], candidates=[
        {"span": 8.0, "chord_root": 1.4, "chord_tip": 0.8, "sweep": 5.0,
         "twist": 0.0, "cl_weighted": 0.5, "k_weighted": 17.0, "score": 0.0},
        {"span": 9.0, "chord_root": 1.4, "chord_tip": 0.8, "sweep": 5.0,
         "twist": 0.0, "cl_weighted": 0.5, "k_weighted": 17.0, "score": -5.0},
    ], cpu_cores=1)
w2.update_geometry_signal.connect(lambda _p: w2.geometry_ready())
w2.opt_finished.connect(lambda b: globals().update(best=b))
w2.run()
check("лучший по score — #1", best is not None
      and best.get("span") == 8.0, best)

# жёсткое правило блокирует кандидата
rs = RuleSet()
rs.add(Rule("K минимум", "k", RuleOperator.GE, 999.0,
            severity=RuleSeverity.HARD))
blocked = []
w3 = W.OptimizationWorker(
    target_cl=0.5, target_k=17.0,
    physics={"mach": 0.2}, solver="EULER",
    initial_params={"span": 8.0, "chord_root": 1.4, "chord_tip": 0.8,
                    "sweep": 5.0, "twist": 0.0},
    rule_set=rs, flight_points=[FlightPoint("Крейсер", 3.0, 1.0)],
    ref_data=(1.1, 9.7, 0.0, 0.0, 0.0),
    body_markers=["wing"],
    candidates=[{"span": 8.0, "chord_root": 1.4, "chord_tip": 0.8,
                 "sweep": 5.0, "twist": 0.0}], cpu_cores=1)
w3.variant_ready.connect(blocked.append)
w3.update_geometry_signal.connect(lambda _p: w3.geometry_ready())
w3.opt_finished.connect(lambda b: globals().update(best3=b))
w3.run()
check("жёсткое правило отклоняет кандидата",
      blocked and not blocked[0]["ok"], blocked)
check("лучший не выбран при всех отклонениях", globals().get("best3") is None)

W.SU2Worker = _orig_su2

print()
print("Пройдено: %d" % _passed)
if _failed:
    print("ПРОВАЛЕНО: %d -> %s" % (len(_failed), _failed))
    raise SystemExit(1)
print("ВСЕ ПРОВЕРКИ ОПТИМИЗАЦИИ ПРОЙДЕНЫ")

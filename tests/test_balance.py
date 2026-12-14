# -*- coding: utf-8 -*-
"""Тесты механики «Массы и балансировка» и V-n диаграммы прочности.

Запуск:  python tests/test_balance.py
Стиль — как у остальных скрипт-тестов репозитория (не pytest): печать
проверок и sys.exit(1) при провале.

Знаковые соглашения physics/balance.py проверяются на синтетике с
заранее известным ответом: крыло с x_np = 0.32 САХ относительно точки
RefData O = 0.25 САХ даёт dCm/dCL = −0.07; ЦМ на 0.28 САХ → SM = 0.04;
cm0 = +0.02 → CL_trim = cm0/SM = 0.5.
"""
import math
import os
import sys

import numpy as np

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from physics.balance import (balance_assessment, elevator_deflection,
                             format_report, mass_and_cg, moment_slope,
                             neutral_point, static_margin, trim_aoa)
from physics.structural import structural_assessment, vn_diagram

FAIL = []


def check(name, cond, detail=""):
    tag = "[OK]  " if cond else "[FAIL]"
    print(f"  {tag} {name}" + (f" ({detail})" if detail and not cond else ""))
    if not cond:
        FAIL.append(name)


print("physics/balance: масса и ЦМ")
mc = mass_and_cg([
    {"name": "крыло", "mass": 10.0, "position": (1.0, 0.0, 0.0)},
    {"name": "аккум", "mass": 30.0, "position": (0.0, 0.0, 0.0)},
])
check("полная масса 40 кг", abs(mc["m_total"] - 40.0) < 1e-9)
check("ЦМ = 0.25 м (взвешенное среднее)", abs(mc["cg"][0] - 0.25) < 1e-9)
mc0 = mass_and_cg([{"name": "пусто", "mass": 0.0, "position": (1, 2, 3)}])
check("без масс → cg=None", mc0["cg"] is None and mc0["m_total"] == 0.0)

print("physics/balance: нейтральная точка и устойчивость")
rng = np.random.default_rng(1)
cl = np.linspace(0.05, 0.9, 12)
cm = 0.02 - 0.07 * cl + rng.normal(0, 1e-4, cl.size)
aoa = (cl - 0.1) / 5.0
fit = moment_slope(cl, cm)
check("dCm/dCL = -0.07", abs(fit["cm_cl"] + 0.07) < 1e-3)
check("cm0 = +0.02", abs(fit["cm0"] - 0.02) < 1e-3)
x_np = neutral_point(fit["cm_cl"], 0.25)
check("x_np = 0.32 САХ", abs(x_np - 0.32) < 1e-3)
sm = static_margin(x_np, 0.28)
check("SM = 0.04 (допуск шума регрессии)", abs(sm - 0.04) < 2e-3)
tr = trim_aoa(aoa, cl, cm, sm)
check("CL_trim = cm0/SM = 0.5", abs(tr["cl_trim"] - 0.5) < 2e-2)
check("α_trim = (CL-0.1)/5 = 0.08", abs(tr["aoa_trim"] - 0.08) < 3e-3)
check("δe = -Cm/Cm_de", abs(elevator_deflection(-0.03, 0.015) - 2.0) < 1e-9)
check("SM<=0 → балансировки нет",
      trim_aoa(aoa, cl, cm, -0.1)["cl_trim"] != tr["cl_trim"]
      and math.isnan(trim_aoa(aoa, cl, cm, -0.1)["cl_trim"]))

items = [{"name": "все", "mass": 12.0, "position": (0.28, 0.0, 0.0)}]
res = balance_assessment(items, {"aoa": aoa, "cl": cl, "cm": cm},
                         mac=1.0, x_ref_over_c=0.25, x_le_mac=0.0,
                         cm_de=0.015, target_aoa=math.degrees(0.08))
check("сводка: SM=0.04", abs(res["sm"] - 0.04) < 1e-3)
check("сводка: CL_trim=0.5", abs(res["cl_trim"] - 0.5) < 2e-2)
res_bad = balance_assessment(
    [{"name": "x", "mass": 5.0, "position": (0.5, 0, 0)}],
    {"aoa": aoa, "cl": cl, "cm": cm}, mac=1.0, x_le_mac=0.0)
check("ЦМ позади НТ → НЕУСТОЙЧИВ",
      res_bad["sm"] < 0 and "НЕУСТОЙЧИВ" in res_bad["verdict"])
res1 = balance_assessment(items, {"aoa": [3.0], "cl": [0.36], "cm": [-0.005]},
                          mac=1.0, x_le_mac=0.0)
check("1 режим поляры → честный отказ по НТ, массы считаны",
      res1["x_np_over_c"] is None and res1["m_total"] > 0)


def _verdict_at(x_cg):
    r = balance_assessment(
        [{"name": "a", "mass": 10.0, "position": (x_cg, 0, 0)}],
        {"aoa": aoa, "cl": cl, "cm": cm}, mac=1.0, x_le_mac=0.0)
    return r["verdict"]


check("центровка в допуске 5..30% (SM=0.15)",
      "в допуске" in _verdict_at(0.17))
check("задняя центровка (SM=0.04) — предупреждение",
      "Задняя центровка" in _verdict_at(0.28))
check("передняя центровка (SM=0.35) — предупреждение",
      "Передняя центровка" in _verdict_at(-0.03))
check("ЦМ за НТ — НЕУСТОЙЧИВ",
      "НЕУСТОЙЧИВ" in _verdict_at(0.50))
rep = format_report(res)
check("отчёт содержит SM и вердикт",
      "SM" in rep and "Вердикт" in rep and "CL" in rep)
check("отчёт содержит коридор ЦМ в метрах",
      "Коридор ЦМ" in rep and res["corridor_m"][0] < res["corridor_m"][1])
check("НТ позади задней границы коридора ЦМ (устойчивая геометрия)",
      res["corridor_m"][0] < res["corridor_m"][1] < res["x_np_m"])

print("physics/structural: V-n диаграмма")
vnd = vn_diagram(mass_kg=1200, s_ref=13.5, cl_max=1.4,
                 cl_alpha_per_rad=5.0, v_cruise=60, v_dive=84,
                 n_limit=3.8, mean_chord=1.3)
check("Vs = sqrt(2·(W/S)/(ρ·CLmax)) ≈ 31.9",
      abs(vnd["v_stall"] - 31.88) < 0.1, f"{vnd['v_stall']:.2f}")
check("Va = Vs·sqrt(n_limit)",
      abs(vnd["v_a"] - vnd["v_stall"] * math.sqrt(3.8)) < 1e-6)
check("n_min = -0.4·n_limit", abs(vnd["n_min"] + 0.4 * 3.8) < 1e-9)
check("K_g в (0.2, 1)", 0.2 < vnd["k_g"] < 1.0, f"{vnd['k_g']:.3f}")
ok_curves = all(len(p) == 2 and all(math.isfinite(q) for q in p)
                for _, pts in vnd["curves"] for p in pts)
check("кривые корректны (пары чисел, всё конечно)", ok_curves)
_top = next(pts for lbl, pts in vnd["curves"] if "верх" in lbl)
check("на кривой верха максимум = n_limit",
      max(p[1] for p in _top) >= 3.8 - 1e-9)
g = vnd["gust_points"][0]
check("порыв на Vc выше 1g", g["n_pos"] > 1.0)

print("интеграция: структурный расчёт не сломан")
sa = structural_assessment(span=15.0, chord_root=1.5, mass_aircraft=1200.0,
                           mass_wing=0.0, n_limit=3.8)
check("структурный вердикт присутствует", bool(sa.get("verdict")))
# Разгрузка массой крыла отключена (mass_wing=0): эллипс обязан совпасть
# с аналитикой 4/(3π)·L·s — это контракт root_forces.
check("эллипс без разгрузки: M = аналитика",
      abs(sa["M_root"] - sa["M_analytic"]) / max(sa["M_analytic"], 1e-9)
      < 1e-9)
sa2 = structural_assessment(span=15.0, chord_root=1.5, mass_aircraft=1200.0,
                            mass_wing=600.0, n_limit=3.8)
check("разгрузка массой крыла уменьшает момент",
      0.0 < sa2["M_root"] < sa["M_root"])
check("прогиб конца крыла считается и правдоподобен (0..полуразмах)",
      0.0 < sa["tip_deflection"] < 7.5
      and 0.0 < sa["tip_deflection_ratio"] < 0.5,
      "%.3f (%.1f%%)" % (sa["tip_deflection"],
                         100 * sa["tip_deflection_ratio"]))
check("прогиб растёт с перегрузкой",
      structural_assessment(span=15.0, chord_root=1.5, mass_aircraft=1200.0,
                            mass_wing=600.0, n_limit=6.0)["tip_deflection"]
      > sa["tip_deflection"])

print()
if FAIL:
    print(f"ПРОВАЛЕНО ТЕСТОВ: {len(FAIL)} → {FAIL}")
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ БАЛАНСА И V-n ПРОЙДЕНЫ")

print("UI: страницы и обработчики (offscreen, MainWindow через __new__)")
from PyQt5.QtWidgets import QApplication, QDoubleSpinBox  # noqa: E402
app = QApplication.instance() or QApplication([])

from ui.analysis_pages import build_balance_page, build_structural_page  # noqa: E402
import ui.main_window as mw  # noqa: E402
import pyvista as pv  # noqa: E402

page_b, mb_w = build_balance_page()
page_s, st_w = build_structural_page()
check("страница баланса создалась с таблицей", mb_w["table"].columnCount() == 5)
check("страница прочности с чекбоксами",
      "mass_from_balance" in st_w and "fill_from_model" in st_w
      and "cl_max" in st_w and "btn_vn" in st_w)

win = mw.MainWindow.__new__(mw.MainWindow)


class _Log:
    def __init__(self):
        self.lines = []

    def append(self, s):
        self.lines.append(str(s))


win.log_text = _Log()
win.bodies = []
wing_mesh = None
_wing_stl = os.path.join(_ROOT, "..", "repro", "naca_wing.stl")
if os.path.exists(_wing_stl):
    wing_mesh = pv.read(_wing_stl)
if wing_mesh is None:
    # фолбэк: тонкая пластина-крыло 2 х 1 м
    wing_mesh = pv.Plane(i_size=1.0, j_size=2.0, direction=(0, 0, 1))
win.bodies = [{"name": "Крыло", "role": "wing", "mesh": wing_mesh},
              {"name": "Фюзеляж", "role": "other",
               "mesh": pv.Cylinder(height=3.0, radius=0.2)}]
win.all_results = [
    {"aoa": 0.0, "cl": 0.1, "cd": 0.02, "cm": 0.02 - 0.07 * 0.1,
     "error": False, "converged": True},
    {"aoa": 3.0, "cl": 0.36, "cd": 0.025, "cm": 0.02 - 0.07 * 0.36,
     "error": False, "converged": True},
    {"aoa": 6.0, "cl": 0.62, "cd": 0.035, "cm": 0.02 - 0.07 * 0.62,
     "error": False, "converged": True},
]
win.w_span, win.w_chord_root, win.w_chord_tip = (QDoubleSpinBox(),
                                                 QDoubleSpinBox(),
                                                 QDoubleSpinBox())
win.w_span.setValue(2)
win.w_chord_root.setValue(1)
win.w_pos_x = QDoubleSpinBox()
win.w_pos_y, win.w_pos_z = QDoubleSpinBox(), QDoubleSpinBox()
win.w_sweep = QDoubleSpinBox()
win.mb_w, win.st_w = mb_w, st_w
from config.flight_conditions import FlightConditions  # noqa: E402
win.flight = FlightConditions()

win.balance_fill_from_bodies()
check("«Из модели» заполняет 2 компонента",
      mb_w["table"].rowCount() == 2)
mb_w["table"].item(0, 1).setText("12.0")
mb_w["table"].item(0, 2).setText("0.28")
mb_w["table"].item(0, 3).setText("0.0")
mb_w["table"].item(0, 4).setText("0.0")
mb_w["table"].item(1, 1).setText("8.0")
mb_w["table"].item(1, 2).setText("0.0")
mb_w["table"].item(1, 3).setText("0.0")
mb_w["table"].item(1, 4).setText("0.0")
win.run_balance_check()
check("отчёт баланса отрисован", len(mb_w["out"].toPlainText()) > 100)
check("масса передалась в прочность",
      getattr(win, "_last_balance_mass", 0.0) > 19.0
      and abs(st_w["mass_aircraft"].value() - 20.0) < 1e-6)

# V-n: с заглушками графического холста
class _Axes:
    def _any(self, *a, **k):
        pass

    clear = grid = tick_params = plot = axhline = axvline = set_title = \
        set_xlabel = set_ylabel = legend = _any


class _Canvas:
    axes1 = _Axes()

    def draw(self):
        pass


class _Tabs:
    def setCurrentWidget(self, *a):
        pass


win.plot_canvas = _Canvas()
win.bottom_tabs = _Tabs()
win.ae_w = mb_w  # ae_w не читается в plot_vn, кроме v_dive — подменим ниже
class _AEW(dict):
    pass
try:
    win.ae_w = st_w  # v_dive отсутствует → 1.4·Vc ветка
except Exception:
    pass
win.ae_w = {"v_dive": type("F", (), {"value": lambda s: 0.0})()}
win.plot_vn_diagram()
check("V-n отчёт отрисован", "V-n диаграмма построена" in
      st_w["out"].toPlainText())
check("V-n указывает расчётный случай для прочности",
      "Расчётный случай для прочности" in st_w["out"].toPlainText())
check("лог не пуст после прогонов", len(win.log_text.lines) >= 3)

assert st_w["cl_max"].value() == st_w["cl_alpha"].value() == 0
assert "CL_max=0.62" in st_w["out"].toPlainText()
assert "CLα=4.97" in st_w["out"].toPlainText()
assert "Срыв не подтверждён" in st_w["out"].toPlainText()
win.all_results = []
win.plot_vn_diagram()
assert "два разных угла" in st_w["out"].toPlainText()
win.balance_fill_from_bodies()
assert win._last_balance_mass == 0
st_w["cl_max"].setValue(.2)
st_w["cl_alpha"].setValue(.5)
st_w["mass_aircraft"].setValue(1200)
win.ae_w["v_dive"] = type("Dive", (), {"value": lambda s: 180.0})()
win.plot_vn_diagram()
summary = st_w["out"].toPlainText()
assert "Vs > Vc" in summary and "Va > Vd" in summary
assert "задайте перегрузку" not in summary
assert "поле «Масса ЛА»" in summary
if FAIL:
    sys.exit(1)

from physics.structural import format_report as format_strength
case = structural_assessment(span=9.02, chord_root=1.44, mass_aircraft=1200,
                             mass_wing=600, n_limit=3.8)
assert abs(case["M_root"] / case["M_analytic"] - .5) < 1e-8
assert "Эллипс без разгрузки" in format_strength(case)
assert "одной консоли" in format_strength(case)
win.run_structural_check()
assert "поле «Масса ЛА»" in st_w["out"].toPlainText()
st_w["mass_wing"].setValue(1200)
win.run_structural_check()
assert win._last_structural is None
assert "меньше полной массы" in st_w["out"].toPlainText()

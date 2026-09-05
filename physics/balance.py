# -*- coding: utf-8 -*-
"""
physics/balance.py — массы, центровка, продольная устойчивость и
балансировка.

ТЗ, раздел «Trim & Balancing». Заменяет однострочную оценку
``δe = −Cm/Cm_de`` на полноценную механику: массовая сводка → центр
масс, нейтральная точка из расчётной поляры, запас продольной
устойчивости, балансировочный угол атаки и потребная эффективность
органов управления.

Модель и знаковые соглашения
----------------------------
* Все X — вдоль оси модели (поток при α=0), метры.
* Аэродинамика приходит из SU2: ``Cm`` нормирован относительно точки
  O = (ox, oy, oz) из RefData и хорды Lref (= MAC крыла).
* Перенос момента подъёмной силы L, приложенной в x_cp, в точку x::

      M_x = −L·(x_cp − x)  →  Cm_x = Cm_O + CL·(x − x_O)/c

  поэтому наклон ``dCm_O/dCL`` и положение нейтральной точки связаны
  как ``x_np/c = x_O/c − dCm_O/dCL`` (устойчивый самолёт: наклон < 0,
  нейтральная точка позади точки расчёта момента).
* Центровка в долях САХ: ``x_cg/c = (x_cg − x_le_MAC)/MAC`` —
  проекция X-координаты центра масс на линию хорды (ось X модели).
* Запас продольной устойчивости ``SM = x_np/c − x_cg/c`` (положительный
  = устойчив).
* Балансировка: ``Cm_cg(α) = Cm_O(α) + CL(α)·(x_cg/c − x_O/c) = 0``.
  В линейном участке поляры ``CL_trim = cm0_O/SM`` и α_trim берётся из
  линейного приближения CL(α).

Модуль даёт инженерную оценку ранней стадии проектирования; для
сертификации нужны весовые испытания и продувки.
"""

from __future__ import annotations

import math
from typing import Dict, Optional, Sequence

import numpy as np

G0 = 9.80665  # м/с²


# ---------------------------------------------------------------------------
# 1. Массовая сводка и центр масс
# ---------------------------------------------------------------------------

def mass_and_cg(items: Sequence[dict]) -> Dict[str, object]:
    """Центр масс по списку компонентов.

    ``items``: [{'name': str, 'mass': кг, 'position': (x, y, z) м}, ...].
    Компоненты с нулевой/отрицательной массой пропускаются (но остаются
    в отчёте как «без массы»).

    Возвращает ``{'m_total': кг, 'cg': (x, y, z), 'n_items': int,
    'n_massless': int}`` или ``{'m_total': 0.0, 'cg': None}``, если масс
    нет вовсе.
    """
    m_total = 0.0
    mx = my = mz = 0.0
    n_used = 0
    n_empty = 0
    for it in items or []:
        try:
            m = float(it.get("mass", 0.0) or 0.0)
        except (TypeError, ValueError):
            m = 0.0
        if m <= 0.0:
            n_empty += 1
            continue
        pos = it.get("position") or (0.0, 0.0, 0.0)
        x, y, z = (float(pos[0]), float(pos[1]), float(pos[2]))
        m_total += m
        mx += m * x
        my += m * y
        mz += m * z
        n_used += 1
    if m_total <= 0.0:
        return {"m_total": 0.0, "cg": None, "n_items": int(n_used),
                "n_massless": int(n_empty)}
    return {"m_total": float(m_total),
            "cg": (mx / m_total, my / m_total, mz / m_total),
            "n_items": int(n_used), "n_massless": int(n_empty)}


# ---------------------------------------------------------------------------
# 2. Аэродинамика: нейтральная точка и балансировка
# ---------------------------------------------------------------------------

def moment_slope(cl: Sequence[float], cm: Sequence[float]
                 ) -> Optional[Dict[str, float]]:
    """Линейная регрессия Cm = cm0 + (dCm/dCL)·CL.

    Требует ≥2 точек с различающимися CL. Возвращает
    ``{'cm0', 'cm_cl', 'r2', 'n'}`` или None (мало точек / вырожденный
    разброс).
    """
    x = np.asarray(cl, dtype=float)
    y = np.asarray(cm, dtype=float)
    ok = np.isfinite(x) & np.isfinite(y)
    x, y = x[ok], y[ok]
    if x.size < 2 or float(x.max() - x.min()) < 1e-9:
        return None
    slope, intercept = np.polyfit(x, y, 1)
    y_hat = slope * x + intercept
    ss_res = float(np.sum((y - y_hat) ** 2))
    ss_tot = float(np.sum((y - y.mean()) ** 2))
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 1e-12 else float("nan")
    return {"cm0": float(intercept), "cm_cl": float(slope),
            "r2": float(r2), "n": int(x.size)}


def neutral_point(cm_cl_per_cl: float, x_ref_over_c: float = 0.25
                  ) -> float:
    """Положение нейтральной точки в долях САХ от носка.

    ``cm_cl_per_cl`` — наклон dCm_O/dCL относительно точки расчёта
    момента O; ``x_ref_over_c`` — положение O в долях САХ (RefData
    ставит O на четверть хорды, 0.25).
    """
    return float(x_ref_over_c) - float(cm_cl_per_cl)


def static_margin(x_np_over_c: float, x_cg_over_c: float) -> float:
    """Запас продольной устойчивости (положительный = устойчив)."""
    return float(x_np_over_c) - float(x_cg_over_c)


def trim_aoa(aoa: Sequence[float], cl: Sequence[float],
             cm: Sequence[float], sm: float,
             x_ref_over_c: float = 0.25,
             x_cg_over_c: float = 0.25) -> Optional[Dict[str, float]]:
    """Балансировочный угол атаки и CL при Cm_цг = 0.

    Линейный участок: Cm_O = cm0 + (dCm/dCL)·CL, тогда
    ``CL_trim = cm0 / SM`` (см. докстринг модуля), а α_trim — из
    линейного приближения CL(α). При SM ≤ 0 балансировка крылом
    невозможна (расходимость/управляемость) — возвращаются только
    значения по поляре без δ.

    Возвращает ``{'cl_trim', 'aoa_trim', 'cm0', 'cm_cl'}`` или None.
    """
    fit = moment_slope(cl, cm)  # Cm = cm0 + (dCm/dCL)·CL
    if fit is None:
        return None
    if sm <= 1e-6:
        return {"cl_trim": float("nan"), "aoa_trim": float("nan"),
                "cm0": fit["cm0"], "cm_cl": fit["cm_cl"]}
    cl_trim = fit["cm0"] / sm
    # CL(α) линейным МНК напрямую:
    a = np.asarray(aoa, dtype=float)
    c = np.asarray(cl, dtype=float)
    ok = np.isfinite(a) & np.isfinite(c)
    a, c = a[ok], c[ok]
    if a.size < 2 or float(a.max() - a.min()) < 1e-9:
        return None
    slope_cl, intercept_cl = np.polyfit(a, c, 1)
    if abs(slope_cl) < 1e-12:
        return None
    aoa_trim = (cl_trim - intercept_cl) / slope_cl
    return {"cl_trim": float(cl_trim), "aoa_trim": float(aoa_trim),
            "cm0": fit["cm0"], "cm_cl": fit["cm_cl"],
            "cl_alpha_deg": float(slope_cl)}


def elevator_deflection(cm_residual: float, cm_de: float) -> float:
    """Потребное отклонение руля, град: δe = −Cm_остат / (dCm/dδe)."""
    if abs(float(cm_de)) < 1e-9:
        return float("nan")
    return -float(cm_residual) / float(cm_de)


# ---------------------------------------------------------------------------
# 3. Сводная оценка
# ---------------------------------------------------------------------------

def balance_assessment(items: Sequence[dict], polar: Dict[str, np.ndarray],
                       mac: float, x_ref_over_c: float = 0.25,
                       x_le_mac: Optional[float] = None,
                       cm_de: Optional[float] = None,
                       target_aoa: Optional[float] = None,
                       sm_limits: Sequence[float] = (0.05, 0.30)
                       ) -> Dict[str, object]:
    """Полная центровка + устойчивость + балансировка.

    ``items``       — компоненты для mass_and_cg;
    ``polar``       — словарь массивов из postprocessing.polar.build_polar
                      (ключи aoa/cl/cm);
    ``mac``         — средняя аэродинамическая хорда (RefData Lref), м;
    ``x_ref_over_c``— точка расчёта момента в долях САХ (0.25);
    ``x_le_mac``    — X носка САХ, м (из RefData: ox − 0.25·Lref); если
                      не задана, центровка считается только в метрах;
    ``cm_de``       — эффективность руля dCm/dδe (1/град), опционально;
    ``target_aoa``  — режим, для которого считается потребный δe
                      (по умолчанию — последняя точка поляры).

    Возвращает словарь с массой, ЦМ, x_np, SM, вердиктом, α_trim и δe.
    """
    mc = mass_and_cg(items)
    out: Dict[str, object] = {
        "m_total": mc["m_total"],
        "cg": mc["cg"],
        "n_items": mc.get("n_items", 0),
        "n_massless": mc.get("n_massless", 0),
        "mac": float(mac),
        "x_ref_over_c": float(x_ref_over_c),
    }
    aoa = np.asarray(polar.get("aoa", np.array([])), dtype=float)
    cl = np.asarray(polar.get("cl", np.array([])), dtype=float)
    cm = np.asarray(polar.get("cm", np.array([])), dtype=float)
    ok = np.isfinite(cm)
    fit = moment_slope(cl[ok], cm[ok]) if ok.any() else None
    if fit is None or fit["n"] < 2:
        out.update({"x_np_over_c": None, "cm_cl": None, "r2": None,
                    "sm": None, "verdict":
                    "Для нейтральной точки нужно ≥2 расчётных режима "
                    "с разными CL (прогон по нескольким углам атаки). "
                    "Массы и ЦМ посчитаны."})
        return out
    x_np = neutral_point(fit["cm_cl"], x_ref_over_c)
    out.update({"x_np_over_c": x_np, "cm_cl": fit["cm_cl"],
                "cm0": fit["cm0"], "r2": fit["r2"], "n_points": fit["n"]})

    cg = mc["cg"]
    if cg is None or x_le_mac is None or mac <= 1e-9:
        out.update({"x_cg_over_c": None, "sm": None,
                    "verdict": "Центр масс не определён (нет масс) или "
                               "нет x_le_MAC — SM не считается."})
        return out
    # Допуск центровки: (минимальный запас — задняя граница ЦМ,
    # максимальный — передняя; слишком стабильно = рулю не хватает
    # мощности поднять нос). По умолчанию 5%..30% САХ.
    try:
        _sm_min = float(sm_limits[0])
        _sm_max = float(sm_limits[1])
    except (TypeError, ValueError, IndexError):
        _sm_min, _sm_max = 0.05, 0.30
    out["sm_limits"] = (_sm_min, _sm_max)
    x_cg_c = (float(cg[0]) - float(x_le_mac)) / float(mac)
    sm = static_margin(x_np, x_cg_c)
    out.update({"x_cg_over_c": float(x_cg_c), "sm": float(sm),
                # Те же величины в метрах модели + коридор ЦМ:
                # задняя граница = НТ − SM_min, передняя = НТ − SM_max.
                "x_np_m": float(x_le_mac) + x_np * float(mac),
                "x_cg_m": float(cg[0]),
                "corridor_m": (float(x_le_mac)
                               + (x_np - _sm_max) * float(mac),
                               float(x_le_mac)
                               + (x_np - _sm_min) * float(mac))})
    if sm < 0.0:
        verdict = "НЕУСТОЙЧИВ: ЦМ позади нейтральной точки"
    elif sm < _sm_min:
        verdict = ("Задняя центровка: запас %.1f%% < %.1f%% САХ — "
                   "на грани устойчивости" % (sm * 100, _sm_min * 100))
    elif sm > _sm_max:
        verdict = ("Передняя центровка: запас %.1f%% > %.1f%% САХ — "
                   "слишком стабильно, рулю может не хватить мощности"
                   % (sm * 100, _sm_max * 100))
    else:
        verdict = ("Устойчив, центровка в допуске %.0f%%..%.0f%% САХ"
                   % (_sm_min * 100, _sm_max * 100))
    out["verdict"] = verdict

    tr = trim_aoa(aoa, cl, cm, sm, x_ref_over_c, x_cg_c)
    if tr is not None:
        out.update({"cl_trim": tr.get("cl_trim"),
                    "aoa_trim": tr.get("aoa_trim")})
        if target_aoa is None and aoa.size:
            target_aoa = float(aoa[-1])
        if target_aoa is not None and cm_de:
            cl_at = _cl_at_aoa(aoa, cl, target_aoa)
            cm_residual = (fit["cm0"] + fit["cm_cl"] * cl_at
                           + cl_at * (x_cg_c - x_ref_over_c))
            out["aoa_target"] = float(target_aoa)
            out["cm_residual_at_target"] = float(cm_residual)
            out["de_required"] = elevator_deflection(cm_residual, cm_de)
    return out


def _cl_at_aoa(aoa: np.ndarray, cl: np.ndarray, aoa_t: float) -> float:
    """CL на заданном α: точное попадание или линейная интерполяция."""
    a = np.asarray(aoa, dtype=float)
    c = np.asarray(cl, dtype=float)
    ok = np.isfinite(a) & np.isfinite(c)
    a, c = a[ok], c[ok]
    if not a.size:
        return float("nan")
    idx = int(np.argmin(np.abs(a - aoa_t)))
    if abs(a[idx] - aoa_t) < 1e-9:
        return float(c[idx])
    if a.size < 2:
        return float(c[idx])
    order = np.argsort(a)
    return float(np.interp(aoa_t, a[order], c[order]))


# ---------------------------------------------------------------------------
# 4. Отчёт
# ---------------------------------------------------------------------------

def format_report(res: Dict[str, object]) -> str:
    """Человекочитаемый отчёт по центровке и устойчивости."""
    def _fmt(v, unit="", nd=2):
        try:
            if v is None or (isinstance(v, float) and not math.isfinite(v)):
                return "—"
            return f"{float(v):.{nd}f}{(' ' + unit) if unit else ''}"
        except (TypeError, ValueError):
            return "—"

    cg = res.get("cg")
    lines = ["МАССЫ И БАЛАНСИРОВКА", "=" * 44,
             f"Полная масса          : {_fmt(res.get('m_total'), 'кг', 1)}",
             f"Компонентов с массой  : {_fmt(res.get('n_items'), '', 0)}"
             f" (без массы: {_fmt(res.get('n_massless'), '', 0)})"]
    if cg is not None:
        lines.append(f"ЦМ (X, Y, Z)          : "
                     f"({_fmt(cg[0], 'м', 3)}, {_fmt(cg[1], 'м', 3)}, "
                     f"{_fmt(cg[2], 'м', 3)})")
    if res.get("x_cg_over_c") is not None:
        lines.append(f"ЦМ в долях САХ        : "
                     f"{_fmt(res.get('x_cg_over_c'), '', 3)}")
    if res.get("x_np_over_c") is not None:
        lines.append(f"Нейтральная точка x/c : "
                     f"{_fmt(res.get('x_np_over_c'), '', 3)}"
                     f"  (dCm/dCL = {_fmt(res.get('cm_cl'), '', 4)},"
                     f" R² = {_fmt(res.get('r2'), '', 3)})")
    if res.get("sm") is not None:
        _lim = res.get("sm_limits") or (0.05, 0.30)
        lines.append(f"Запас устойчивости SM : {_fmt(res.get('sm'), '', 3)}"
                     f"  (допуск {_fmt(_lim[0] * 100, '%', 0)}.."
                     f"{_fmt(_lim[1] * 100, '%', 0)} САХ)")
    if res.get("x_np_m") is not None:
        lines.append(f"Нейтральная точка, X  : {_fmt(res.get('x_np_m'), 'м', 3)}")
    if res.get("corridor_m") is not None:
        _c = res["corridor_m"]
        lines.append(f"Коридор ЦМ по X       : {_fmt(_c[0], 'м', 3)}.."
                     f"{_fmt(_c[1], 'м', 3)}  (допустимое положение ЦМ)")
    lines.append(f"Вердикт               : {res.get('verdict', '—')}")
    if res.get("aoa_trim") is not None:
        lines.append(f"Балансировка: CL = "
                     f"{_fmt(res.get('cl_trim'), '', 3)} при α = "
                     f"{_fmt(res.get('aoa_trim'), '°', 2)}")
    if res.get("de_required") is not None:
        lines.append(f"На α = {_fmt(res.get('aoa_target'), '°', 2)}: "
                     f"Cm_остат = "
                     f"{_fmt(res.get('cm_residual_at_target'), '', 4)}, "
                     f"потребный δe = {_fmt(res.get('de_required'), '°', 2)}")
    return "\n".join(lines)

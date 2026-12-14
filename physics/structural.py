# -*- coding: utf-8 -*-
"""
physics/structural.py — оценочная прочность крыла.

ТЗ, пункт «Низкий приоритет — прочность».

Модель
------
Крыло рассматривается как консольная балка с эквивалентным
лонжероном-коробкой. Расчёт идёт в три шага:

1. **Нагрузка по размаху.** Подъёмная сила распределяется по размаху
   эллиптически (по умолчанию) или треугольно; масса крыла вычитается
   как разгрузка (inertia relief).

2. **Усилия в корне.** Перерезывающая сила ``Q`` и изгибающий момент
   ``M`` суммируют усилия двух консолей. Для эллиптического
   распределения без разгрузки результат совпадает с аналитикой (проверяется
   тестами)::

       Q_root = L_total
       M_root = (4 / 3π) · L_total · (span/2) ≈ 0.4244 · L · s

3. **Напряжения и запас.** Нормальные напряжения в полках лонжерона
   ``σ = M / (h · A_cap)``, касательные в стенке, масса конструкции из
   требуемой площади полок. Запас прочности — относительно
   допустимых напряжений с учётом эксплуатационной перегрузки и
   коэффициента безопасности 1.5.

Модуль не заменяет прочностной расчёт КД — это оценка на ранней стадии
проектирования, которая показывает порядок величин и «красные флаги».
"""

from __future__ import annotations

import math
from typing import Dict, Optional, Sequence, Tuple

import numpy as np

G0 = 9.80665                      # м/с², стандартное ускорение
SAFETY_FACTOR_DEFAULT = 1.5       # авиационный коэффициент безопасности
RHO_ALUMINUM = 2700.0             # кг/м³
SIGMA_ALLOW_ALUMINUM = 2.8e8      # Па (допустимое, Д16Т с запасом по ресурсу)
TAU_ALLOW_ALUMINUM = 1.6e8        # Па
E_ALUMINUM = 7.2e10               # Па, модуль Юнга Д16Т


def tip_deflection(L_total: float, span: float, EI: float,
                   dist: str = "elliptic", mass_wing: float = 0.0,
                   n_load: float = 1.0, n_points: int = 501) -> float:
    """Прогиб конца консольного крыла под той же нагрузкой, что и корень.

    Изгибная жёсткость эквивалентного лонжерона постоянна по размаху:
    ``EI = E · (2·A_cap) · (h/2)²`` (две полки на ±h/2). Интегрирование
    двукратным трапецеидальным правилом на сетке η∈[0,1]:
    M(η) → κ=M/EI → θ=∫κ → δ=∫θ. Точность интегрирования зависит от числа узлов.

    Возвращает прогиб конца, м (положительный вниз-вверх не различаем).
    """
    if EI <= 0.0 or span <= 0.0 or L_total <= 0.0:
        return 0.0
    s = span / 2.0
    eta = np.linspace(0.0, 1.0, int(n_points))
    shape = spanwise_shape(eta * s, s, dist)
    shape_i, shape_m = _shape_integral(s, dist)
    q_aero = L_total / (2.0 * s * shape_i) * shape
    q_inertia = ((mass_wing * G0 * n_load) / (2.0 * s * shape_i)) * shape
    w = np.clip(q_aero - q_inertia, 0.0, None)   # Н/м, неотрицательная
    # V(η) = ∫_η^1 w·s·dξ;  M(η) = ∫_η^1 V·s·dξ  (обратные накопления)
    V = np.zeros_like(eta)
    M = np.zeros_like(eta)
    deta = 1.0 / (len(eta) - 1)
    for i in range(len(eta) - 2, -1, -1):
        V[i] = V[i + 1] + 0.5 * s * deta * (w[i] + w[i + 1])
    for i in range(len(eta) - 2, -1, -1):
        M[i] = M[i + 1] + 0.5 * s * deta * (V[i] + V[i + 1])
    kappa = M / float(EI)
    theta = np.zeros_like(eta)
    delta = np.zeros_like(eta)
    for i in range(1, len(eta)):
        theta[i] = theta[i - 1] + 0.5 * s * deta * (kappa[i - 1] + kappa[i])
    for i in range(1, len(eta)):
        delta[i] = delta[i - 1] + 0.5 * s * deta * (theta[i - 1] + theta[i])
    return float(delta[-1])


# ---------------------------------------------------------------------------
# 1. Распределение нагрузки по размаху
# ---------------------------------------------------------------------------

def spanwise_shape(y: np.ndarray, half_span: float, dist: str = "elliptic"
                   ) -> np.ndarray:
    """Безразмерная форма распределения (максимум = 1 в корне).

    ``dist``: ``"elliptic"`` — эллипс, ``"triangular"`` — линейное спадание
    к концу крыла, ``"uniform"`` — равномерно.
    """
    y = np.asarray(y, dtype=float)
    eta = np.clip(y / max(half_span, 1e-9), 0.0, 1.0)
    d = str(dist).lower()
    if d.startswith("ell"):
        return np.sqrt(np.clip(1.0 - eta ** 2, 0.0, None))
    if d.startswith("tri"):
        return 1.0 - eta
    if d.startswith("uni"):
        return np.ones_like(eta)
    raise ValueError(f"Неизвестное распределение: {dist!r}")


def _shape_integral(half_span: float, dist: str) -> Tuple[float, float]:
    """Аналитические ∫shape·dη и ∫shape·η·dη по η∈[0,1]."""
    d = str(dist).lower()
    if d.startswith("ell"):
        return math.pi / 4.0, 1.0 / 3.0
    if d.startswith("tri"):
        return 0.5, 1.0 / 6.0
    if d.startswith("uni"):
        return 1.0, 0.5
    raise ValueError(f"Неизвестное распределение: {dist!r}")


def root_forces(L_total: float, span: float, mass_wing: float = 0.0,
                dist: str = "elliptic", n_load: float = 1.0,
                n_points: int = 2001) -> Dict[str, float]:
    """Перерезывающая сила и изгибающий момент в корне крыла.

    ``L_total``   — полная подъёмная сила (на обе половины), Н;
    ``mass_wing`` — масса крыла, кг (разгружает корень);
    ``n_load``    — перегрузка, с которой считается вес конструкции.

    Q, M и M_analytic сохраняют прежнюю нормировку на обе консоли.
    Для расчёта сечения используйте Q_panel, M_panel и M_panel_unloaded.
    """
    s = max(float(span), 1e-9) / 2.0
    shape_i, shape_m = _shape_integral(s, dist)

    # Погонная нагрузка в корне (аэродинамика)
    q_aero_root = L_total / (2.0 * s * shape_i)
    # Погонная масса крыла в корне (та же форма распределения)
    q_mass_root = (mass_wing * G0 * n_load) / (2.0 * s * shape_i)
    q_root = q_aero_root - q_mass_root

    Q = q_root * 2.0 * s * shape_i
    M = q_root * 2.0 * s * s * shape_m

    # Аналитическая проверка для эллипса без разгрузки
    M_analytic = (4.0 / (3.0 * math.pi)) * L_total * s if \
        str(dist).lower().startswith("ell") else float("nan")

    return {"Q": float(Q), "M": float(M), "M_analytic": float(M_analytic),
            "Q_panel": Q / 2, "M_panel": M / 2,
            "M_panel_unloaded": L_total * s * shape_m / (2 * shape_i),
            "q_root": float(q_root), "half_span": s}


# ---------------------------------------------------------------------------
# 2. Напряжения в эквивалентном лонжероне
# ---------------------------------------------------------------------------

def spar_stresses(M_root: float, Q_root: float, chord_root: float,
                  t_ratio: float = 0.12, web_thickness: float = 0.005,
                  cap_area: Optional[float] = None) -> Dict[str, float]:
    """Напряжения в лонжероне-коробке.

    ``cap_area`` — площадь одной полки, м². Если не задана, берётся
    требуемая по моменту (см. :func:`cap_area_required`).
    """
    c = max(float(chord_root), 1e-6)
    h = max(t_ratio * c, 1e-4)
    if cap_area is None:
        cap_area = cap_area_required(M_root, h)
    cap_area = max(float(cap_area), 1e-9)

    sigma = abs(M_root) / (h * cap_area)          # Н/м²
    web_area = h * max(web_thickness, 1e-6)
    tau = abs(Q_root) / max(web_area, 1e-9)
    return {"sigma": float(sigma), "tau": float(tau),
            "cap_area": float(cap_area), "spar_height": float(h)}


def cap_area_required(M_root: float, spar_height: float,
                      sigma_allow: float = SIGMA_ALLOW_ALUMINUM) -> float:
    """Требуемая площадь одной полки лонжерона (пара полок = силовая пара)."""
    h = max(float(spar_height), 1e-6)
    return abs(float(M_root)) / (h * max(sigma_allow, 1.0))


def wing_structural_mass(cap_area: float, span: float, chord_root: float,
                         t_ratio: float = 0.12,
                         web_thickness: float = 0.005,
                         rib_factor: float = 1.35) -> float:
    """Оценка массы силовой конструкции крыла, кг.

    Полки лонжерона (2 шт., с учётом схода на нет — 0.6 от корневой
    площади в среднем) + стенка + обшивка/нервюры через ``rib_factor``.
    """
    s = max(float(span), 1e-6) / 2.0
    h = max(t_ratio * max(chord_root, 1e-6), 1e-4)
    m_caps = 2.0 * cap_area * 0.6 * s * RHO_ALUMINUM
    m_web = h * max(web_thickness, 1e-6) * s * RHO_ALUMINUM
    m_skin = 0.02 * chord_root * 0.0015 * s * 2.0 * RHO_ALUMINUM
    return float(2 * (m_caps + m_web + m_skin) * rib_factor)


# ---------------------------------------------------------------------------
# 4. V-n диаграмма (манёвр + порыв)
# ---------------------------------------------------------------------------

def vn_diagram(mass_kg: float, s_ref: float, cl_max: float,
               cl_alpha_per_rad: float, v_cruise: float, v_dive: float,
               n_limit: float = 3.8, n_min: Optional[float] = None,
               rho: float = 1.225, gust_u: float = 15.0,
               cl_neg: Optional[float] = None,
               v_stall: Optional[float] = None,
               mean_chord: Optional[float] = None) -> Dict[str, object]:
    """Огибающая перегрузок: манёвр + прямой симметричный порыв.

    Манёвренная часть: параболы срыва ``n = ρ·V²·S·CL_max/(2·W)``
    (положительная) и зеркальная на ``cl_neg`` (отрицательная),
    ограниченные ``n_limit`` и ``n_min`` (по умолчанию −0.4·n_limit,
    нормальная категория FAR-23).

    Оценка порыва относительно горизонтального полёта (1 g)::

        Δn = K_g · ρ·V·U·CL_α / (2·W/S)

    с коэффициентом ослабления ``K_g = 0.88·μ/(5.3+μ)``,
    ``μ = 2·(W/S)/(ρ·c̄·CL_α·g)`` — если задана средняя хорда
    ``mean_chord``; без неё K_g = 1 (в запас, помечается в отчёте).
    ``gust_u`` — градиент порыва, м/с (15.0 ≈ 49 fps, реванш-порыв).

    Возвращает кривые для отрисовки и ключевые скорости/перегрузки.
    """
    if not all(math.isfinite(x) and x > 0 for x in
               (mass_kg, s_ref, cl_max, cl_alpha_per_rad, rho, v_cruise, v_dive, n_limit)):
        raise ValueError("Для V-n требуются конечные положительные параметры.")
    if not math.isfinite(gust_u) or gust_u < 0 or n_limit < 1:
        raise ValueError("Проверьте скорость порыва и предельную перегрузку.")
    if v_dive < v_cruise:
        raise ValueError("Vd < Vc. Проверьте скорости пикирования и крейсерского полёта.")
    W = mass_kg * G0
    S = s_ref
    ws = W / S
    cl_pos = cl_max
    cl_negv = abs(cl_neg) if cl_neg else 0.5 * cl_pos
    n_lim = n_limit
    n_min_v = float(n_min) if n_min is not None else -0.4 * n_lim
    cl_a = cl_alpha_per_rad

    k_g = 1.0
    if mean_chord and float(mean_chord) > 1e-6:
        mu_g = 2.0 * ws / (rho * float(mean_chord) * cl_a * G0)
        k_g = 0.88 * mu_g / (5.3 + mu_g)

    v_s = (math.sqrt(2.0 * ws / (rho * cl_pos))
           if v_stall is None else float(v_stall))
    v_a = v_s * math.sqrt(n_lim)
    v_c, v_d = v_cruise, v_dive

    def _n_stall_pos(v):
        return min(n_lim, rho * v * v * S * cl_pos / (2.0 * W))

    def _n_stall_neg(v):
        return max(n_min_v, -rho * v * v * S * cl_negv / (2.0 * W))

    def _dn_gust(v):
        return k_g * rho * v * gust_u * cl_a / (2.0 * ws)

    # Кривые: [ (метка, [(V, n), ...]), ... ]
    curves = []
    pts = [(0.0, 0.0)]
    n_pts = 40
    for i in range(1, n_pts + 1):
        v = min(v_a, v_d) * i / n_pts
        pts.append((v, _n_stall_pos(v)))
    curves.append(("срыв+манёвр (верх)", pts))
    pts = [(0.0, 0.0)]
    v_neg_lim = v_s * math.sqrt(abs(n_min_v) / cl_negv * cl_pos) \
        if cl_negv > 1e-9 else v_a
    v_neg_lim = max(min(v_neg_lim, v_d), 1e-3)
    for i in range(1, n_pts + 1):
        v = v_neg_lim * i / n_pts
        pts.append((v, _n_stall_neg(v)))
    curves.append(("срыв (низ)", pts))
    curves.append(("ограничение", [
        (min(v_a, v_d), _n_stall_pos(v_d)), (v_d, _n_stall_pos(v_d)),
        (v_d, _n_stall_neg(v_d)), (v_neg_lim, _n_stall_neg(v_d))]))
    # Порыв задаётся относительно 1 g, а не манёвренной границы.
    gust_pts = []
    for v, tag in ((v_c, "Vc"), (v_d, "Vd")):
        dn = _dn_gust(v)
        gust_pts.append({"v": v, "tag": tag, "n_pos": 1 + dn, "n_neg": 1 - dn})
    for key in ("n_pos", "n_neg"):
        curves.append(("порывы", [(0., 1.)] + [(g["v"], g[key]) for g in gust_pts]))

    return {
        "v_stall": v_s, "v_a": v_a, "v_cruise": v_c, "v_dive": v_d,
        "n_limit": n_lim, "n_min": n_min_v, "W_S": ws,
        "gust_u": gust_u, "curves": curves, "gust_points": gust_pts,
        "k_g": k_g,
        "rho": rho, "mass": float(mass_kg), "s_ref": S,
        "cl_max": cl_pos, "cl_alpha": cl_a,
    }


# ---------------------------------------------------------------------------
# 5. Оценка целиком
# ---------------------------------------------------------------------------

def structural_assessment(span: float, chord_root: float,
                          mass_aircraft: float, mass_wing: float,
                          n_limit: float = 2.5,
                          dist: str = "elliptic",
                          t_ratio: float = 0.12,
                          web_thickness: float = 0.005,
                          sigma_allow: float = SIGMA_ALLOW_ALUMINUM,
                          tau_allow: float = TAU_ALLOW_ALUMINUM,
                          safety_factor: float = SAFETY_FACTOR_DEFAULT,
                          cap_area: Optional[float] = None) -> Dict[str, object]:
    """Полная оценочная проверка прочности крыла.

    Возвращает словарь с усилиями, напряжениями, массой, запасами и
    вердиктом. Нагрузка — симметричный доворот с перегрузкой ``n_limit``.
    """
    if not all(math.isfinite(v) and v > 0 for v in (
            span, chord_root, mass_aircraft, n_limit, t_ratio, web_thickness,
            sigma_allow, tau_allow, safety_factor)) or (
            cap_area is not None and (not math.isfinite(cap_area) or cap_area <= 0)):
        raise ValueError("Проверьте размеры, массу, перегрузку и допускаемые напряжения.")
    if not 0 <= mass_wing < mass_aircraft:
        raise ValueError("Масса крыла должна быть неотрицательной и меньше полной массы ЛА.")
    L_total = float(n_limit) * float(mass_aircraft) * G0
    forces = root_forces(L_total, span, mass_wing=mass_wing, dist=dist,
                         n_load=float(n_limit))
    st = spar_stresses(forces["M_panel"], forces["Q_panel"], chord_root,
                       t_ratio=t_ratio, web_thickness=web_thickness,
                       cap_area=cap_area)
    mass = wing_structural_mass(st["cap_area"], span, chord_root,
                                t_ratio=t_ratio, web_thickness=web_thickness)

    # Прогиб конца крыла на той же расчётной перегрузке: связь с
    # жёсткостью (и косвенно с флаттером — мягкое крыло раньше
    # флаттерует). EI эквивалентного лонжерона.
    EI = E_ALUMINUM * (2.0 * st["cap_area"]) * (st["spar_height"] / 2.0) ** 2
    defl = tip_deflection(L_total, span, EI, dist=dist,
                          mass_wing=mass_wing, n_load=float(n_limit))
    defl_ratio = defl / max(span / 2.0, 1e-9)

    ms_sigma = (sigma_allow / safety_factor) / max(st["sigma"], 1e-9) - 1.0
    ms_tau = (tau_allow / safety_factor) / max(st["tau"], 1e-9) - 1.0
    ok = bool(ms_sigma >= 0.0 and ms_tau >= 0.0)

    return {
        "L_total": L_total,
        "span": span, "chord_root": chord_root,
        "mass_aircraft": mass_aircraft, "mass_wing": mass_wing,
        "Q_root": forces["Q_panel"], "M_root": forces["M_panel"],
        "Q_total": forces["Q"], "M_total": forces["M"],
        "M_analytic": forces["M_analytic"] / 2,
        "M_unloaded": forces["M_panel_unloaded"], "distribution": dist,
        "sigma": st["sigma"],
        "tau": st["tau"],
        "cap_area": st["cap_area"],
        "spar_height": st["spar_height"],
        "mass_estimate": mass,
        "MS_sigma": ms_sigma,
        "MS_tau": ms_tau,
        "safety_factor": safety_factor,
        "n_limit": n_limit,
        "EI": float(EI),
        "tip_deflection": float(defl),
        "tip_deflection_ratio": float(defl_ratio),
        "ok": ok,
        "verdict": ("Условия по σ и τ выполнены для эквивалентного сечения" if ok else
                    "НЕ ОБЕСПЕЧЕНА: увеличьте полки лонжерона "
                    "или высоту сечения"),
    }


def format_report(res: Dict[str, object]) -> str:
    """Человекочитаемый отчёт по прочности."""
    def _fmt(v, unit="", nd=2):
        return "—" if v is None else f"{float(v):.{nd}f} {unit}".strip()

    return "\n".join([
        "ПРОЧНОСТЬ КРЫЛА (оценка)",
        "=" * 44,
        f"Перегрузка расчётная : {_fmt(res.get('n_limit'), 'g', 2)}",
        f"Масса ЛА / крыла    : {_fmt(res.get('mass_aircraft'), 'кг')} / {_fmt(res.get('mass_wing'), 'кг')}",
        *([res["source"]] if res.get("source") else []),
        "Q и M в корне одной консоли с разгрузкой массой крыла.",
        f"Размах / хорда корня: {_fmt(res.get('span'), 'м', 3)} / {_fmt(res.get('chord_root'), 'м', 3)}",
        f"Распределение       : {res.get('distribution', '—')}",
        f"Сила на всё крыло    : {_fmt(res.get('L_total'), 'Н', 0)}",
        f"Перерезывающая Q     : {_fmt(res.get('Q_root'), 'Н', 0)}",
        f"Момент в корне M     : {_fmt(res.get('M_root'), 'Н·м', 0)}",
        *([f"Эллипс без разгрузки: {_fmt(res['M_analytic'], 'Н·м', 0)}"]
          if res.get("M_analytic") is not None and math.isfinite(res["M_analytic"]) else []),
        *([f"Без разгрузки       : {_fmt(res['M_unloaded'], 'Н·м', 0)}"]
          if not math.isfinite(res.get("M_analytic", math.nan)) and "M_unloaded" in res else []),
        f"Высота лонжерона     : {_fmt(res.get('spar_height'), 'м', 4)}",
        f"Площадь полки        : {_fmt(res.get('cap_area') * 1e4, 'см²', 2)}",
        f"σ изгиба             : {_fmt(res.get('sigma') / 1e6, 'МПа', 1)}",
        f"τ сдвига             : {_fmt(res.get('tau') / 1e6, 'МПа', 1)}",
        f"Масса двух консолей  : {_fmt(res.get('mass_estimate'), 'кг', 1)}",
        f"Запас по σ           : {_fmt(res.get('MS_sigma'), '', 2)}",
        f"Запас по τ           : {_fmt(res.get('MS_tau'), '', 2)}",
        f"Прогиб конца крыла   : {_fmt(res.get('tip_deflection'), 'м', 3)}"
        f"  ({_fmt(res.get('tip_deflection_ratio'), '', 3)} полуразмаха)",
        f"Вердикт              : {res.get('verdict')}",
    ])

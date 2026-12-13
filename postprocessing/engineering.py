"""Расчётные планы и оценки по дискретной поляре. Единицы СИ."""
from itertools import product
from math import atan, degrees, cos, sin, sqrt, log, isfinite
import numpy as np
from .polar import build_polar, integrated_characteristics


def condition(row):
    return tuple(row.get(k) for k in ("speed", "altitude", "beta"))


def label(key):
    v, h, b = key
    if v is None:
        return "Без режима"
    return f"{v:g} м/с · {h:g} м · β {b:g}°"


def axis(spec):
    """Одно значение, список через пробел или от:до:шаг."""
    spec = spec.replace(",", ".")
    if ":" not in spec:
        return list(map(float, spec.split()))
    a, b, step = map(float, spec.split(":"))
    if not all(map(isfinite, (a, b, step))) or step <= 0 or a > b or (b-a)/step >= 5000:
        raise ValueError("Нужен возрастающий диапазон с положительным шагом до 5000 точек")
    return [round(a+i*step, 9) for i in range(int((b-a)/step+1e-9)+1)]


def plan(rows):
    points = []
    for row in rows:
        v, h, a, b = map(float, row)
        if not (0 < v and isfinite(v) and 0 <= h <= 11000 and
                -90 <= a <= 90 and -90 <= b <= 90):
            raise ValueError("Проверьте V > 0, высоту 0…11000 м и углы ±90°")
        if len(points) >= 5000:
            raise ValueError("Разделите план на серии до 5000 точек")
        points.append(dict(speed=v, altitude=h, aoa=a, beta=b))
    if not points:
        raise ValueError("План пуст")
    return points


def grid(specs):
    return plan(product(*(axis(s) for s in specs)))


def refine(rows, step):
    p = build_polar(rows)
    x, y = p["aoa"], p["cl"]
    if len(x) < 3 or step <= 0:
        raise ValueError("Нужно минимум три точки и положительный шаг")
    i = int(y.argmax())
    if i == 0 or i == len(x)-1:
        raise ValueError("Максимум на краю диапазона. Сначала расширьте диапазон α")
    return axis(f"{x[i-1]}:{x[i+1]}:{step}")


def target_angles(p, target):
    """Все пересечения ломаной с заданным Cl, без экстраполяции."""
    x, y = p["aoa"], p["cl"]
    hits = set(x[y == target])
    for a, b, u, v in zip(x, x[1:], y, y[1:]):
        if (u-target)*(v-target) < 0 and a != b:
            hits.add(a+(target-u)*(b-a)/(v-u))
    return sorted(hits)


def performance(rows, mass, area, rho, power, efficiency, energy, height):
    """Постоянные КПД и мощность, штиль, квазистационарная поляра."""
    if min(mass, area, rho, efficiency) <= 0 or efficiency > 1 or min(power, energy, height) < 0:
        raise ValueError("Проверьте массу, площадь, плотность, энергию и КПД")
    weight = mass * 9.80665
    p = build_polar(rows)
    result = []
    for a, cl, cd in zip(p["aoa"], p["cl"], p["cd"]):
        if cl <= 0:
            continue
        k = cl/cd
        speed = sqrt(2*weight/(rho*area*cl))
        drag = weight/k
        required = drag*speed
        gamma = atan(1/k)
        glide = speed*sqrt(cos(gamma))
        hours = energy*efficiency/required if required <= power*efficiency else None
        result.append(dict(aoa=a, cl=cl, cd=cd, k=k, speed=speed, drag=drag,
                           required=required, available=power*efficiency,
                           climb=(power*efficiency-required)/weight,
                           glide=glide, angle=degrees(gamma), sink=glide*sin(gamma),
                           distance=height*k, hours=hours,
                           km=None if hours is None else speed*hours*3.6))
    if not result:
        raise ValueError("Нет пригодных точек с положительными Cl и Cd")
    return sorted(result, key=lambda x: x["speed"])


def stability(rows):
    """Продольная производная на выбранном диапазоне и боковые при общем α."""
    p = build_polar(rows)
    out = []
    for x, y, title in (("aoa", "cm", "dCm/dα, 1/°"), ("cl", "cm", "dCm/dCl")):
        mask = np.isfinite(p[y])
        if mask.sum() >= 3 and np.ptp(p[x][mask]) > 0:
            slope = np.polyfit(p[x][mask], p[y][mask], 1)[0]
            out.append(f"{title} = {slope:.5g}")
    return out


def lateral(rows):
    groups = {}
    for r in rows:
        if not r.get("error") and r.get("converged") is not False and r.get("beta") is not None:
            groups.setdefault((r["speed"], r["altitude"], r["aoa"]), []).append(r)
    out = []
    for (v, h, a), group in groups.items():
        terms = []
        for field in ("csf", "cmx", "cmz"):
            pairs = [(r["beta"], r[field]) for r in group if r.get(field) is not None]
            if len(set(b for b, _ in pairs)) >= 3:
                slope = np.polyfit(*zip(*pairs), 1)[0]
                terms.append(f"d{field.upper()}/dβ = {slope:.5g}")
        if terms:
            out.append(f"V={v:g}, H={h:g}, α={a:g}° · " + ", ".join(terms) + " (1/°)")
    return out


def gci(counts, values):
    """Три геометрически подобных 3D-сетки от грубой к точной."""
    n0, n1, n2 = counts
    a, b, c = values
    if not all(map(isfinite, (*counts, *values))) or not 0 < n0 < n1 < n2 or c == 0:
        raise ValueError("Нужны возрастающие числа ячеек и ненулевой итог")
    r, s = (n1/n0)**(1/3), (n2/n1)**(1/3)
    if min(r, s) < 1.3 or abs(r/s-1) > 0.01:
        raise ValueError("Нужны близкие коэффициенты сгущения (±1%), оба ≥ 1,3")
    if (b-a)*(c-b) <= 0 or abs(c-b) >= abs(b-a):
        raise ValueError("Монотонная сходимость не подтверждена")
    order = log(abs((b-a)/(c-b)))/log(s)
    return order, 125*abs((c-b)/c)/(s**order-1)


def quality(r):
    if r.get("error") or r.get("converged") is False:
        return "Ошибка / нет сходимости"
    if not all(isfinite(r[k]) for k in ("aoa", "cl", "cd")) or r["cd"] <= 0:
        return "Проверьте коэффициенты"
    if r.get("edited"):
        return "Ручная правка"
    rms = r.get("rms")
    terms = [f"log RMS {rms:.2f}" if rms is not None else "Нет RMS"]
    for field in ("cl", "cd", "cm"):
        val = r.get("spread", {}).get(field)
        if val is not None:
            terms.append(f"Δ{field} {val:.2g}")
    if len(terms) == 1:
        terms.append("Недостаточно истории")
    return " · ".join(terms)


def summary(rows, ar):
    p = build_polar(rows)
    ch = integrated_characteristics(p, ar)
    if not ch["n_points"]:
        raise ValueError("Нет корректных точек")
    return [ch["cl_max"], min(p["cd"]), ch["k_max"], ch["aoa_best_k"]]


def speed_curves(rows):
    """Единственный переменный параметр каждой линии — скорость."""
    series = {}
    for r in rows:
        if (r.get("speed") and not r.get("error") and r.get("converged") is not False
                and r.get("cd", 0) > 0):
            key = (r["altitude"], r["aoa"], r["beta"])
            series.setdefault(key, []).append((r["speed"], r["cl"]/r["cd"]))
    return {f"H={h:g} м · α={a:g}° · β={b:g}°": sorted(points)
            for (h, a, b), points in series.items() if len(set(p[0] for p in points)) >= 2}

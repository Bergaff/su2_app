from dataclasses import dataclass


@dataclass
class FlightPoint:
    """Расчётная (полётная) точка многоточечной оптимизации.

    ``target_cl`` / ``target_k`` — цели фазы полёта («на крейсере хочу
    K ≥ 20, на посадке CL ≥ 1.2»): None — использовать глобальные цели
    из диалога оптимизации. В score цели входят ПОСТРОЧНО: отклонение
    CL точки от её цели штрафуется отдельно, поэтому крейсерская точка
    не «перетягивает» посадочную.
    """
    name: str = "Крейсер"
    aoa: float = 3.0
    weight: float = 1.0
    mach: float = 0.0
    altitude: float = 0.0
    target_cl: object = None          # float или None (глобальная)
    target_k: object = None           # float или None (глобальная)
    speed_m_s: object = None          # None -> общая скорость проекта
    altitude_m: object = None         # None -> общая высота проекта
    mass_kg: object = None            # None -> только указанная CL-цель
    flap_angle: object = None         # None -> угол текущего крыла
    flap_slide: object = None         # None -> сдвиг текущего крыла
    flap_kind: object = None          # None -> тип текущего крыла

    def to_dict(self):
        return dict(name=self.name, aoa=self.aoa, weight=self.weight,
                    mach=self.mach, altitude=self.altitude,
                    target_cl=self.target_cl, target_k=self.target_k,
                    speed_m_s=self.speed_m_s, altitude_m=self.altitude_m,
                    mass_kg=self.mass_kg, flap_angle=self.flap_angle,
                    flap_slide=self.flap_slide, flap_kind=self.flap_kind)

    @staticmethod
    def from_dict(d):
        known = {"name", "aoa", "weight", "mach", "altitude",
                 "target_cl", "target_k", "speed_m_s", "altitude_m",
                 "mass_kg", "flap_angle", "flap_slide", "flap_kind"}
        return FlightPoint(**{k: v for k, v in d.items() if k in known})


# --- совместимые имена прежнего API ---
OptimizationPoint = FlightPoint


def phase_params(per_point):
    """CL/K по фазам полёта из построчных результатов.

    Точки опознаются по имени: «Посадка…»/«landing» → ``cl_landing``/
    ``k_landing``, «Крейсер…»/«cruise» → ``cl_cruise``/``k_cruise``.
    Эти ключи позволяют правилам-целям проверять посадочный Cl отдельно
    от крейсерского (одного общего ``cl`` на все фазы недостаточно).
    """
    out = {}
    for pp in per_point or []:
        name = str(pp.get("name", "")).lower()
        if not pp.get("ok"):
            continue
        if "посад" in name or "landing" in name:
            out.setdefault("cl_landing", pp.get("cl"))
            out.setdefault("k_landing", pp.get("k"))
        if "крейс" in name or "cruise" in name:
            out.setdefault("cl_cruise", pp.get("cl"))
            out.setdefault("k_cruise", pp.get("k"))
    return out


def standard_cruise_points():
    return [FlightPoint("Крейсер", 3.0, 1.0)]


def takeoff_landing_points():
    return [FlightPoint("Взлёт", 8.0, 0.7), FlightPoint("Посадка", 10.0, 0.3)]


def high_speed_points():
    return [FlightPoint("Скоростной", 0.0, 1.0)]


PRESETS = {
    "Крейсерский режим": standard_cruise_points,
    "Взлёт/посадка": takeoff_landing_points,
    "Скоростной режим": high_speed_points,
}


def optimize_multipoint(points, evaluate_fn, param_bounds: dict, n_iter=10,
                        rule_set=None, log_fn=None):
    """Простой случайный поиск по средневзвешенной целевой функции точек."""
    import numpy as np
    names = list(param_bounds.keys())
    bounds = np.array([param_bounds[n] for n in names], dtype=float)
    best, best_cost = None, np.inf
    for it in range(n_iter):
        vec = bounds[:, 0] + (bounds[:, 1] - bounds[:, 0]) * np.random.rand(len(names))
        params = dict(zip(names, vec))
        penalty = 0.0
        if rule_set is not None:
            penalty = rule_set.check_all(params)["penalty"]
        total = wsum = 0.0
        for p in points:
            CL, CD = evaluate_fn(params, p)
            w = getattr(p, "weight", 1.0)
            total += w * (-CL / max(CD, 1e-9))
            wsum += w
        cost = total / max(wsum, 1e-9) + penalty
        if log_fn:
            log_fn(f"Итерация {it + 1}/{n_iter}: стоимость {cost:.4f}")
        if cost < best_cost:
            best_cost, best = cost, dict(params)
    return best, best_cost

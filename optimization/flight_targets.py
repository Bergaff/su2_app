"""Физические цели каждой полётной точки: независимая атмосфера и нагрузка."""
from config.flight_conditions import FlightConditions


def point_physics(base, point):
    speed = getattr(point, 'speed_m_s', None)
    altitude = getattr(point, 'altitude_m', None)
    if speed is None and altitude is None:
        return dict(base)
    v = float(speed if speed is not None else base['speed'])
    h = float(altitude if altitude is not None else base.get('altitude', 0))
    if not 1 <= v <= 500 or not 0 <= h <= 11000:
        raise ValueError('Скорость 1..500 м/с, высота 0..11000 м')
    return FlightConditions(speed_m_s=v, altitude_m=h).to_physics_dict()


def required_cl(mass_kg, physics, wing_area):
    """CL для горизонтального полёта при L=mg и заданной площади, без перегрузки."""
    if float(mass_kg) <= 0 or float(wing_area) <= 0:
        raise ValueError('Масса и площадь должны быть положительными')
    q = .5 * float(physics['rho']) * float(physics['speed'])**2
    if q <= 0:
        raise ValueError('Нулевой скоростной напор')
    return float(mass_kg)*9.80665/(q*float(wing_area))

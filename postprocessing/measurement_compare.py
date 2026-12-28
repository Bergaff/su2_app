"""Сопоставление аэродинамических измерений с результатами SU2.

Никакой интерполяции или выдачи сертификата точности: сравниваются только
одинаковые условия и помечается всё, что не удалось подтвердить.
"""
from __future__ import annotations

import csv
import io
import math
import statistics

COEFFICIENTS = ("cl", "cd", "cm")
MAX_ROWS = 500


def _number(row, key, *, required=False, positive=False):
    value = row.get(key)
    if value is None or value == "":
        if required:
            raise ValueError(f"Требуется поле {key}")
        return None
    if isinstance(value, bool):
        raise ValueError(f"{key}: ожидалось число")
    try:
        number = float(str(value).strip().replace(",", "."))
    except (ValueError, TypeError):
        raise ValueError(f"{key}: ожидалось число") from None
    if not math.isfinite(number) or (positive and number <= 0):
        raise ValueError(f"{key}: недопустимое значение")
    return number


def parse_measurements_csv(text):
    """Ожидаются заголовки aoa, speed_kmh или speed_m_s, cl/cd/cm.

    Дополнительно: altitude_m, flap_angle, uncertainty_cl/cd/cm,
    source, geometry_ref. Пустые поля коэффициента допустимы.
    """
    if not isinstance(text, str) or len(text) > 250_000:
        raise ValueError("Ожидается CSV текст до 250 КБ")
    text = text.lstrip("\ufeff")
    first = text.splitlines()[0] if text.splitlines() else ""
    delim = "\t" if "\t" in first else (";" if first.count(";") > first.count(",") else ",")
    reader = csv.DictReader(io.StringIO(text), delimiter=delim)
    if not reader.fieldnames or len(reader.fieldnames) != len(set(reader.fieldnames)):
        raise ValueError("CSV: нет заголовка или дублируются имена столбцов")
    if None in reader.fieldnames or not {"aoa"}.issubset(reader.fieldnames):
        raise ValueError("CSV: нужен столбец aoa (градусы)")
    if not ({"speed_kmh", "speed_m_s"} & set(reader.fieldnames)):
        raise ValueError("CSV: нужна скорость speed_kmh или speed_m_s")
    rows = list(reader)
    if not 1 <= len(rows) <= MAX_ROWS:
        raise ValueError("CSV: от 1 до 500 строк")
    if any(None in row for row in rows):
        raise ValueError("CSV: в строке больше полей, чем в заголовке")
    return rows


def _normalized(row, *, measured):
    if not isinstance(row, dict):
        raise ValueError("Каждая точка должна быть объектом")
    aoa = _number(row, "aoa", required=True)
    v1 = _number(row, "speed_kmh", positive=True)
    v2 = _number(row, "speed_m_s", positive=True)
    if v1 is not None and v2 is not None:
        raise ValueError("Скорость задайте только в одних единицах")
    v = v1 / 3.6 if v1 is not None else v2
    if v is None and not measured:
        v = _number(row, "speed", positive=True)
    if measured and v is None:
        raise ValueError("Для опыта нужна speed_kmh или speed_m_s")
    coefficients = {key: _number(row, key) for key in COEFFICIENTS}
    if measured and all(value is None for value in coefficients.values()):
        raise ValueError("Нужен хотя бы один из cl, cd, cm")
    if coefficients["cd"] is not None and coefficients["cd"] <= 0:
        raise ValueError("cd должен быть положительным")
    uncertainties = {key: _number(row, "uncertainty_" + key)
                     for key in COEFFICIENTS}
    if any(value is not None and value <= 0 for value in uncertainties.values()):
        raise ValueError("Неопределённость должна быть > 0")
    altitude = _number(row, "altitude_m")
    if altitude is None and not measured:
        altitude = _number(row, "altitude")
    flap = _number(row, "flap_angle")
    status = row.get("converged")
    if isinstance(status, str):
        status = status.strip().lower() not in ("false", "no", "0", "нет")
    return {"aoa": aoa, "speed_m_s": v, "altitude_m": altitude,
            "flap_angle": flap, "coefficients": coefficients,
            "uncertainties": uncertainties, "converged": status is True,
            "edited": bool(row.get("edited")),
            "source": str(row.get("source") or ""),
            "geometry_ref": str(row.get("geometry_ref") or "")}


def compare_measurements(measured_rows, calculated_rows, *,
                         aoa_tolerance=0.1, speed_tolerance=0.5,
                         altitude_tolerance=25.0, flap_tolerance=0.1):
    """Возвращает пары и статистику только по совпавшим сошедшимся точкам.

    Неполные метаданные расчёта не заменяются текущими условиями UI:
    иначе старый результат можно ошибочно принять за тот же режим.
    """
    if (not isinstance(measured_rows, list) or not 1 <= len(measured_rows) <= MAX_ROWS
            or not isinstance(calculated_rows, list)):
        raise ValueError("Нужны списки измерений (1..500) и расчётов")
    tolerances = (aoa_tolerance, speed_tolerance, altitude_tolerance, flap_tolerance)
    if any(not isinstance(x, (int, float)) or not 0 <= x <= lim
           for x, lim in zip(tolerances, (1, 10, 500, 10))):
        raise ValueError("Недопустимые допуски совпадения условий")
    exp = [_normalized(row, measured=True) for row in measured_rows]
    calc = [_normalized(row, measured=False) for row in calculated_rows
            if isinstance(row, dict) and not row.get("error")]
    matched = []
    deltas = {k: [] for k in COEFFICIENTS}
    flags = []
    for index, obs in enumerate(exp):
        possible = []
        incomplete = False
        for model in calc:
            if abs(model["aoa"] - obs["aoa"]) > aoa_tolerance:
                continue
            if model["speed_m_s"] is None:
                incomplete = True
                continue
            if abs(model["speed_m_s"] - obs["speed_m_s"]) > speed_tolerance:
                continue
            if obs["altitude_m"] is not None:
                if model["altitude_m"] is None:
                    incomplete = True
                    continue
                if abs(model["altitude_m"] - obs["altitude_m"]) > altitude_tolerance:
                    continue
            if obs["flap_angle"] is not None:
                if model["flap_angle"] is None:
                    incomplete = True
                    continue
                if abs(model["flap_angle"] - obs["flap_angle"]) > flap_tolerance:
                    continue
            elif model["flap_angle"] is not None:
                # Не считать измерение с неизвестным положением закрылка
                # точкой при известной (даже нулевой) механизации модели.
                incomplete = True
                continue
            if obs["geometry_ref"]:
                if not model["geometry_ref"]:
                    incomplete = True
                    continue
                if obs["geometry_ref"] != model["geometry_ref"]:
                    continue
            possible.append(model)
        row = {"index": index, "aoa": obs["aoa"],
               "speed_m_s": obs["speed_m_s"], "source": obs["source"]}
        if len(possible) != 1:
            row["status"] = ("ambiguous" if len(possible) > 1 else
                             "missing_metadata" if incomplete else "unmatched")
            matched.append(row)
            continue
        model = possible[0]
        row["status"] = ("review" if not model["converged"] or model["edited"]
                          else "matched")
        if not obs["geometry_ref"] or not model["geometry_ref"]:
            flags.append("Геометрия опыта и расчёта не подтверждена одинаковым идентификатором.")
        if obs["altitude_m"] is None:
            flags.append("В опыте не указана высота: полное совпадение режима не подтверждено.")
        if obs["flap_angle"] is None:
            flags.append("В опыте не указан угол закрылка: конфигурация механизации не подтверждена.")
        if not model["converged"]:
            flags.append("Расчёт без подтверждённой сходимости исключён из статистики.")
        if model["edited"]:
            flags.append("Результат правился вручную; исключён из статистики.")
        row["differences"] = {}
        for key in COEFFICIENTS:
            observed, predicted = obs["coefficients"][key], model["coefficients"][key]
            if observed is None or predicted is None:
                continue
            diff = predicted - observed
            uncertainty = obs["uncertainties"][key]
            row["differences"][key] = {
                "measured": observed, "calculated": predicted,
                "delta": diff, "uncertainty": uncertainty,
                "outside_uncertainty": (abs(diff) > uncertainty
                                         if uncertainty is not None else None)}
            if row["status"] == "matched":
                deltas[key].append(diff)
        matched.append(row)
    summary = {}
    for key, values in deltas.items():
        if values:
            summary[key] = {"n": len(values), "bias": statistics.mean(values),
                            "rmse": math.sqrt(statistics.mean(x*x for x in values)),
                            "max_abs_delta": max(abs(x) for x in values)}
    return {"points": matched, "summary": summary,
            "matched_converged": sum(x["status"] == "matched" for x in matched),
            "flags": sorted(set(flags)),
            "verdict": "Сравнение, не валидация CFD: проверьте одинаковую геометрию, условия, неопределённость опыта и сеточную сходимость."}

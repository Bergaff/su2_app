"""Поля из VTU. Геометрия и скорости в системе координат SU2."""
import numpy as np
import pyvista as pv


def section(mesh, normal, coordinate):
    origin = list(mesh.center)
    origin["xyz".index(normal)] = coordinate
    result = mesh.slice(normal=normal, origin=origin)
    if not result.n_points:
        raise ValueError("Сечение вне расчётной области")
    return result


def near(mesh, xyz):
    idx = mesh.find_closest_point(xyz)
    point = mesh.points[idx]
    values = [f"Узел {idx} · XYZ {np.array2string(point, precision=5)}"]
    for field in mesh.point_data:
        value = np.asarray(mesh.point_data[field][idx])
        values.append(f"{field} = {np.array2string(value, precision=6)}")
    return "\n".join(values)


def velocity_scene(volume, surface, mode, normal, coordinate):
    if mode == "Сечение":
        return section(volume, normal, coordinate)
    if "Velocity" not in volume.point_data:
        raise ValueError("В объёме отсутствует векторное поле Velocity")
    if mode == "Обратное течение":
        volume.point_data["Ux"] = volume.point_data["Velocity"][:, 0]
        return volume.threshold(0, scalars="Ux", invert=True, preference="point", all_scalars=True)
    if mode == "Вихри Q > 0":
        if "Q-criterion" not in volume.point_data:
            volume.point_data["Q-criterion"] = volume.compute_derivative(
                scalars="Velocity", gradient=False, qcriterion="Q-criterion", faster=True)["Q-criterion"]
        return volume.threshold(0, scalars="Q-criterion", preference="point", all_scalars=True)
    bounds = np.array(surface.bounds).reshape(3, 2)
    span = np.ptp(bounds, axis=1)
    y, z = np.meshgrid(np.linspace(*bounds[1], 13), np.linspace(*bounds[2], 7))
    x = max(volume.bounds[0]+volume.length*.001, bounds[0, 0]-.25*span[0])
    seeds = pv.PolyData(np.column_stack([np.full(y.size, x), y.ravel(), z.ravel()]))
    return volume.streamlines_from_source(seeds, vectors="Velocity", integration_direction="forward",
                                          max_steps=700, compute_vorticity=False)


def arrows(mesh):
    if "Velocity" not in mesh.point_data:
        raise ValueError("В сечении нет Velocity")
    count = min(mesh.n_points, 450)
    idx = np.linspace(0, mesh.n_points-1, count, dtype=int)
    seed = pv.PolyData(mesh.points[idx])
    seed["V"] = mesh.point_data["Velocity"][idx]
    vmax = np.max(np.linalg.norm(seed["V"], axis=1))
    return seed.glyph(orient="V", scale="V", factor=mesh.length*.025/max(vmax, 1e-10))


def chord(surface, y):
    cut = section(surface, "y", y)
    cp = next((name for name in ("Pressure_Coefficient", "Cp", "CP") if name in cut.point_data), None)
    if not cp:
        raise ValueError("На поверхности нет Cp")
    x = cut.points[:, 0]
    if np.ptp(x) <= 0:
        raise ValueError("Нулевая длина сечения")
    return (x-x.min())/np.ptp(x), cut[cp]


def flow_fields(mesh):
    """Derive scalars on the displayed mesh, after interpolation for cuts."""
    names = []
    native = set(mesh.array_names)
    for data in (mesh.point_data, mesh.cell_data):
        for name, candidates in {"Cp": ("Pressure_Coefficient", "CP"),
                                 "Cf": ("Skin_Friction_Coefficient", "Skin_Friction", "SkinFriction"),
                                 "y+": ("Y_Plus", "YPlus", "yPlus", "Yplus")}.items():
            source = next((k for k in candidates if k in data), None)
            if source and name not in native:
                raw = np.asarray(data[source])
                if name == "Cf" and raw.ndim == 2:
                    raw = np.linalg.norm(raw, axis=1)
                if raw.ndim == 1:
                    data[name] = raw
        if "Velocity" in data:
            v = np.asarray(data["Velocity"], dtype=float)
            if v.ndim == 2 and v.shape[1] == 3:
                for i, name in enumerate(("Ux", "Uy", "Uz")):
                    if name not in native:
                        data[name] = v[:, i]
                if "DynamicPressure" not in native and "Density" in data:
                    rho = np.asarray(data["Density"])
                    if rho.shape == (len(v),):
                        data["DynamicPressure"] = 0.5 * rho * np.einsum("ij,ij->i", v, v)
        for name, array in data.items():
            if (np.issubdtype(array.dtype, np.number) and
                    (array.ndim == 1 or array.shape[1:] == (3,)) and name not in names):
                names.append(name)
    return names


def point_scalar(mesh, name):
    """Use only nodal fields for pointwise comparison and contours."""
    if name not in mesh.point_data:
        raise ValueError(f"Нет узлового поля {name}")
    a = np.asarray(mesh.point_data[name], dtype=float)
    if a.shape == (mesh.n_points, 3):
        a = np.linalg.norm(a, axis=1)
    if a.shape != (mesh.n_points,) or not a.size or not np.isfinite(a).all():
        raise ValueError(f"Проверьте размер и конечность {name}")
    return a


def delta_cp(first, second):
    """B minus A on coincident, unambiguous nodes, independent of numbering."""
    def ordered(mesh):
        xyz = np.asarray(mesh.points)
        if not np.isfinite(xyz).all() or len(np.unique(xyz, axis=0)) != len(xyz):
            raise ValueError("Повторные или некорректные координаты узлов")
        return np.lexsort(xyz.T)
    ia, ib = ordered(first), ordered(second)
    if not np.array_equal(first.points[ia], second.points[ib]):
        raise ValueError("Для ΔCp нужны совпадающие узлы. Доступно сравнение рядом.")
    diff = np.empty(len(ia))
    diff[ia] = point_scalar(second, "Cp")[ib] - point_scalar(first, "Cp")[ia]
    return diff


def volume_view(volume, mode, axis, coordinate, level, reference):
    if mode == "Завихренность":
        if "Vorticity" not in volume.point_data:
            velocity = volume.point_data.get("Velocity")
            if velocity is None or velocity.shape != (volume.n_points, 3):
                raise ValueError("Нужен узловой вектор Velocity в объёме")
            volume.point_data["Vorticity"] = volume.compute_derivative(
                scalars="Velocity", gradient=False, vorticity="Vorticity",
                preference="point").point_data["Vorticity"]
        return section(volume, axis, coordinate), "Vorticity"
    if mode == "След по X":
        cut = section(volume, "x", coordinate)
        velocity = cut.point_data.get("Velocity")
        if velocity is None or velocity.shape != (cut.n_points, 3) or reference <= 0:
            raise ValueError("Проверьте Velocity и опорную скорость U∞ по X")
        cut["Ux deficit"] = reference - velocity[:, 0]
        return cut, "Ux deficit"
    name = "Pressure" if mode == "Изобара" else "Velocity"
    a = point_scalar(volume, name)
    if not a.min() < level < a.max():
        raise ValueError(f"Уровень должен быть внутри диапазона {a.min():.7g} … {a.max():.7g}")
    grid = volume.copy(deep=False)
    grid.point_data["IsoValue"] = a
    return grid.contour([level], scalars="IsoValue"), "IsoValue"


def span_distribution(y, force):
    """Average vertical load per strip from outboard force, preserving total."""
    dy = np.diff(y)
    if not np.all(dy > 0) or len(force) != len(y):
        raise ValueError("Проверьте станции крыла")
    return (y[1:]+y[:-1])/2, -np.diff(force)/dy


def result_note(path):
    """Report only evidence from the adjacent SU2 log, never infer from a VTU."""
    from pathlib import Path
    root = Path(path).parent
    try:
        with (root/"run.log").open("rb") as stream:
            stream.seek(0, 2)
            stream.seek(max(0,stream.tell()-65536))
            tail = stream.read().decode(errors="ignore")
        if "Maximum number of iterations reached" in tail and "before convergence" in tail:
            return "Лимит итераций до сходимости"
        if "Convergence criteria satisfied" in tail:
            return "По журналу достигнут критерий SU2"
    except OSError:
        pass
    return "Сходимость не подтверждена"

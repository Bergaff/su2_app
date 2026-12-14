"""Symmetric wing, right cantilever. SI except explicit mm and MPa inputs."""
import numpy as np
from .laminate import laminate, failure

# Illustrative longitudinal properties, not design allowables.
# E (GPa), density (kg/m³), nominal bending and shear limits (MPa)
MATERIALS = {
    "Al 2024-T3": (73.1, 2780, 300, 170),
    "Al 7075-T6": (71.7, 2810, 450, 250),
    "Сталь 4130": (205, 7850, 400, 230),
    "Углепластик UD · 0°": (130, 1600, 600, 40),
    "Стеклопластик UD · 0°": (40, 1900, 350, 30),
    "Ель вдоль волокон": (11, 450, 40, 5),
}


def section(height, width, cap, web, position, chord):
    """I-section with identical rectangular flanges, no overlapping areas."""
    h, b, t, d = np.array([height, width, cap, web], float) / 1000
    a = h - 2*t
    if not (0 < d <= b and t > 0 and a > 0 and
            b/2 <= chord * min(position, 1-position)):
        raise ValueError("Проверьте полки, стенку и положение по хорде.")
    area = 2*b*t + d*a
    inertia = (b*h**3 - (b-d)*a**3)/12
    first = b*t*(h-t)/2 + d*a*a/8
    return area, inertia, first


def _integrals(tri):
    # Vertices contain x,y,z and pressure difference. Exact for linear pressure.
    u, v = tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]
    az = (u[:, 0]*v[:, 1] - u[:, 1]*v[:, 0])/2
    p, y = tri[:, :, 3], tri[:, :, 1]
    f = -az*p.mean(axis=1)
    m = -az*(p.sum(axis=1)*y.sum(axis=1)+(p*y).sum(axis=1))/12
    return np.column_stack((f, m))


def _corner(t, cut):
    """Triangle between vertex 0 and the two edges crossing y=cut."""
    a = t[:, :1]
    delta = t[:, 1:] - a
    fraction = (cut-a[:, :, 1])/delta[:, :, 1]
    return _integrals(np.concatenate((a, a+fraction[:, :, None]*delta), axis=1))


def _select_wing(surface, selection, length, chord, tol):
    """Choose faces before integration, orient them using their parent shell."""
    if not selection:
        return surface, False
    regions = surface.connectivity()
    ids = regions.cell_data["RegionId"]
    centers = regions.cell_centers().points
    if selection == 'span':
        candidates = []
        for region in np.unique(ids):
            xyz = regions.points[np.unique(regions.faces.reshape(-1, 4)[ids == region, 1:])]
            ymin, ymax = xyz[:, 1].min(), xyz[:, 1].max()
            if (abs(ymax-length) <= tol and min(abs(ymin), abs(ymin+length)) <= tol
                    and np.ptp(xyz[:, 0]) >= .85*chord):
                candidates.append(region)
        if len(candidates) != 1:
            raise ValueError("Нет однозначного совпадения по размаху. Выберите метку или геометрию.")
        mask = ids == candidates[0]
    elif 'marker' in selection:
        key, value = selection['marker']
        if key not in regions.cell_data or regions.cell_data[key].ndim != 1:
            raise ValueError("Нет скалярной метки ячеек. Доступны: " + ', '.join(regions.cell_data.keys()))
        mask = regions.cell_data[key] == value
    else:
        bodies = selection['bodies']
        if not any(w for w, _ in bodies) or not any(not w for w, _ in bodies):
            raise ValueError("Нужны геометрия крыла и остальных тел в координатах SU2.")
        distances = np.full((2, len(centers)), np.inf)
        for wing, mesh in bodies:
            skin = mesh.extract_surface().triangulate()
            _, nearest = skin.find_closest_cell(centers, return_closest_point=True)
            distances[int(wing)] = np.minimum(distances[int(wing)],
                                                np.linalg.norm(centers-nearest, axis=1))
        mask = distances[1] < distances[0]
        if mask.any() and np.percentile(distances[1, mask], 95) > .05*chord:
            raise ValueError("Расхождение с геометрией крыла превышает 5 % хорды.")
    parents = np.unique(ids[mask])
    if len(parents) != 1:
        raise ValueError("Требуется одна связная оболочка с гранями крыла.")
    parent = ids == parents[0]
    regions.cell_data["_wing_face"] = mask.astype(np.uint8)
    shell = regions.extract_cells(parent).extract_surface().triangulate().clean()
    return shell, True


def pressure_loads(path, stations, dynamic, ambient, chord, field="Cp", side=1, diagnostics=None, selection=None):
    """Integrate outboard Fz and moment about each cut, body normals outward."""
    import pyvista as pv
    mesh = pv.read(str(path))
    if not isinstance(mesh, pv.DataSet) or not mesh.n_cells or (
            isinstance(mesh, pv.UnstructuredGrid) and not set(mesh.celltypes) <= {5, 9}):
        raise ValueError("Нужна поверхность крыла из треугольников или четырёхугольников.")
    surface = mesh.extract_surface().triangulate().clean()
    if not surface.n_cells or surface.n_lines or surface.n_verts:
        raise ValueError("Нужна трёхмерная поверхность крыла.")
    length = stations[-1]
    tol = max(2e-5, .001*length)
    surface, selected = _select_wing(surface, selection, length, chord, tol)
    xmin, xmax, ymin, ymax, zmin, zmax = surface.bounds
    if (abs(ymax-length) > tol or min(abs(ymin), abs(ymin+length)) > tol
            or zmax-zmin <= 0 or xmax-xmin < .85*chord):
        raise ValueError("Проверьте размах, корневую хорду, оси и единицы поверхности.")
    if surface.connectivity().cell_data["RegionId"].max() != 0:
        raise ValueError("Несколько тел. Выделите только крыло.")
    for nonmanifold in (True, False):
        edges = surface.extract_feature_edges(boundary_edges=not nonmanifold,
            non_manifold_edges=nonmanifold, feature_edges=False, manifold_edges=False)
        if edges.n_points and (nonmanifold or np.max(abs(edges.points[:, 1])) > tol):
            raise ValueError("Разрыв поверхности вне XZ или неманифолдные рёбра.")
    surface = surface.compute_normals(consistent_normals=True, split_vertices=False,
                                      point_normals=False)
    ids = surface.faces.reshape(-1, 4)[:, 1:]
    xyz = surface.points[ids].astype(float)
    if side not in (1, -1) or field not in ("Cp", "Pressure"):
        raise ValueError("Проверьте поле давления и сторону крыла.")
    if ymin >= -tol:
        if side < 0:
            raise ValueError("В файле нет левой консоли. Выберите правую.")
        # Plane offset used by the XZ cut in AeroOpt.
        xyz[:, :, 1][np.isclose(xyz[:, :, 1], ymin, atol=1e-7*length)] = 0
    # Check chord at the centre plane, including faces that straddle the cut.
    y0 = xyz[:, :, 1]
    near = xyz[(y0.min(axis=1) <= 0) & (y0.max(axis=1) >= 0)]
    if not near.size or (not selected and not .85*chord <= np.ptp(near[:, :, 0]) <= 1.25*chord):
        raise ValueError("Проверьте корневую хорду. Нужна поверхность отдельного крыла.")
    xyz[:, :, 1] *= side
    vol = np.sum(xyz[:, 0]*np.cross(xyz[:, 1], xyz[:, 2]))/6
    if not np.isfinite(vol) or abs(vol) < 1e-12:
        raise ValueError("Нулевой объём. Проверьте ориентацию поверхности.")
    names = ("Pressure_Coefficient", "Cp") if field == "Cp" else ("Pressure",)
    name = next((k for k in names if k in surface.array_names), None)
    if not name:
        raise ValueError("В файле отсутствует поле " + field)
    if name in surface.point_data:
        p = surface.point_data[name][ids]
    else:
        p = np.repeat(surface.cell_data[name][:, None], 3, axis=1)
    if diagnostics is not None:
        keep = surface.cell_data["_wing_face"].astype(bool) if selected else np.ones(len(ids), bool)
        centers = surface.cell_centers().points
        diagnostics["preview"] = [pts[::max(1, len(pts)//50000), :2].copy()
                                  for pts in (centers[~keep], centers[keep])]
    if selected:
        keep = surface.cell_data["_wing_face"].astype(bool)
        xyz, p, ids = xyz[keep], p[keep], ids[keep]
        edge = xyz[:, :, 1]
        if (not len(xyz) or abs(edge.max()-length) > tol or
                (ymin < -tol and abs(edge.min()+length) > tol)):
            raise ValueError("Метка или геометрия не покрывает консоли до законцовок.")
        inner = np.min(abs(edge)) if not ((edge.min(axis=1)<=0) & (edge.max(axis=1)>=0)).any() else 0
        if inner > .4*length:
            raise ValueError("Слишком большой пропуск у корня. Проверьте выделение крыла.")
        if selection == "span" and not .85*chord <= np.ptp(near[:, :, 0]) <= 1.25*chord:
            raise ValueError("Оболочка содержит другие тела. Выберите метку или геометрию.")
        if diagnostics is not None:
            diagnostics.update(selected=int(keep.sum()), parent=len(keep), inner=inner)
    if p.shape != ids.shape or not np.isfinite(p).all():
        raise ValueError("Ожидается конечное скалярное поле давления.")
    dp = p.astype(float)*dynamic if field == "Cp" else p.astype(float)-ambient
    tri = np.concatenate((xyz, dp[:, :, None]), axis=2)
    order = np.argsort(tri[:, :, 1], axis=1)
    t = np.take_along_axis(tri, order[:, :, None], axis=1)
    lo, mid, hi = t[:, :, 1].T
    # Sorting changes winding. Use original signed projection for each face.
    sign = np.sign(vol)*np.prod(np.where(order[:, [0, 0, 1]] >
                                        order[:, [1, 2, 2]], -1, 1), axis=1)
    full = _integrals(t)*sign[:, None]
    result = []
    for y in stations:
        low = (lo < y) & (y < mid)
        high = (lo < y) & (mid <= y) & (y < hi)
        total = full[(lo >= y) | low].sum(axis=0)
        total -= (_corner(t[low], y)*sign[low, None]).sum(axis=0)
        total -= (_corner(t[high, ::-1], y)*sign[high, None]).sum(axis=0)
        result.append((total[0], total[1]-y*total[0]))
    if diagnostics is not None and ymin < -tol:
        f, m = np.sum(full, axis=0)
        diagnostics.update(total=f, opposite=f-result[0][0], opposite_m=result[0][1]-m)
    return np.array(result).T


def deflection(y, moment, stiffness):
    """Trapezoid integration, fixed root."""
    def integrate(z):
        return np.r_[0., np.cumsum((z[1:]+z[:-1])*np.diff(y)/2)]
    return integrate(integrate(moment/stiffness))


def solve(span, chord, mass, wing, n, sf, height, width, cap, web, position,
          modulus, density, bending, shear, mode, speed, rho, ambient,
          path="", field="Cp", count=201, side=1, tip=None, composite=None,
          selection=None):
    values = (span, chord, mass, n, sf, modulus, density, bending, shear, speed, rho, ambient)
    if not all(np.isfinite(v) and v > 0 for v in values) or not 0 <= wing < mass or sf < 1:
        raise ValueError("Проверьте массы, свойства материала и условия полёта.")
    length = span/2
    y = np.linspace(0, length, count)
    r = y/length
    g = 9.80665
    target = n*mass*g/2
    diag = {}
    if mode == "SU2":
        force, moment = pressure_loads(path, y, rho*speed**2/2, ambient, chord, field, side, diag, selection)
    elif mode == "uniform":
        force = target*(1-r)
        moment = force*(length-y)/2
    elif mode == "triangular":
        force = target*(1-r)**2
        moment = force*(length-y)/3
    elif mode == "elliptic":
        force = target*2/np.pi*(np.arccos(r)-r*np.sqrt(1-r*r))
        moment = target*length*4/(3*np.pi)*(1-r*r)**1.5-y*force
    else:
        raise ValueError("Неизвестный источник нагрузки")
    actual = force[0]/(mass*g/2)
    # Independent uniform inertial relief, even for measured pressure.
    relief = n*wing*g/2*(1-r)
    q = force-relief
    m = moment-relief*(length-y)/2
    warnings = []
    root = np.array([height, width, cap, web], float)
    end = np.array(tip if tip is not None else root, float)
    if not np.isfinite(end).all() or len(end) != 4:
        raise ValueError("Задайте четыре конечных размера.")
    sizes = root + r[:, None]*(end-root)
    area, inertia, first = np.array([section(*v, position, chord) for v in sizes]).T
    h, b, t, d = sizes.T/1000
    clear = h-2*t
    details = {}
    if composite:
        props = composite['props']
        density = props['density']
        if not np.array_equal(root[2:], end[2:]):
            raise ValueError("Для непрерывных слоёв t и d должны оставаться постоянными.")
        flange = laminate(composite['cap'], t[0], props)
        wall = laminate(composite['web'], d[0], props)
        ec, ew = flange['Ex'], wall['Ex']
        if flange['coupled'] or wall['coupled']:
            warnings.append("Несимметричный пакет. Проверьте связь изгиба и растяжения по матрице B.")
    else:
        ec = ew = modulus*1e9
    iw = d*clear**3/12
    ei = ec*(inertia-iw) + ew*iw
    w = deflection(y, m, ei)
    flange_stress = m*ec*h/(2*ei)
    wall_stress = m*ew*clear/(2*ei)
    first_cap = b*t*(h-t)/2
    web_shear = q*(ec*first_cap+ew*d*clear**2/8)/(ei*d)
    normal = np.maximum(abs(flange_stress), abs(wall_stress))/1e6
    tangential = abs(web_shear)/1e6
    sigma, tau = max(normal), max(tangential)
    spar = span*np.sum((area[1:]+area[:-1])*np.diff(r)/2)*density
    if composite:
        # Screen both flanges and the web, retaining the worst loading at each station.
        cap_fi = np.maximum(failure(flange, props, flange_stress, 0, sf),
                            failure(flange, props, -flange_stress, 0, sf))
        web_fi = np.maximum.reduce([
            failure(wall, props, u*wall_stress,
                    q*(ec*first_cap+ew*d*clear**2*(1-u*u)/8)/(ei*d), sf)
            for u in np.linspace(-1, 1, 21)])
        for name, stack, fi in [('cap', flange, cap_fi), ('web', wall, web_fi)]:
            face, station = np.unravel_index(fi.argmax(), fi.shape)
            details[name] = dict(stack=stack, fi=fi.max(axis=0), layer=face//2+1,
                                 station=y[station], peak=fi.max(), layers=fi.reshape(
                                     -1, 2, count).max(axis=(1, 2)))
            if fi.max() >= 1:
                warnings.append("Цай–Ву ≥ 1. Проверьте " + ("полки." if name == 'cap' else "стенку."))
    if "selected" in diag:
        warnings.append(f"Выбрано граней {diag['selected']} из {diag['parent']} на оболочке. "
                        f"Зазор у корня {diag['inner']:.4g} м. Проверьте границы крыла.")
    if "opposite" in diag:
        if abs(diag["opposite"]-force[0]) > .05*max(abs(force[0]), abs(diag["opposite"]), 1e-9):
            warnings.append("Силы консолей отличаются более чем на 5 %. Проверьте обе стороны и сходимость.")
    if spar > wing:
        warnings.append("Масса двух лонжеронов превышает массу крыла.")
    if abs(actual-n) > .05*n:
        warnings.append("Fz отличается от n·mg/2 более чем на 5 %. Проверьте режим и баланс сил.")
    if max(abs(w)) > .1*length:
        warnings.append("Большой прогиб. Линейная модель ненадёжна.")
    if not composite and (sigma*sf > bending or tau*sf > shear):
        warnings.append("Превышен заданный предел напряжений с учётом коэффициента запаса.")
    return dict(diag=diag, y=y, Q=q, M=m, w=w, Fz=force, EI=ei[0], I=inertia[0], sigma=sigma,
                stiffness=ei, normal=normal, tangential=tangential, sizes=sizes, plies=details,
                tau=tau, spar=spar, actual=actual, warnings=warnings)


def tip_test(y, stiffness, forces):
    """Fixed-direction tip force, planar inextensible elastica, first branch.
    Integrate from free end with M(L)=0, shooting for theta(0)=0.
    """
    forces = np.atleast_1d(np.asarray(forces, dtype=float))
    dx = np.diff(y)[::-1]
    ei = (stiffness[1:]+stiffness[:-1])[::-1]/2
    if not (np.all(dx > 0) and np.all(ei > 0) and np.isfinite(forces).all()):
        raise ValueError("Проверьте координаты, жёсткости и силы.")
    load = abs(forces)
    if np.max(load)*np.sum(dx)**2/min(ei) > 10:
        raise ValueError("Слишком большая нагрузка для модели концевой силы.")

    def backwards(end):
        angle = end.copy()
        arm = np.zeros_like(angle)
        disp = np.zeros_like(angle)
        for step, k in zip(dx, ei):
            mid = angle - .5*step*load*arm/k
            delta = step*np.cos(np.maximum(mid, 0))
            angle -= step*load*(arm+delta/2)/k
            arm += delta
            disp += step*np.sin(mid)
        return angle, disp

    low, high = np.zeros_like(load), np.full_like(load, np.pi/2)
    for _ in range(40):
        trial = (low+high)/2
        residual, displacement = backwards(trial)
        low = np.where(residual < 0, trial, low)
        high = np.where(residual >= 0, trial, high)
    if np.max(abs(residual)) > 1e-7:
        raise ValueError("Граничное условие в корне не выполнено.")
    return forces*deflection(y, y[-1]-y, stiffness)[-1], displacement*np.sign(forces)

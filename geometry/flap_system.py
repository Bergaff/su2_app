"""Разрезное параметрическое крыло: одна базовая секция, два тела.

Не используется для CAD/STL: произвольную импортную геометрию нельзя
безопасно разрезать этим параметрическим конструктором.
"""
import math
import numpy as np
import pyvista as pv
from physics.airfoils import generate_naca4_section
from geometry.generators import _loft_rings, _centroid, _cap_faces


def _solid(rings):
    # Умеренная детализация: 40 точек на участке профиля сохраняют
    # замкнутость после STL roundtrip; cap_aspect=8 сокращает число
    # пролётных колец без изменения формы прямолинейного лофта.
    points, faces = _loft_rings(rings, cap_aspect=8.0)
    n = len(rings[0]); end = len(points) - n
    for start in (0, end):
        c = len(points)
        points.append(_centroid(points, start, n))
        faces.extend(_cap_faces(start, n, c))
    mesh = pv.PolyData(np.asarray(points), np.asarray(faces, dtype=np.int64).ravel()).triangulate().clean(tolerance=1e-9)
    mesh.compute_normals(auto_orient_normals=True, inplace=True)
    return mesh


def _rounded_end(x, top, bottom, radius, direction):
    """Две четверти окружности радиуса r и плоская перемычка между ними.

    Возвращает ровно 8 промежуточных вершин сверху вниз; direction=+1
    для задней кромки, -1 для носка закрылка.
    """
    t = top - bottom
    if t <= 0:
        raise ValueError('Нулевая толщина кромки')
    if radius < 0 or radius * 2 >= t:
        raise ValueError('Радиус кромки должен быть меньше половины её локальной толщины')
    if radius == 0:
        return [np.array([x, top-t*k/9]) for k in range(1, 9)]
    out = []
    for angle in np.linspace(0, math.pi/2, 5)[1:]:
        out.append(np.array([x+direction*radius*math.sin(angle),
                             top-radius+radius*math.cos(angle)]))
    for angle in np.linspace(math.pi/2, math.pi, 5)[:-1]:
        out.append(np.array([x+direction*radius*math.sin(angle),
                             bottom+radius+radius*math.cos(angle)]))
    return out


def _profile(chord, code, twist, cut, side, min_te, radius):
    """Обрезка исходной NACA-секции в долях хорды; торец скруглён дугой.

    side='front' сохраняет переднюю часть, side='rear' — заднюю.
    Радиус — вылет дуги в плоскости XZ, не больше полутолщины профиля.
    """
    x, z = generate_naca4_section(chord, code, twist=0, n=70,
                                  min_te_thickness=min_te)
    x, z = np.asarray(x), np.asarray(z)
    upper = np.column_stack([x[:70][::-1], z[:70][::-1]])
    lower = np.column_stack([x[69:], z[69:]])
    # Одинаковое число вершин на каждой станции при разных хордах и щели.
    # LE -> TE for both curves; upper/lower share only the leading vertex.
    limits = (0, cut) if side == 'front' else (cut, 1)
    tx = np.linspace(*limits, 40) * chord
    u = np.column_stack([tx, np.interp(tx, upper[:, 0], upper[:, 1])])
    l = np.column_stack([tx, np.interp(tx, lower[:, 0], lower[:, 1])])
    if side == 'front':
        contour = list(u[::-1]) + list(l[1:])
        # close at the trailing edge, upper -> lower through bulging arc
        top, bottom = u[-1], l[-1]
        contour.extend(reversed(_rounded_end(top[0], top[1], bottom[1],
                                              radius, +1)))
    else:
        # TE upper -> LE upper -> LE lower -> TE lower; LE arc bulges forward
        contour = list(u[::-1])
        top, bottom = u[0], l[0]
        contour.extend(_rounded_end(top[0], top[1], bottom[1], radius, -1))
        contour.extend(l)
        # ЗК самого закрылка/внешней неподвижной части: округлённое
        # замыкание снизу вверх вместо элемента нулевой толщины.
        top, bottom = u[-1], l[-1]
        contour.extend(reversed(_rounded_end(top[0], top[1], bottom[1],
                                              radius, +1)))
    # all contours require identical ring length across stations
    tw = math.radians(twist)
    out = []
    for xx, zz in contour:
        dx = xx - .25*chord
        out.append((.25*chord + dx*math.cos(tw) + zz*math.sin(tw),
                    -dx*math.sin(tw) + zz*math.cos(tw)))
    return out


def _station(eta, span, root, tip, sweep, twist, kink=None, kink_chord=None,
             sweep_outer=None):
    half = span/2
    if kink is not None and eta > kink:
        c0 = kink_chord if kink_chord is not None else root
        chord = c0 + (tip-c0)*(eta-kink)/(1-kink)
        offset = half*kink*math.tan(math.radians(sweep)) + half*(eta-kink)*math.tan(math.radians(sweep_outer if sweep_outer is not None else sweep))
    else:
        chord = root + ((kink_chord if kink_chord is not None else root)-root)*eta/kink if kink is not None else root+(tip-root)*eta
        offset = half*eta*math.tan(math.radians(sweep))
    return chord, offset, twist*eta


def _ring(eta, sign, section, span, root, tip, sweep, twist, code,
          pos, cut, side, min_te, radius, kink, kink_chord, sweep_outer,
          rotate=0, slide=0, hinge_depth=.5):
    chord, off, tw = _station(eta, span, root, tip, sweep, twist, kink,
                              kink_chord, sweep_outer)
    profile = _profile(chord, code, tw, cut, side, min_te, radius)
    # Hinge at local flap leading edge, at the thickness midline.
    pivot = cut * chord
    # Доля толщины носка закрылка: 0 = нижняя поверхность, 1 = верхняя.
    nose_z = [z for x, z in profile if abs(x-pivot) < 1e-6]
    pivot_z = min(nose_z) + hinge_depth*(max(nose_z)-min(nose_z)) if nose_z else 0
    a = math.radians(rotate)
    row = []
    for x, z in profile:
        dx = x-pivot
        dz = z-pivot_z
        xr = pivot + dx*math.cos(a) + dz*math.sin(a) + slide*chord
        zr = -dx*math.sin(a) + dz*math.cos(a) + pivot_z
        row.append([pos[0]+off+xr, pos[1]+sign*eta*span/2, pos[2]+zr])
    return row


def generate_split_wing(span, chord_root, chord_tip, sweep_deg, twist_deg,
                        naca_code, pos_x=0, pos_y=0, pos_z=0, *,
                        start=.05, end=.5, flap_chord=.25, gap=.005,
                        radius=.001, min_te=.002, deflection=0,
                        slide=0, kind='plain', hinge_depth=.5,
                        kink=None, kink_chord=None,
                        sweep_outer=None):
    """Возвращает (неподвижное крыло, [левый, правый закрылки]).

    Внешняя задняя часть крыла сшита с передней булевым объединением;
    при неудаче не отдаём неверный STL, а сообщаем об ошибке. Зазор —
    проектная минимальная щель ДО поворота: при повороте проверяется вновь.
    """
    if not (span > 0 and chord_root > 0 and chord_tip > 0 and
            0 <= start < end < 1 and .1 <= flap_chord <= .4 and
            .0005 <= gap < min(chord_root, chord_tip)*.1 and radius >= 0 and
            0 <= min_te < min(chord_root, chord_tip)*.05 and
            kind in ('plain', 'slotted') and 0 <= hinge_depth <= 1 and
            0 <= deflection <= 45 and
            (kind == 'slotted' or slide == 0)):
        raise ValueError('Недопустимы размеры/тип/ход механизации')
    from geometry.solid_union import union_to_polydata
    args = (span, chord_root, chord_tip, sweep_deg, twist_deg, naca_code,
            (pos_x, pos_y, pos_z))
    more = (kink, kink_chord, sweep_outer)
    cut = 1-flap_chord
    nose = cut + (gap + 2*radius) / min(chord_root, chord_tip)
    if nose >= .94:
        raise ValueError('Щель/радиус превышают доступную хорду закрылка')
    # Секции на концах диапазона: одинаковая топология колец в пределах
    # каждого тела. Перекрытие у НЕподвижных тел необходимо для fusion.
    inside = sorted(set([0., start, end, 1.] + ([kink] if kink else [])))
    def ring(e, sign, section, c, r=0, move=0):
        return _ring(e, sign, section, *args, c, 'front' if section == 'front' else 'rear',
                     min_te, radius if section == 'front' else r,
                     *more, rotate=deflection if section == 'flap' else 0,
                     slide=move, hinge_depth=hinge_depth)
    # Одна общая центральная секция; кольца не имеют дублей в корне.
    # Две закрытые половины fusion соединяет в одно неподвижное тело.
    fronts = [_solid([ring(e, sign, 'front', cut) for e in
                      (inside if sign == 1 else inside[::-1])])
              for sign in (-1, 1)]
    parts = list(fronts)
    for sign in (-1, 1):
        for a, b in ((0, start), (end, 1)):
            if b-a < 1e-8:
                continue
            stations = sorted(set([a, b] + ([kink] if kink and a < kink < b else [])))
            stations = stations if sign == 1 else stations[::-1]
            parts.append(_solid([ring(e, sign, 'rear', cut-.002, r=radius) for e in stations]))
    fixed = union_to_polydata(parts, log=lambda *_: None)
    if fixed is None or fixed.n_open_edges:
        raise ValueError('Не удалось объединить неподвижную часть крыла')
    flaps = []
    span_gap = gap / (span / 2)
    if end - start <= 2*span_gap:
        raise ValueError('Недостаточный размах закрылка с учётом концевого зазора')
    for sign in (-1, 1):
        a, b = start + span_gap, end - span_gap
        stations = sorted(set([a, b] + ([kink] if kink and a < kink < b else [])))
        if sign == -1:
            stations.reverse()
        flaps.append(_solid([ring(e, sign, 'flap', nose, r=radius,
                                  move=slide if kind == 'slotted' else 0)
                             for e in stations]))
    # Без количественной проверки зазора не выдаём якобы «готовую к CFD»
    # геометрию. nearest-neighbour по вершинам — нижняя граница надёжности,
    # потому дополнительно требует контроль на итоговой объёмной сетке.
    from scipy.spatial import cKDTree
    import trimesh
    wall = trimesh.Trimesh(vertices=fixed.points,
                           faces=fixed.faces.reshape(-1, 4)[:, 1:], process=False)
    for flap in flaps:
        nearest = float(cKDTree(flap.points).query(fixed.points, k=1)[0].min())
        if nearest < min(gap*.25, .001):
            raise ValueError('Закрылок касается крыла: увеличьте щель или сдвиг')
        moving = trimesh.Trimesh(vertices=flap.points,
                                faces=flap.faces.reshape(-1, 4)[:, 1:], process=False)
        clash = trimesh.boolean.intersection([wall, moving], engine='manifold')
        if clash is not None and abs(clash.volume) > 1e-10:
            raise ValueError('Закрылок пересекает крыло: увеличьте щель или сдвиг')
    return fixed, flaps

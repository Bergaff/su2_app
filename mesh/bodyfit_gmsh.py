# -*- coding: utf-8 -*-
"""
mesh/bodyfit_gmsh.py — телооблегающая сетка через gmsh с гладким полем размера.

Зачем
-----
Телооблекающий путь через TetGen (``pq2Y``) строит сетку, конформную
поверхности тела (99.97% граней на границе), но БЕЗ поля размера TetGen
не даёт плавного перехода «мелко у тела -> крупно у короба». Резкий скачок
размера даёт растянутые тетраэдры, и 2-й порядок SU2 (MUSCL) расходится
(Residual > 10^20). Встроенное в TetGen поле размера (``-m``) сломано в
tetgen 0.8.4: сегфолтит (exit 139) и на коробном, и на сферическом PLC при
реалистичном масштабе — использовать нельзя.

gmsh (уже в зависимостях приложения, Direct CAD Import) строит гладкое поле
размера штатно: по расстоянию до поверхности тела задаётся целевой размер
элемента, и 3D-сетка конформится этому полю. Такой сетке не нужен ``-m`` и
2-й порядок на ней сходится.

Как устроено
------------
1. Поверхность тела (объединение компонентов по ``solid_union``) пишется во
   временный бинарный STL.
2. В gmsh создаётся расчётный короб (OCC box).
3. Поверхность тела импортируется и ``embed``-ится в объём короба — gmsh
   конформит тетраэдральную сетку этой границе, разделяя «снаружи тела» и
   «внутри тела».
4. Поле размера: ``gmsh.model.mesh.field`` Distance (к поверхности тела) +
   Threshold (h_near у тела, плавный рост до h_far на расстоянии L).
5. ``gmsh.model.mesh.generate(3)``.
6. Внутренние тетраэдры (внутри тела) удаляются топологической заливкой
   снаружи (``bodyfit_tetgen.classify_exterior_tets``) — та же логика, что
   в TetGen-пути. Поверхность тела становится границей расчётной области.
7. Результат проверяется так же (доля граней тела на границе, отсутствие
   вывернутых тетраэдров); ниже порога — возвращается None, и вызывающий код
   (``build_body_fitted_grid``) падает на проверенный TetGen-путь.

Функции ``_write_binary_stl`` и ``_size_field_params`` — чистый Python (без
gmsh), покрыты тестами. Сам вызов gmsh обёрнут в try/except: если gmsh
недоступен или не справился, функция возвращает None (без падения).
"""

from __future__ import annotations

import os
import signal
import struct
import tempfile

import numpy as np

try:
    import gmsh
    HAS_GMSH = True
    _import_error = ""
except Exception as exc:                       # pragma: no cover - нет gmsh
    gmsh = None
    _import_error = f"{type(exc).__name__}: {exc}"
    HAS_GMSH = False

try:
    from scipy.spatial import cKDTree
    HAS_SCIPY = True
except ImportError:
    cKDTree = None
    HAS_SCIPY = False

# Доля граней тела, которая обязана оказаться на границе сетки (как в
# bodyfit_tetgen). Ниже — сетка не облегает поверхность, смысла нет.
DEFAULT_MIN_RECOVERY = 0.90

# Порог «грань лежит на поверхности тела»: граничная грань попадает в airfoil,
# если её центроид ближе этой доли шага к какой-то вершине тела.
_BODY_TOL_FRAC = 0.5


def gmsh_available():
    """True, если gmsh импортируется и приложение может строить сетку им."""
    return bool(HAS_GMSH)


def gmsh_missing():
    """Чего не хватает для gmsh-пути. Для честного сообщения."""
    miss = []
    if not HAS_GMSH:
        miss.append("gmsh")
    if not HAS_SCIPY:
        miss.append("scipy")
    return miss


# ---------------------------------------------------------------------------
# Чистый Python: параметры поля размера и запись STL (тестируемо без gmsh)
# ---------------------------------------------------------------------------
def _body_span(body_min, body_max):
    """Максимальный габарит тела (для масштаба поля размера)."""
    return float(np.max(np.asarray(body_max, dtype=float) -
                        np.asarray(body_min, dtype=float)))


def _size_field_params(bounds, body_min, body_max, target_edge):
    """Параметры гладкого поля размера для gmsh.

    Возвращает ``(h_near, h_far, dist_far, sampling)``:
        h_near    — целевая длина ребра у поверхности тела (<= target_edge);
        h_far     — целевая длина ребра вдали (extent/12, как поверхность короба);
        dist_far  — расстояние от тела, на котором размер достигает h_far;
        sampling  — сколько точек брать при оценке расстояния в gmsh.
    Лог-линейный рост между ними и даёт гладкое поле без скачка.
    """
    x0, x1, y0, y1, z0, z1 = [float(b) for b in bounds]
    extent = max(x1 - x0, y1 - y0, z1 - z0)
    body_min = np.asarray(body_min, dtype=float)
    body_max = np.asarray(body_max, dtype=float)
    span = _body_span(body_min, body_max)

    h_near = float(target_edge) if (target_edge and target_edge > 0) else extent / 12.0
    # Не мельче, чем нужно: слишком мелко у тела взрывает число ячеек.
    h_near = max(h_near, extent * 0.002)
    h_far = max(extent / 12.0, h_near * 1.05)

    # Расстояние, на котором размер достигает h_far: ~2 габарита тела, но не
    # больше 55% габарита области (иначе у короба поле ещё слишком мелкое и
    # не согласовано с его триангуляцией).
    dist_far = max(2.0 * span, 0.05 * extent)
    dist_far = min(dist_far, 0.55 * extent)

    # Сколько точек брать в Distance-поле gmsh для оценки расстояния до тела.
    # Больше — точнее, но дольше.
    sampling = 100
    return h_near, h_far, dist_far, sampling


def _write_binary_stl(points, faces, path):
    """Записать бинарный STL (триангулированная поверхность).

    Возвращает число записанных граней. Чистый numpy/struct — без gmsh,
    можно проверить в тестах.
    """
    pts = np.asarray(points, dtype=np.float32)
    fac = np.asarray(faces, dtype=np.int64)
    if fac.shape[1] != 3:
        raise ValueError("STL требует треугольные грани (N x 3)")
    with open(path, "wb") as f:
        f.write(b"\x00" * 80)
        f.write(struct.pack("<I", len(fac)))
        # Binary STL: 12 little-endian floats and a uint16 per triangle.
        dtype = [('normal', '<f4', (3,)), ('vertices', '<f4', (3, 3)), ('attr', '<u2')]
        for start in range(0, len(fac), 65536):
            vertices = pts[fac[start:start+65536]]
            a, b, c = vertices.transpose(1, 0, 2)
            normals = np.cross(b-a, c-a)
            length = np.linalg.norm(normals, axis=1)
            records = np.zeros(len(vertices), dtype=dtype)
            records['vertices'] = vertices
            np.divide(normals, length[:, None], out=records['normal'],
                      where=length[:, None] > 1e-12)
            f.write(records.tobytes())
    return int(len(fac))


# ---------------------------------------------------------------------------
# Постобработка (общая с TetGen-путём): заливка снаружи + восстановление
# ---------------------------------------------------------------------------
def _boundary_faces(tets):
    """Грани тетраэдров, встречающиеся ровно один раз (истинная граница)."""
    t = np.asarray(tets, dtype=np.int64)
    flat = np.stack([
        np.sort(t[:, [0, 1, 2]], axis=1),
        np.sort(t[:, [1, 2, 3]], axis=1),
        np.sort(t[:, [0, 2, 3]], axis=1),
        np.sort(t[:, [0, 1, 3]], axis=1),
    ], axis=1).reshape(-1, 3)
    uniq, cnt = np.unique(flat, axis=0, return_counts=True)
    return uniq[cnt == 1]


def _faces_on_body(points, tets, body_pts, tol):
    """Индексы граней тетраэдров, лежащих НА поверхности тела.

    Ищем по ВСЕМ уникальным граням, а не только по граничным (count==1):
    gmsh ``mesh.embed`` встраивает поверхность тела в объём, и такая грань
    используется И внутренним (внутри тела) и наружным тетраэдром — она
    встречается дважды и в ``_boundary_faces`` (грани, встречающиеся ровно
    один раз) не попадает. Правильный признак — геометрический: все три
    вершины грани лежат в пределах ``tol`` от поверхности тела.

    Возвращает массив троек индексов узлов (сортированных).
    """
    if not HAS_SCIPY or len(body_pts) == 0 or len(tets) == 0:
        return np.zeros((0, 3), dtype=np.int64)
    t = np.asarray(tets, dtype=np.int64)
    # Query each node once, before expanding to faces. Distant nodes
    # cannot be on the wall and need no exact closest-point search.
    tree = cKDTree(np.asarray(body_pts, dtype=float))
    d, _ = tree.query(np.asarray(points, dtype=float),
                      distance_upper_bound=max(np.nextafter(float(tol), np.inf), 1e-150))
    wall = d <= tol
    t = t[wall[t].sum(axis=1) >= 3]
    hits = []
    for cols in ((0,1,2), (1,2,3), (0,2,3), (0,1,3)):
        faces = t[:, cols]
        hits.append(faces[wall[faces].all(axis=1)])
    return np.unique(np.sort(np.vstack(hits), axis=1), axis=0)


def _load_bodyfit_tetgen():
    """Загрузить mesh/bodyfit_tetgen.py по пути файла (без mesh/__init__).

    Обычный `from mesh.bodyfit_tetgen import ...` исполняет mesh/__init__.py,
    а тот тянет PyQt5 через mesh_worker. В тестах и в фоновом процессе это
    лишняя зависимость.
    """
    try:
        # PyInstaller хранит модули в архиве без исходных .py.
        if __package__:
            from mesh import bodyfit_tetgen
            return bodyfit_tetgen
        import importlib.util
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "bodyfit_tetgen.py")
        spec = importlib.util.spec_from_file_location(
            "bodyfit_tetgen_standalone", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    except Exception as exc:
        _load_bodyfit_tetgen.error = f"{type(exc).__name__}: {exc}"
        return None


def _exterior_index(points, tets, body_face_keys, body_bbox, body_pts,
                    body_faces, log=print):
    """Индексы наружных тетраэдров (снаружи тела) — заливка снаружи.

    Заливка не пересекает грани тела. Если почти всё оказалось «снаружи»
    (тело дырявое / заливка протекла) — возвращает None.
    """
    _bt = _load_bodyfit_tetgen()
    if _bt is None:
        return None
    exterior = _bt.classify_exterior_tets(points, tets, body_face_keys,
                                          body_bbox)
    n_in = int((~exterior).sum())
    n_out = int(exterior.sum())
    if n_in > 0 and n_out > 0:
        log("   Готово (топологическая заливка): внутри тела %d, снаружи %d "
            "тетраэдров" % (n_in, n_out))
        return np.where(exterior)[0]
    # HXT can mesh only the fluid volume. Require a one-to-one
    # correspondence of every input triangle to a single-owner face,
    # not just nearby centroids, before accepting this case.
    if n_in == 0 and n_out and len(body_faces) and HAS_SCIPY:
        distance, node = cKDTree(points).query(body_pts)
        eps = 2e-7 * max(1., float(np.max(np.abs(body_pts))))
        if distance.max() <= eps and np.unique(node).size == len(node):
            expected = np.sort(node[body_faces], axis=1)
            boundary = set(map(tuple, _boundary_faces(tets).tolist()))
            wall = set(map(tuple, expected.tolist()))
            edges = np.sort(expected[:, [[0, 1], [1, 2], [2, 0]]].reshape(-1, 2), axis=1)
            _, counts = np.unique(edges, axis=0, return_counts=True)
            if (np.all(counts == 2) and len(wall) == len(body_faces)
                    and wall < boundary and wall <= body_face_keys):
                log("Gmsh: все грани тела уже на границе внешнего объёма.")
                return np.arange(n_out)
    log("   Внимание: телооблегающая заливка не дала замкнутой стенки "
        "(внутри %d, снаружи %d) — отказ от gmsh-пути." % (n_in, n_out))
    return None


def _coverage(points, tets, ext, body_pts, body_faces, tol):
    """Доля входных граней тела, покрытых граничными гранями наружной сетки.

    gmsh перестраивает поверхность тела под поле размера, поэтому совпадение
    «грань в грань» (как у TetGen) не гарантировано. Здесь мера — покрытие:
    центроид каждой входной грани тела должен быть в пределах ``tol`` от
    центроида какой-нибудь граничной грани наружной сетки.
    """
    ext_tets = np.asarray(tets, dtype=np.int64)[np.asarray(ext, dtype=np.int64)]
    used = np.unique(ext_tets.ravel())
    remap = np.full(len(points), -1, dtype=np.int64)
    remap[used] = np.arange(len(used))
    if len(used) == 0 or not HAS_SCIPY:
        return 0.0
    bface = _boundary_faces(remap[ext_tets])
    if len(bface) == 0:
        return 0.0
    bf_nodes = np.asarray(points, dtype=float)[used].astype(float)
    bc = bf_nodes[bface].mean(axis=1)
    if len(bface) > 200_000:
        idx = np.random.RandomState(0).choice(len(bc), 200_000, replace=False)
        bc = bc[idx]
    body_nodes = np.asarray(body_pts, dtype=float)
    # центроиды входных граней тела
    bc_body = np.asarray(body_pts, dtype=float)[np.asarray(body_faces, dtype=np.int64)].mean(axis=1)
    tree = cKDTree(bc)
    d, _ = tree.query(bc_body)
    return float((d <= tol).mean())


# ---------------------------------------------------------------------------
# Основной вход: gmsh-телооблегающая сетка
# ---------------------------------------------------------------------------
def build_body_fitted_grid_gmsh(body_meshes, body_min, body_max, margin,
                                min_recovery=DEFAULT_MIN_RECOVERY, log=print,
                                target_edge=None, max_surface_faces=400_000,
                                refine_face_budget=120_000,
                                body_pts=None, body_faces=None,
                                thin_zones=None, h_thin=None, domain=None):
    """Телооблегающая сетка через gmsh с гладким полем размера.

    ``body_pts``/``body_faces`` — уже готовая объединённая поверхность тела
    (замкнутая). Если их передать, они не объединяются заново (дорогое
    булево объединение уже сделано вызывающим кодом).

    Возвращает тот же dict, что ``bodyfit_tetgen.build_body_fitted_grid``:
        grid         — pyvista.UnstructuredGrid (только наружные тетраэдры)
        body_facets  — грани тела как тройки индексов узлов этой сетки
        recovery     — доля входных граней тела, покрытых границей
        bounds       — габариты расчётной области
        n_tets       — число тетраэдров
    или None, если gmsh недоступен / не справился / сетка не облегает тело
    (тогда вызывающий код падает на проверенный TetGen-путь).
    """
    if not HAS_GMSH:
        log("   Внимание: gmsh не доступен — телооблегающая сетка через "
            f"gmsh невозможна ({_import_error}), пробую TetGen.")
        return None
    if not HAS_SCIPY:
        log("   Внимание: для gmsh-пути нужен scipy — пробую TetGen.")
        return None

    try:
        import pyvista as pv
    except Exception:
        pv = None
    if pv is None:
        log("   Внимание: для gmsh-пути нужен pyvista — пробую TetGen.")
        return None

    # Общая реализация (union_surfaces, surface_needs_refinement,
    # _load_surface_refine, farfield_bounds, classify_exterior_tets) живёт в
    # bodyfit_tetgen.py. Грузим по пути файла, чтобы не тянуть mesh/__init__
    # (PyQt5) в тестах и в фоновом процессе.
    _bt = _load_bodyfit_tetgen()
    if _bt is None:
        log("Внимание: Gmsh не может загрузить bodyfit_tetgen. " +
            getattr(_load_bodyfit_tetgen, "error", "Причина неизвестна."))
        return None

    # Поверхность тела: объединение компонентов (замкнутая оболочка),
    # если не передана готовой.
    if body_pts is None or body_faces is None:
        try:
            body_pts, body_faces = _bt.union_surfaces(body_meshes, log=log)
        except Exception as e:                          # pragma: no cover
            log("   Внимание: объединить поверхность не удалось (%s) — "
                "TetGen." % e)
            return None
        if body_pts is None or len(body_faces) == 0:
            log("   Внимание: объединённая поверхность пустая — TetGen.")
            return None
        log("   Готово: объединённая поверхность: %d граней" % len(body_faces))

    # Плотность поверхности задаёт размер у тела и в gmsh тоже: чем мельче
    # грани, тем мельче ячейки у тела. Уплотняем, если поверхность грубее
    # цели (как в TetGen-пути).
    if target_edge and _bt.surface_needs_refinement(body_pts, body_faces,
                                                    target_edge):
        _sr = _bt._load_surface_refine()
        if _sr is not None:
            try:
                # Бюджет граней — как в TetGen-пути: грубый STL + мелкий
                # шаг иначе взрывается до сотен тысяч граней.
                h_use, est, fitted = _sr.fit_refine_step(
                    body_pts, body_faces, target_edge,
                    refine_face_budget)
                if fitted:
                    log("   Внимание: шаг %.4f м дал бы ≈%d граней — "
                        "ограничиваю до %.4f м (≈%d граней), чтобы "
                        "объёмная сетка не строилась десятки минут"
                        % (target_edge, est, h_use,
                           _sr.estimate_refined_faces(body_pts, body_faces,
                                                      h_use)))
                v2, f2, info = _sr.refine_to_edge_length(
                    body_pts, body_faces, h_use,
                    max_faces=max_surface_faces)
                log("   Поверхность уплотнена до шага %.4f м: %d -> %d граней"
                    % (h_use, len(body_faces), len(f2)))
                body_pts, body_faces = v2, f2
            except Exception as e:
                log("   Внимание: уплотнить поверхность не удалось (%s), "
                    "строю по исходной триангуляции" % e)

    # Габариты расчётной области (те же, что у картезианского/TetGen-пути).
    bounds = domain.bounds if domain else _bt.farfield_bounds(body_min, body_max, margin)

    h_near, h_far, dist_far, sampling = _size_field_params(
        bounds, body_min, body_max, target_edge)

    # Шаг у тела должен повторять шаг ПОВЕРХНОСТИ: после изотропной
    # перестройки компонентов (remesh_components_for_bodyfit) ребро
    # поверхности ~0.55*target_edge. Если оставить поле крупнее
    # (target_edge=0.144 при рёбрах поверхности 0.079), объём у стенки
    # скачком удваивает размер в одном слое — тот «рваный» переход,
    # который валит MUSCL.
    h_surf = _bt._h_surf_from_target(target_edge)
    if h_surf is not None and h_surf > 0:
        h_near = min(h_near, h_surf)

    # Запись STL и вызов gmsh: пробрасываем источники тонкого поля.
    _gmsh_tmp = tempfile.NamedTemporaryFile(suffix=".stl", delete=False)
    _gmsh_tmp.close()
    try:
        _write_binary_stl(body_pts, body_faces, _gmsh_tmp.name)

        grid, body_keys, boundary_ratio = _gmsh_mesh(
            _gmsh_tmp.name, body_pts, body_faces, bounds,
            h_near, h_far, dist_far, sampling, log=log,
            thin_zones=thin_zones, h_thin=h_thin, domain=domain,
            single_body=len(body_meshes) == 1)
    except Exception as e:                              # pragma: no cover
        log("   Внимание: gmsh не построил сетку (%s: %s) — пробую TetGen."
            % (type(e).__name__, e))
        grid = None
    finally:
        try:
            os.remove(_gmsh_tmp.name)
        except OSError:
            pass

    if grid is None:
        return None

    # Постпроверка доли граней тела на границе.
    if boundary_ratio < min_recovery:
        log("   Внимание: на границу сетки вышло %.1f%% граней тела — "
            "gmsh-сетка дырявая, откат на TetGen."
            % (100.0 * boundary_ratio))
        return None

    recovery = boundary_ratio
    # Честная формулировка: это две разные величины. ``len(body_keys)`` —
    # число граней СЕТОЧНОЙ границы, лежащих на теле (их меньше входных,
    # если gmsh перестроил поверхность крупнее), а ``boundary_ratio`` —
    # ПОКРЫТИЕ входных граней тела гранями границы. Печатать «21544 из
    # 22898 (100.00%)» — прямым обманом пахнет: числа делятся не друг на
    # друга. Пишем раздельно.
    log("   Граней тела на границе сетки: %d (сеточных) из %d (входных); "
        "покрытие входных граней %.2f%%"
        % (len(body_keys), len(body_faces), 100.0 * boundary_ratio))
    return {"grid": grid,
            "body_facets": np.asarray(body_keys, dtype=np.int64)
            if len(body_keys) else np.zeros((0, 3), dtype=np.int64),
            "recovery": recovery,
            "bounds": bounds,
            "n_tets": int(grid.n_cells),
            # Плотная поверхность тела (union после ремешки): нужна
            # валидатору стенок. Облако вершин КОМПОНЕНТОВ может быть
            # редким (box-STL = 8 вершин) — расстояние до него не имеет
            # смысла (замер: пластина 65x19x1.5, «стенами» назвалась её
            # же поверхность).
            "body_pts": np.asarray(body_pts, dtype=float),
            "body_faces": np.asarray(body_faces, dtype=np.int64)}




def _iter_thin_zones(thin_zones):
    """Нормализует зоны тонких компонентов: (lo[3], hi[3], h).

    ``thin_zones`` — список троек (min, max, h) из
    remesh_components_for_bodyfit; tolerate битые записи. Генератор.
    """
    if not thin_zones:
        return
    for z in thin_zones:
        try:
            lo = np.asarray(z[0], dtype=float)
            hi = np.asarray(z[1], dtype=float)
            h = float(z[2])
        except Exception:
            continue
        if lo.shape == (3,) and hi.shape == (3,) and (hi >= lo).all() \
                and h > 0:
            yield lo, hi, h

def _select_thin_surface_tags(thin_zones, box_surf_tags, tol=0.0):
    """Теги 2D-сущностей тела, попадающие в зоны тонких компонентов.

    ``thin_zones`` — список пар (min,max) габаритов тонких компонентов
    (из remesh_components_for_bodyfit). Патч считается тонким, если его
    bbox (с допуском ``tol``) лежит внутри одной из зон. Патчи короба
    (``box_surf_tags``) не рассматриваются. Чистая логика без gmsh —
    тестируется с фейковыми bbox.
    """
    if not thin_zones:
        return []
    zones = []
    for z in thin_zones:
        try:
            lo = np.asarray(z[0], dtype=float)
            hi = np.asarray(z[1], dtype=float)
        except Exception:
            continue
        if lo.shape == (3,) and hi.shape == (3,) and (hi >= lo).all():
            zones.append((lo - tol, hi + tol))
    if not zones:
        return []
    import gmsh as _g
    tags = []
    for (d, t) in _g.model.getEntities(2):
        if d != 2 or t in box_surf_tags:
            continue
        bb = _g.model.getBoundingBox(2, t)
        lo = np.asarray(bb[0:3], dtype=float)
        hi = np.asarray(bb[3:6], dtype=float)
        for zlo, zhi in zones:
            if (lo >= zlo).all() and (hi <= zhi).all():
                tags.append(int(t))
                break
    return tags


def _gmsh_mesh(stl_path, body_pts, body_faces, bounds,
               h_near, h_far, dist_far, sampling, log=print,
               thin_zones=None, h_thin=None, domain=None, single_body=False):
    """Сам вызов gmsh: короб + embed тела + поле размера + generate(3).

    Возвращает ``(grid, body_keys, boundary_ratio)`` или бросает исключение.
    ``grid`` — pyvista.UnstructuredGrid (только наружные тетраэдры);
    ``body_keys`` — троек индексов узлов граней тела на границе;
    ``boundary_ratio`` — доля входных граней тела на границе.
    """
    import pyvista as pv
    x0, x1, y0, y1, z0, z1 = [float(b) for b in bounds]

    # gmsh при инициализации/работе регистрирует обработчик сигналов
    # (SIGINT/SIGTERM), а Python разрешает это только в ГЛАВНОМ потоке. Генерация
    # сетки идёт в фоновом QThread, поэтому gmsh без обхода падает с
    # "ValueError: signal only works in main thread of the main interpreter".
    # Временно подменяем signal.signal на заглушку на время сессии gmsh и
    # восстанавливаем в finally — gmsh считает, что обработчик установлен, а
    # в фоновом потоке он всё равно не работает.
    _orig_signal = signal.signal

    def _noop_signal(sig, handler):
        return handler

    signal.signal = _noop_signal
    try:
        gmsh.initialize()
        signal.signal = _noop_signal
        gmsh.option.setNumber("General.Terminal", 1)
        gmsh.option.setNumber("Mesh.Algorithm", 6)          # фронтальный (теты)
        # Гладкое поле Distance->Threshold задаёт размер в объёме само.
        # MeshSizeExtendFromBoundary=1 продлевает размер от граничных граней
        # STL (разного размера) внутрь и делает переход неровным — именно
        # такой «рваный» размер даёт растянутые ячейки и валит MUSCL. Ставим 0.
        try:
            gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0)
        except Exception:
            pass
        # Нижняя граница размера — не h_near, а половина самого мелкого
        # запрошенного масштаба (тонкое поле у пластин оперения). Иначе
        # MeshSizeMin «отсекает» мелкий размер поля, и у тонкой пластины
        # объём остаётся крупнее её толщины -> сливеры.
        try:
            _h_min = h_near
            for _z in _iter_thin_zones(thin_zones):
                _h_min = min(_h_min, _z[2])
            gmsh.option.setNumber("Mesh.MeshSizeMin", 0.5 * _h_min)
        except Exception:
            pass
        if domain and domain.shape != 'cube':
            h_far = min(h_far, domain.half[1] / 3)
        gmsh.option.setNumber("Mesh.MeshSizeMax", h_far)
        # Качество ячеек: без оптимизатора gmsh отдаёт сырой тетраэдральный
        # меш (Delaunay/фронтальный), и на телооблекающей поверхности с
        # мелкими тонкими элементами (ГО/ВО/руль, толщина ~0.084 м) в нём
        # много сливеров. Именно такие ячейки валят 2-й порядок SU2 (MUSCL)
        # с первой итерации (Residual > 10^20 при CFL даже 1.0). Включаем
        # встроенный оптимизатор качества — он улучшает внутренние ячейки,
        # сохраняя встроенную поверхность тела как есть.
        # On a single dense loft with elongated facets HXT can spend
        # minutes repeatedly trying to improve cells on fixed edges.
        # Keep HXT for generation and optimize explicitly in this case.
        bounded = False
        if single_body and len(body_faces) > 1000:
            tri = body_pts[body_faces]
            edges = np.linalg.norm(tri - np.roll(tri, 1, axis=1), axis=2)
            aspect = edges.max(axis=1) / np.maximum(edges.min(axis=1), 1e-12)
            bounded = np.percentile(aspect, 95) > 10
        gmsh.option.setNumber("Mesh.Optimize", 0 if bounded else 1)
        # 3D-алгоритм HXT (Mesh.Algorithm3D=10) вместо фронтального
        # Делоне (1). Замер на полном самолёте (Средняя, XZ-симметрия):
        # алгоритм 1 оставлял в грубой области ~300 тетраэдров почти
        # нулевого объёма (291 «ill-shaped tets», vol ~1e-51 при рёбрах
        # ~7 м); их последующее удаление как вырожденных рождает пустоты
        # в объёме, а стены пустот уходят в маркер airfoil ложной стенкой
        # (429 м2 в 25 м под самолётом => Cd=3.0, CL=-2.1, расходимость
        # второго порядка). HXT на тех же данных дал 2 вырожденных, оба
        # внутри тела (удаляются заливкой). Если старый gmsh значение
        # не примет — остаётся алгоритм по умолчанию, а остаточные
        # пустоты ловит защита на стадии маркеров.
        try:
            gmsh.option.setNumber("Mesh.Algorithm3D", 10)
        except Exception:
            pass
        gmsh.model.add("bodyfit_gmsh")

        # Расчётный короб.
        box = domain.occ(gmsh.model.occ) if domain else gmsh.model.occ.addBox(x0, y0, z0, x1 - x0, y1 - y0, z1 - z0)
        gmsh.model.occ.synchronize()
        box_vol = box

        # Поверхность тела -> отдельные 2D-сущности.
        gmsh.merge(stl_path)
        gmsh.model.occ.synchronize()
        # 2D-сущности, добавленные из STL (не принадлежащие коробу).
        box_surf_tags = set()
        for (d, t) in gmsh.model.getBoundary([(3, box_vol)], oriented=False):
            if d == 2:
                box_surf_tags.add(t)
        body_surf_tags = [t for (d, t) in gmsh.model.getEntities(2)
                          if d == 2 and t not in box_surf_tags]
        if not body_surf_tags:
            # Вся замкнутая оболочка может быть одной сущностью — берём всё,
            # что не является границами короба.
            body_surf_tags = [t for (d, t) in gmsh.model.getEntities(2)
                              if d == 2]

        # Встраиваем поверхность тела в объём короба: gmsh конформит сетку
        # этой границе (разделяя «снаружи» и «внутри» тела).
        gmsh.model.mesh.embed(2, body_surf_tags, 3, box_vol)

        # Поле размера: Distance (к телу) + Threshold (h_near -> h_far).
        dfield = gmsh.model.mesh.field.add("Distance")
        gmsh.model.mesh.field.setNumber(dfield, "Sampling", sampling)
        gmsh.model.mesh.field.setNumbers(dfield, "SurfacesList", body_surf_tags)
        tfield = gmsh.model.mesh.field.add("Threshold")
        gmsh.model.mesh.field.setNumber(tfield, "InField", dfield)
        gmsh.model.mesh.field.setNumber(tfield, "SizeMin", h_near)
        gmsh.model.mesh.field.setNumber(tfield, "SizeMax", h_far)
        gmsh.model.mesh.field.setNumber(tfield, "DistMin", h_near)
        gmsh.model.mesh.field.setNumber(tfield, "DistMax", dist_far)
        bg_field = tfield

        # Тонкое поле: у компонентов тоньше 3*h_near (пластины ГО/руля/
        # киля) объём должен быть мельче толщины пластины — иначе у стенки
        # рожаются тетраэдры-бритвы и второй порядок SU2 расходится с
        # первой итерации. Патчи поверхности тела отбираются по габаритам
        # тонких компонентов (thin_zones — пары (min,max) из
        # remesh_components_for_bodyfit), рост до h_far ускоренный: мелкое
        # нужно только в тонкой окрестности пластины.
        thin_fields = []
        for zone in _iter_thin_zones(thin_zones):
            zlo, zhi, zh = zone
            tags = _select_thin_surface_tags([(zlo, zhi)], box_surf_tags,
                                             tol=0.25 * h_near)
            if not tags or not zh or zh <= 0:
                continue
            dthin = gmsh.model.mesh.field.add("Distance")
            gmsh.model.mesh.field.setNumber(dthin, "Sampling", sampling)
            gmsh.model.mesh.field.setNumbers(dthin, "SurfacesList", tags)
            tthin = gmsh.model.mesh.field.add("Threshold")
            gmsh.model.mesh.field.setNumber(tthin, "InField", dthin)
            gmsh.model.mesh.field.setNumber(tthin, "SizeMin", zh)
            gmsh.model.mesh.field.setNumber(tthin, "SizeMax", h_far)
            gmsh.model.mesh.field.setNumber(tthin, "DistMin", zh)
            dist_thin = max(8.0 * zh, 0.1)
            gmsh.model.mesh.field.setNumber(tthin, "DistMax", dist_thin)
            thin_fields.append(tthin)
            log("   Поле размера: тонкая деталь -> %.4f м (на %.2f м)"
                % (zh, dist_thin))
        if thin_fields:
            try:
                fmin = gmsh.model.mesh.field.add("Min")
                gmsh.model.mesh.field.setNumbers(
                    fmin, "FieldsList", [tfield] + thin_fields)
                bg_field = fmin
            except Exception as e:                      # pragma: no cover
                log("   Внимание: тонкое поле размера не задано (%s: %s) — "
                    "используется только поле тела." % (type(e).__name__, e))
                bg_field = tfield
        gmsh.model.mesh.field.setAsBackgroundMesh(bg_field)

        # Генерируем объём.
        log("Gmsh: построение объёмной сетки")
        gmsh.model.mesh.generate(3)
        if bounded:
            log("Gmsh: оптимизация тетраэдров вдоль вытянутых граней")
            gmsh.model.mesh.optimize("", niter=3)

        # Достаём узлы и тетраэдры.
        node_tags, node_coords, _ = gmsh.model.mesh.getNodes()
        coords = np.asarray(node_coords, dtype=float).reshape(-1, 3)
        # getElements(dim, tag) -> (elementTypes, elementTags, nodeTags).
        elem_types, _, node_tags_list = gmsh.model.mesh.getElements(3)
        tets = []
        for et, ntl in zip(elem_types, node_tags_list):
            if int(et) == 4:            # 4 = тетраэдр
                arr = np.asarray(ntl, dtype=np.int64).reshape(-1, 4)
                # gmsh node tags are 1-based global; map to local 0-based.
                tets.append(arr)
        if not tets:
            raise RuntimeError("gmsh не создал тетраэдров")
        tet_tags_local = np.vstack(tets)
        # Сопоставляем глобальные теги узлов локальным индексам.
        node_tags = np.asarray(node_tags, dtype=np.int64)
        tag_to_local = {int(t): i for i, t in enumerate(node_tags)}
        tets_local = np.vectorize(lambda t: tag_to_local[int(t)])(
            tet_tags_local)
        tets_local = np.ascontiguousarray(tets_local, dtype=np.int64)

        # Нормали ориентации: gmsh выдаёт тетраэдры с согласованной
        # ориентацией; проверяем знаковый объём и разворачиваем вывернутые.
        points = coords
        e0 = points[tets_local[:, 1]] - points[tets_local[:, 0]]
        e1 = points[tets_local[:, 2]] - points[tets_local[:, 0]]
        e2 = points[tets_local[:, 3]] - points[tets_local[:, 0]]
        vol = np.einsum('ij,ij->i', e0, np.cross(e1, e2)) / 6.0
        inv = vol < 0
        if inv.any():
            tets_local[inv, 1], tets_local[inv, 2] = (
                tets_local[inv, 2].copy(), tets_local[inv, 1].copy())

        body_bbox = (np.asarray(body_pts).min(axis=0),
                     np.asarray(body_pts).max(axis=0))
        # Грани тела на границе наружной сетки: граничные грани, лежащие
        # на поверхности тела.
        tol = max(h_near, 1e-9) * _BODY_TOL_FRAC
        log("Gmsh: определение границ и внешнего объёма")
        body_keys = _faces_on_body(points, tets_local, body_pts, tol)
        if len(body_keys) == 0:
            raise RuntimeError("не найдены грани тела на границе сетки")
        body_face_keys = {tuple(int(x) for x in row) for row in body_keys}

        ext = _exterior_index(points, tets_local, body_face_keys, body_bbox,
                              body_pts, body_faces, log=log)
        if ext is None:
            raise RuntimeError("заливка не дала замкнутой стенки")

        ext_tets = tets_local[ext]
        used = np.unique(ext_tets.ravel())
        remap = np.full(len(points), -1, dtype=np.int64)
        remap[used] = np.arange(len(used))
        tets_new = remap[ext_tets]
        points_new = points[used]

        cells = np.hstack([np.full((len(tets_new), 1), 4, dtype=np.int64),
                           tets_new]).ravel()
        ctypes = np.full(len(tets_new), pv.CellType.TETRA, dtype=np.uint8)
        grid = pv.UnstructuredGrid(cells, ctypes, points_new)

        # Грани тела в координатах НАРУЖНОЙ сетки (входные индексы body_keys
        # — полной сетки, а dict потребляют в индексах наружной части).
        ext_bnd = _boundary_faces(tets_new)
        ext_bnd_set = {tuple(int(x) for x in r) for r in ext_bnd}
        body_keys_final = []
        for row in body_keys:
            r = tuple(sorted(int(remap[x]) for x in row))
            if all(v >= 0 for v in r) and r in ext_bnd_set:
                body_keys_final.append(r)
        body_keys = np.asarray(body_keys_final, dtype=np.int64) \
            if body_keys_final else np.zeros((0, 3), dtype=np.int64)

        # Покрытие: доля входных граней тела, попавших на границу наружной
        # сетки (для gmsh — покрытие, т.к. поверхность могла перестроиться).
        boundary_ratio = _coverage(points, tets_local, ext, body_pts,
                                   body_faces, tol)
        log("   Готово: gmsh-сетка %d тетраэдров, %d узлов" %
            (len(tets_new), len(used)))
        return grid, body_keys, boundary_ratio
    finally:
        signal.signal = _orig_signal
        try:
            gmsh.finalize()
        except Exception:                               # pragma: no cover
            pass

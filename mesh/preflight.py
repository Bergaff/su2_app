"""Geometry checks run inside the isolated mesh process."""
import numpy as np


def intersection(mesh):
    """First touching or crossing pair without a shared vertex, 1-based.

    Кандидаты собираются решёткой-бакетами на numpy: грань регистрируется
    во всех ячейках, которые накрывает её bbox, поэтому пара с
    пересекающимися bbox обязательно попадёт в общую ячейку. Раньше был
    vtkStaticCellLocator с извлечением IdList через генератор (4.8 млн
    вызовов GetId на самолёте) и по-граневые векторные фильтры —
    вместе ~4.5 с на 5 компонентах, теперь ~0.3 с.
    """
    from vtkmodules.vtkCommonDataModel import vtkTriangle
    from vtkmodules.vtkCommonCore import reference
    from vtkmodules.vtkFiltersGeneral import vtkIntersectionPolyDataFilter
    intersect = vtkIntersectionPolyDataFilter.TriangleTriangleIntersection
    coplanar, start, end, ids_out = reference(0), [0.]*3, [0.]*3, [0.]*2
    faces = np.asarray(mesh.faces).reshape(-1, 4)[:, 1:]
    tri = np.asarray(mesh.points, dtype=float)[faces]
    n = len(faces)
    if not n:
        return None
    lo, hi = tri.min(axis=1), tri.max(axis=1)
    exts = (hi - lo)
    cell = float(np.median(exts.max(axis=1)))
    if not cell > 0:
        cell = 1.0
    origin = lo.min(axis=0)
    ga = np.floor((lo - origin) / cell).astype(np.int64)
    gb = np.floor((hi - origin) / cell).astype(np.int64)
    buckets = {}
    for i in range(n):
        for x in range(ga[i, 0], gb[i, 0] + 1):
            for y in range(ga[i, 1], gb[i, 1] + 1):
                for z in range(ga[i, 2], gb[i, 2] + 1):
                    buckets.setdefault((x, y, z), []).append(i)
    pairs = set()
    for ids in buckets.values():
        if len(ids) < 2:
            continue
        for a in range(len(ids) - 1):
            fa = ids[a]
            for b in range(a + 1, len(ids)):
                fb = ids[b]
                pairs.add((fa, fb) if fa < fb else (fb, fa))
    if not pairs:
        return None
    P = np.array(sorted(pairs), dtype=np.int64)
    A, B = P[:, 0], P[:, 1]
    ok = ((hi[B] >= lo[A]) & (lo[B] <= hi[A])).all(axis=1)
    A, B = A[ok], B[ok]
    if not len(A):
        return None
    shared = (faces[A][:, :, None] == faces[B][:, None, :]).any(axis=(1, 2))
    A, B = A[~shared], B[~shared]
    if not len(A):
        return None
    # Дешёвый плоскостной отсев перед дорогими vtk-тестами: если все
    # вершины одного треугольника СТРОГО по одну сторону плоскости
    # другого (в любую сторону) — пересечение невозможно. На плотных
    # триангуляциях это убирает почти все диагональные пары-соседей.
    tol = 1e-12
    nA = np.cross(tri[A][:, 1] - tri[A][:, 0], tri[A][:, 2] - tri[A][:, 0])
    sA = np.einsum('pkj,pj->pk', tri[B] - tri[A][:, 0:1, :], nA)
    nB = np.cross(tri[B][:, 1] - tri[B][:, 0], tri[B][:, 2] - tri[B][:, 0])
    sB = np.einsum('pkj,pj->pk', tri[A] - tri[B][:, 0:1, :], nB)
    sep = ((sA > tol).all(axis=1) | (sA < -tol).all(axis=1)
           | (sB > tol).all(axis=1) | (sB < -tol).all(axis=1))
    A, B = A[~sep], B[~sep]
    for a, b in zip(A.tolist(), B.tolist()):
        if (vtkTriangle.TrianglesIntersect(*tri[a], *tri[b]) or
                intersect(*tri[a], *tri[b], coplanar, start, end, ids_out, 1e-10)):
            return a + 1, int(b) + 1
    return None


def rebuild(mesh, samples):
    """Approximate closed shell via a padded occupancy grid. Never edits the input."""
    import pyvista as pv
    lo, hi = np.array(mesh.bounds).reshape(3, 2).T
    pitch = float(max(hi-lo)) / samples
    if not pitch > 0 or not 64 <= samples <= 320:
        raise ValueError('Недопустимый размер растра')
    grid = pv.ImageData(dimensions=np.ceil((hi-lo)/pitch).astype(int)+6,
                        spacing=(pitch,)*3, origin=lo-2.5*pitch)
    mask = mesh.voxelize_binary_mask(reference_volume=grid)
    mask.point_data['occupancy'] = mask.active_scalars.astype(np.float32)
    mask.set_active_scalars('occupancy')
    shape = mask.gaussian_smooth(std_dev=.75, radius_factor=2).contour([.48], method='flying_edges').clean()
    if not shape.n_cells:
        raise ValueError('Оболочка пуста. Проверьте замкнутость STL.')
    shape = shape.connectivity('largest').extract_surface(algorithm='dataset_surface').triangulate()
    shape = shape.smooth_taubin(n_iter=20, pass_band=.08)
    if shape.n_open_edges or not shape.is_manifold:
        raise ValueError('Не удалось получить замкнутую оболочку.')
    return shape, pitch

"""Geometry checks run inside the isolated mesh process."""
import numpy as np


def intersection(mesh):
    """First touching or crossing pair without a shared vertex, 1-based."""
    from vtkmodules.vtkCommonCore import vtkIdList
    from vtkmodules.vtkCommonDataModel import vtkStaticCellLocator, vtkTriangle
    from vtkmodules.vtkCommonCore import reference
    from vtkmodules.vtkFiltersGeneral import vtkIntersectionPolyDataFilter
    intersect = vtkIntersectionPolyDataFilter.TriangleTriangleIntersection
    coplanar, start, end, ids_out = reference(0), [0.]*3, [0.]*3, [0.]*2
    locator = vtkStaticCellLocator()
    locator.SetDataSet(mesh)
    locator.BuildLocator()
    ids = vtkIdList()
    faces = np.asarray(mesh.faces).reshape(-1, 4)[:, 1:]
    tri = np.asarray(mesh.points, dtype=float)[faces]
    lo, hi = tri.min(axis=1), tri.max(axis=1)
    bounds = np.stack((lo, hi), axis=2).reshape(-1, 6)
    for i, box in enumerate(bounds):
        locator.FindCellsWithinBounds(box, ids)
        near = np.fromiter((ids.GetId(k) for k in range(ids.GetNumberOfIds())), dtype=int)
        near = near[near > i]
        near = near[((hi[near] >= lo[i]) & (lo[near] <= hi[i])).all(axis=1)]
        shared = (faces[near, :, None] == faces[i]).any(axis=(1, 2))
        for j in near[~shared]:
            if (vtkTriangle.TrianglesIntersect(*tri[i], *tri[j]) or
                    intersect(*tri[i], *tri[j], coplanar, start, end, ids_out, 1e-10)):
                return i+1, int(j)+1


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

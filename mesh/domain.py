"""Far-field geometry shared by OCC, TetGen and SU2 boundary tagging."""
from dataclasses import dataclass
import numpy as np


@dataclass
class Domain:
    shape: str
    center: np.ndarray
    half: np.ndarray

    @classmethod
    def create(cls, params, lo, hi):
        shape = params['shape']
        if shape not in ('cube', 'sphere', 'cylinder'):
            raise ValueError('Неизвестная форма области')
        center = (lo + hi) / 2
        span = float(max(hi-lo))
        length = float(params.get('length') or 8*span)
        radius = float(params.get('radius') or 4*span)
        half = np.full(3, length/2 if shape == 'cube' else radius)
        if shape == 'cylinder':
            half[0] = length/2
        obj = cls(shape, center, half)
        if not np.isfinite(half).all() or min(half) <= 0 or obj.level(hi) >= .9:
            raise ValueError('Слишком малая область. Увеличьте размеры, оставив более 10% запаса от центра до границы.')
        return obj

    def level(self, points):
        q = np.abs((points-self.center)/self.half)
        if self.shape == 'cube':
            return q.max(axis=-1)
        if self.shape == 'sphere':
            return np.linalg.norm(q, axis=-1)
        return np.maximum(q[..., 0], np.linalg.norm(q[..., 1:], axis=-1))

    @property
    def bounds(self):
        return tuple(np.stack([self.center-self.half, self.center+self.half], axis=1).ravel())

    def occ(self, model):
        if self.shape == 'sphere':
            return model.addSphere(*self.center, self.half[0])
        if self.shape == 'cylinder':
            x, y, z = self.center
            return model.addCylinder(x-self.half[0], y, z, 2*self.half[0], 0, 0, self.half[1])
        return model.addBox(*(self.center-self.half), *(2*self.half))

    def surface(self):
        import pyvista as pv
        if self.shape == 'sphere':
            mesh = pv.Icosphere(radius=self.half[0], center=self.center, nsub=3)
        else:
            mesh = pv.Cylinder(center=self.center, direction=(1,0,0),
                               height=2*self.half[0], radius=self.half[1], resolution=64)
        mesh = mesh.triangulate().clean()
        return np.asarray(mesh.points, dtype=float), mesh.faces.reshape(-1,4)[:,1:].copy()

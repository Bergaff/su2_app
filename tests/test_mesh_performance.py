"""Regression cases for meshing a single wing and the isolated retry."""
import unittest
from unittest.mock import patch
from tempfile import TemporaryDirectory
from pathlib import Path

import numpy as np
from mesh import isolated
from mesh.bodyfit_gmsh import _exterior_index
from mesh.gmsh_generator import _boundary_winding


class MeshPerformance(unittest.TestCase):
    def test_internal_faces_are_not_indexed(self):
        points = np.array([[0,0,0], [1,0,0], [0,1,0], [0,0,1], [0,0,-1]], float)
        cells = np.array([[0,1,2,3], [0,1,2,4]])
        boundary = _boundary_winding(cells, points)
        self.assertEqual(len(boundary), 6)
        self.assertNotIn((0,1,2), boundary)
        for key, face in boundary.items():
            a, b, c = points[face]
            self.assertGreater(np.dot(np.cross(b-a, c-a), a - points.mean(axis=0)), 0)

    def test_already_exterior_requires_closed_wall(self):
        wall = np.array([[0,1,2], [0,1,3], [0,2,3], [1,2,3]])
        pts = np.array([[0,0,0], [1,0,0], [0,1,0], [0,0,1],
                        [0,0,-8], [0,-8,0], [-8,0,0], [8,8,8]], float)
        cells = np.column_stack((wall, np.arange(4,8)))
        def exterior(faces):
            return _exterior_index(pts, cells, set(map(tuple, faces)),
                                   (np.zeros(3), np.ones(3)), pts[:4], faces)
        np.testing.assert_array_equal(exterior(wall), np.arange(4))
        self.assertIsNone(exterior(wall[:-1]))

    def test_retry_once_with_same_symmetry(self):
        with TemporaryDirectory() as folder:
            path = Path(folder)/'wing.stl'
            path.touch()
            job = dict(stl_paths=[str(path)], symmetry_planes=['xz:0.03'])
            self.assertTrue(isolated._can_retry(job))
            for options in [dict(quality_text='Точная (медленно)'), dict(domain={'shape':'cube'}),
                            dict(domain={'rebuild':220}), dict(stl_paths=[str(path)]*2)]:
                self.assertFalse(isolated._can_retry(dict(job, **options)))
            with patch.object(isolated, '_attempt', side_effect=[isolated._RETRY, (True, 'ok')]) as run:
                self.assertEqual(isolated.run_job(job, print, print, lambda: False), (True, 'ok'))
                self.assertEqual(run.call_args.args[0], dict(job, tetgen_only=True))
                self.assertFalse(run.call_args.args[-1])
                self.assertNotIn('tetgen_only', job)
            with patch.object(isolated, '_attempt', return_value=isolated._RETRY) as run:
                self.assertFalse(isolated.run_job(job, print, print, lambda: True)[0])
                self.assertEqual(run.call_count, 1)

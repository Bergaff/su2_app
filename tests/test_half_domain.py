"""Regression tests for the actual clipped volume and the GUI launch guard."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pyvista as pv

from mesh.gmsh_generator import _clip_half
from ui import main_window


class HalfDomain(unittest.TestCase):
    def test_planes(self):
        full = pv.ImageData(dimensions=(5, 5, 5), origin=(-2., -2., -2.)).to_tetrahedra()
        for spec, axis, offset in [('xz', 1, 0), ('yz', 0, 0), ('xy', 2, 0), ('xz:0.25', 1, .25)]:
            with self.subTest(spec=spec):
                cut = _clip_half(full, spec)
                self.assertAlmostEqual(cut.points[:, axis].min(), offset)
                self.assertAlmostEqual(abs(cut.volume), (2-offset)*16)
                self.assertTrue(np.all(cut.celltypes == pv.CellType.TETRA))
        self.assertAlmostEqual(abs(_clip_half(_clip_half(full, 'xz'), 'xy').volume), 16)
        with self.assertRaises(ValueError):
            _clip_half(full, 'xz:-5')

    def test_required_markers(self):
        window = SimpleNamespace(get_symmetry_planes=lambda: ['xz'])
        with TemporaryDirectory() as folder:
            path = Path(folder)/'mesh.su2'
            base = '%' * 5100 + '\nNPOIN= 2\n0 0 0 0\n1 1 1 1\nMARKER_TAG= airfoil\nMARKER_ELEMS= 4\nMARKER_TAG= farfield\nMARKER_ELEMS= 8\n'
            with patch.object(main_window, 'MESH_FILE', str(path)):
                for tag, count, ok in [('', 0, False), ('xy', 4, False),
                                       ('xz', 0, False), ('xz', 8, True)]:
                    path.write_text(base + (f'MARKER_TAG= symmetry_{tag}\nMARKER_ELEMS= {count}\n' if tag else ''))
                    valid, message = main_window.MainWindow._validate_mesh_file(window)
                    self.assertEqual(valid, ok, message)
                path.write_text(path.read_text().replace("0 0 0 0", "0 -1 0 0"))
                self.assertFalse(main_window.MainWindow._validate_mesh_file(window)[0])

    def test_collapse_keeps_cut_and_intersection(self):
        from mesh.gmsh_generator import _collapse_target, _cut_constraints
        pts = np.array([[1., .00005, 1.], [1., 0., 1.], [1., 0., .25], [1., .00005, .25]])
        mask = _cut_constraints(pts, ["xz", "xy:0.25"])
        for a, b in [(0, 1), (1, 0)]:
            self.assertEqual(_collapse_target(mask, a, b), (1, 0))
        self.assertEqual(_collapse_target(mask, 1, 2), (2, 1))
        self.assertIsNone(_collapse_target(mask, 1, 3))

    def test_near_plane_vertex(self):
        grid = pv.ImageData(dimensions=(5, 5, 5), origin=(-2., -2., -2.)).to_tetrahedra()
        grid.points[np.all(grid.points == 0, axis=1), 1] = .00008
        half = _clip_half(grid, "xz").clean()
        self.assertAlmostEqual(abs(half.volume), 32.)
        self.assertFalse(np.any((half.points[:, 1] > 0) & (half.points[:, 1] < .001)))

    def test_import_cannot_spawn_extra_wing(self):
        ready = main_window.MainWindow._optimization_ready
        body = {"role": "other"}
        window = SimpleNamespace(bodies=[body])
        with patch.object(main_window.QMessageBox, "warning"):
            self.assertFalse(ready(window))
            body.update(role="wing")
            self.assertFalse(ready(window))
            body.update(wing_generated=True)
            self.assertTrue(ready(window))
            body.update(pose=np.diag([1., -1., 1., 1.]))
            self.assertFalse(ready(window))

    def test_best_does_not_start_another_worker(self):
        from unittest.mock import Mock
        window = Mock()
        params = dict(span=4., chord_root=1., chord_tip=.6, sweep=3.)
        for key in ("span", "chord_root", "chord_tip"):
            getattr(window, "w_"+key).value.return_value = params[key]
        self.assertTrue(main_window.MainWindow._show_best_wing(window, params))
        window._apply_opt_wing.assert_called_once_with(params)
        window.invalidate_mesh.assert_called_once()
        window._rebuild_mesh_for_optimization.assert_not_called()

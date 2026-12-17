import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pyvista as pv
from mesh import gmsh_generator as gen
from mesh.domain import Domain
from mesh.preflight import intersection, rebuild
from mesh.isolated import run_job
from ui.model_tools import snapped


class ModelToolsTest(unittest.TestCase):
    def test_move_and_turn(self):
        mat = np.eye(4)
        mat[0,3] = -.026
        self.assertAlmostEqual(snapped(mat,np.zeros(3),.01,5)[0,3],-.03)
        mat[:2,:2] = [[0,-1],[1,0]]
        center = np.array([4.,1.,0.])
        turn = snapped(mat,center,.01,15)
        np.testing.assert_allclose(turn @ [5,1,0,1],[4,2,0,1],atol=1e-8)

    def test_crossed_faces(self):
        mesh = pv.PolyData(np.array([[0,0,0],[1,0,0],[0,1,0],
                                    [.1,.1,-1],[.1,.1,1],[.2,.2,0.]],float),
                           [3,0,1,2,3,3,4,5])
        self.assertEqual(intersection(mesh),(1,2))
        self.assertIsNone(intersection(pv.Cube().triangulate()))

    def test_shell_keeps_original(self):
        mesh = pv.Sphere()
        before = mesh.points.copy()
        shell, pitch = rebuild(mesh,64)
        self.assertEqual(shell.n_open_edges,0)
        self.assertAlmostEqual(pitch,1/64)
        np.testing.assert_equal(before,mesh.points)

    def test_farfield(self):
        center = np.array([3.,0.,-1.])
        for shape in ('cube','sphere','cylinder'):
            domain = Domain.create(dict(shape=shape,radius=5,length=12),center-1,center+1)
            self.assertEqual(domain.level(center),0)
            if shape!='cube':
                points, faces = domain.surface()
                np.testing.assert_allclose(domain.level(points),1,atol=1e-6)
                self.assertGreater(len(faces),0)
            with self.assertRaises(ValueError):
                Domain.create(dict(shape=shape,radius=1,length=1),center-1,center+1)

    def test_abnormal_exit_keeps_previous_mesh(self):
        import subprocess
        import sys
        spawn = subprocess.Popen
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)/'mesh.su2'
            dest.write_text('previous')
            def fail(cmd,**kwargs):
                return spawn([sys.executable,'-c','import os; os._exit(37)'],**kwargs)
            with patch.object(gen,'MESH_FILE',str(dest)), patch('app_logging.log_dir',return_value=tmp), \
                 patch.object(subprocess,'Popen',side_effect=fail):
                ok,msg = run_job(dict(stl_paths=[]),print,print,lambda:False)
            self.assertFalse(ok)
            self.assertIn('0x00000025',msg)
            self.assertEqual(dest.read_text(),'previous')
            self.assertTrue(list(Path(tmp).glob('mesh-*.log')))

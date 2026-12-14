import unittest
import numpy as np
import pyvista as pv
from postprocessing.fields import delta_cp, flow_fields, span_distribution, volume_view


class FlowSeries(unittest.TestCase):
    def test_nodal_delta(self):
        points = np.eye(3)
        a, b = pv.PolyData(points), pv.PolyData(points[::-1].copy())
        a["Pressure_Coefficient"] = np.array([1., 2., 3.])
        b["Cp"] = np.array([4., 1., 0.])
        flow_fields(a)
        np.testing.assert_allclose(delta_cp(a,b), [-1,-1,1])
        b.points[0,0] += .01
        with self.assertRaises(ValueError):
            delta_cp(a,b)

    def test_viscous_only_with_data(self):
        mesh = pv.PolyData(np.eye(3))
        self.assertNotIn("y+", flow_fields(mesh))
        mesh["Y_Plus"] = np.arange(3)
        mesh["Skin_Friction_Coefficient"] = np.tile([.003,.004,0],(3,1))
        flow_fields(mesh)
        np.testing.assert_allclose(mesh["Cf"],.005)
        np.testing.assert_allclose(mesh["y+"],[0,1,2])

    def test_rotation_and_wake(self):
        mesh = pv.ImageData(dimensions=(6,6,6))
        x,y,z = mesh.points.T
        mesh["Velocity"] = np.c_[-y,x,0*z]
        mesh["Pressure"] = 2*x
        def display(mode,level=3):
            return volume_view(mesh,mode,"y",1.5,level,10)[0]
        np.testing.assert_allclose(display("Завихренность")["Vorticity"][:,2],2)
        wake=display("След по X")
        np.testing.assert_allclose(wake["Ux deficit"],10+wake.points[:,1])
        np.testing.assert_allclose(display("Изобара").points[:,0],1.5)
        self.assertGreater(display("Изоскорость").n_cells,0)
        with self.assertRaises(ValueError):
            display("Изобара",30)

    def test_strip_load(self):
        y = np.array([0.,1.,1.5])
        x, q = span_distribution(y,np.array([25.,5.,0.]))
        np.testing.assert_allclose(q,[20.,10.])
        self.assertAlmostEqual(np.dot(np.diff(y),q),25.)


if __name__ == "__main__":
    unittest.main()

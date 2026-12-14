import unittest
import numpy as np
import pyvista as pv
from postprocessing.fields import flow_fields, section


class FlowMaps(unittest.TestCase):
    def test_nodes_and_cells(self):
        for kind in ("point_data", "cell_data"):
            grid = pv.ImageData(dimensions=(3, 3, 3))
            data = getattr(grid, kind)
            size = grid.n_points if kind == "point_data" else grid.n_cells
            data["Velocity"] = np.tile([3., 4., 0.], (size, 1))
            self.assertNotIn("DynamicPressure", flow_fields(grid))
            data["Density"] = np.full(size, 1.2)
            data["Ux"] = np.full(size, 7.)
            self.assertIn("DynamicPressure", flow_fields(grid))
            for key, value in zip(("Ux", "Uy", "Uz", "DynamicPressure"), (7, 4, 0, 15)):
                np.testing.assert_allclose(data[key], value)

    def test_cut_before_squaring(self):
        grid = pv.ImageData(dimensions=(3, 3, 3))
        grid["Velocity"] = grid.points.copy()
        grid["Density"] = np.ones(grid.n_points)
        cut = section(grid, "x", .5)
        flow_fields(cut)
        np.testing.assert_allclose(cut["DynamicPressure"], .5 * np.sum(cut.points**2, axis=1))
        self.assertNotIn("DynamicPressure", grid.array_names)


if __name__ == "__main__":
    unittest.main()

"""Проверки разрезного крыла, физики режимов и MCP-контракта (без SU2)."""
import ast
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class FlapGeometry(unittest.TestCase):
    def test_closed_split_wing_and_volume(self):
        import trimesh
        from geometry.flap_system import generate_split_wing
        from geometry.generators import generate_wing_mesh
        args = (4, 1, .8, 0, 0, '0012')
        original, _ = generate_wing_mesh(*args, 0, 0, 0)
        wing, flaps = generate_split_wing(*args, gap=.005, radius=.001,
                                          min_te=.004)
        def volume(mesh):
            t = trimesh.Trimesh(vertices=mesh.points,
                                faces=mesh.faces.reshape(-1, 4)[:, 1:])
            self.assertTrue(t.is_watertight and t.is_volume)
            return t.volume
        full_volume = volume(original)
        self.assertEqual(len(flaps), 2)
        self.assertLess(volume(wing), full_volume)
        self.assertLess(abs(volume(wing)+sum(map(volume, flaps))-full_volume),
                        full_volume*.03)
        # Не просто приклеенная панель поверх цельного крыла.
        self.assertGreater(full_volume-volume(wing), .005)

    def test_states_and_invalid_motion(self):
        from geometry.flap_system import generate_split_wing
        args = (4, 1, .8, 0, 0, '0012')
        _, stowed = generate_split_wing(*args, deflection=0)
        _, deployed = generate_split_wing(*args, deflection=25,
                                          kind='slotted', slide=.06)
        self.assertNotAlmostEqual(float(stowed[0].bounds[4]),
                                  float(deployed[0].bounds[4]))
        with self.assertRaises(ValueError):
            generate_split_wing(*args, kind='plain', slide=.05)
        with self.assertRaises(ValueError):
            generate_split_wing(*args, gap=.00001)

    def test_kink_stays_volume_after_stl_roundtrip(self):
        import tempfile
        import pyvista as pv
        from geometry.flap_system import generate_split_wing
        from geometry.solid_union import _as_trimesh, union_to_polydata
        wing, flaps = generate_split_wing(9.02, 1.44, .58, 12, 2,
            'NACA2412', radius=.0005, deflection=15, kind='slotted',
            slide=.06, kink=.4, kink_chord=.95, sweep_outer=8)
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d)/'wing.stl')
            wing.save(path)
            loaded = pv.read(path)
            self.assertTrue(_as_trimesh(loaded).is_volume)
            combined = union_to_polydata([loaded]+flaps, log=lambda *_: None)
            self.assertIsNotNone(combined)
            self.assertEqual(combined.n_open_edges, 0)

    def test_minimum_te(self):
        from physics.airfoils import generate_naca4_section
        x, z = generate_naca4_section(1, '0012', min_te_thickness=.008)
        self.assertAlmostEqual(abs(z[0]-z[-1]), .008, places=5)
        x, z = generate_naca4_section(1, '0012')
        self.assertGreater(abs(z[0]-z[-1]), .002)


class FlightRegimes(unittest.TestCase):
    def test_speed_mass_and_point_roundtrip(self):
        from optimization.multipoint import FlightPoint
        from optimization.flight_targets import point_physics, required_cl
        p = FlightPoint(speed_m_s=250/3.6, altitude_m=0,
                        mass_kg=500, flap_angle=10, flap_kind='slotted')
        self.assertEqual(FlightPoint.from_dict(p.to_dict()), p)
        base = {'speed': 10, 'altitude': 3000}
        physics = point_physics(base, p)
        self.assertAlmostEqual(physics['speed'], 69.4444444, places=5)
        self.assertAlmostEqual(physics['altitude'], 0)
        target = required_cl(p.mass_kg, physics, 5)
        self.assertAlmostEqual(target, 500*9.80665/
                               (.5*physics['rho']*(250/3.6)**2*5))
        self.assertLess(required_cl(500, point_physics(base,
                            FlightPoint(speed_m_s=800/3.6, altitude_m=0)), 5), target)

    def test_mcp_handlers_have_bound_signature(self):
        from mcp.server import TOOL_REGISTRY
        tree = ast.parse((ROOT/'ui/main_window.py').read_text())
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef)
                   and n.name == 'MainWindow')
        methods = {n.name: n for n in cls.body if isinstance(n, ast.FunctionDef)}
        for tool in TOOL_REGISTRY:
            with self.subTest(tool=tool):
                node = methods.get('_mcp_'+tool)
                self.assertIsNotNone(node)
                self.assertGreaterEqual(len(node.args.args), 2)
                self.assertEqual(node.args.args[0].arg, 'self')


if __name__ == '__main__':
    unittest.main()

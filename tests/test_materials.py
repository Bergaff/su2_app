import tempfile
import unittest
from pathlib import Path

import numpy as np
import pyvista as pv

from geometry.materials import estimate, obj_material, step_materials
from geometry.generators import cad_detect_units, cad_split_to_stl


class MaterialTests(unittest.TestCase):
    def test_mass_and_centroid(self):
        mesh = pv.Cube().triangulate().clean()
        mesh.points = mesh.points.astype(float)*.1 + [2., 3., 4.]
        body = dict(mesh=mesh, material=dict(density=2780))
        mass, center, _ = estimate(body)
        self.assertAlmostEqual(mass, 2.78)
        np.testing.assert_allclose(center, [2., 3., 4.])
        mesh.points *= 2
        self.assertAlmostEqual(estimate(body)[0], 8*mass)
        body['mesh'] = pv.Plane().triangulate()
        self.assertIsNone(estimate(body)[0])

    def test_obj(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'test.obj'
            path.write_text('usemtl PLA\nf 1 2 3\n')
            self.assertEqual(obj_material(path)['density'], 1240)
            path.write_text('usemtl PLA\nf 1 2 3\nusemtl ABS\nf 2 3 4\n')
            self.assertIsNone(obj_material(path))

    def test_step_physical_density_overrides_library(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'test.stp'
            path.write_text("""
#1 = PRODUCT('id','Wing','',(#12));
#2 = PRODUCT_DEFINITION_FORMATION('','',#1);
#3 = PRODUCT_DEFINITION('design','',#2,#9);
#4 = PROPERTY_DEFINITION('material property','',#3);
#5 = PROPERTY_DEFINITION_REPRESENTATION(#4,#6);
#6 = REPRESENTATION('material name',(#7),#10);
#7 = DESCRIPTIVE_REPRESENTATION_ITEM('material name','Steel');
#8 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT($,.METRE.) );
""")
            self.assertEqual(cad_detect_units(path), ('м', 1.))
            self.assertEqual(step_materials(path)['Wing']['density'], 7850)
            with path.open('a') as stream:
                stream.write("""
#11 = PROPERTY_DEFINITION_REPRESENTATION(#4,#13);
#13 = REPRESENTATION('density',(#14),#10);
#14 = MEASURE_REPRESENTATION_ITEM('density',MASS_DENSITY_MEASURE(7.9),#15);
#15 = DERIVED_UNIT((#16,#17));
#16 = DERIVED_UNIT_ELEMENT(#18,1.);
#17 = DERIVED_UNIT_ELEMENT(#19,-3.);
#18 = ( MASS_UNIT() NAMED_UNIT(*) SI_UNIT($,.GRAM.) );
#19 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.CENTI.,.METRE.) );
""")
            self.assertAlmostEqual(step_materials(path)['']['density'], 7900)

    def test_split_assembly(self):
        try:
            import gmsh
        except (ImportError, OSError):
            self.skipTest('Gmsh unavailable')
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder)/'boxes.step')
            gmsh.initialize()
            try:
                gmsh.model.occ.addBox(0,0,0,100,100,100)
                gmsh.model.occ.addBox(200,0,0,200,100,100)
                gmsh.model.occ.synchronize()
                gmsh.write(path)
            finally:
                gmsh.finalize()
            parts = cad_split_to_stl(path, folder, scale=.001)
            volumes = sorted(pv.read(p['stl']).volume for p in parts)
            np.testing.assert_allclose(volumes, [.001, .002], rtol=1e-5)

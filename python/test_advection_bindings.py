"""Run against the freshly built physics_vfx extension."""
import tempfile
from pathlib import Path
import unittest
import physics_vfx as fx


class AdvectionBindingTests(unittest.TestCase):
    def test_two_steps_keep_density_and_velocity_history(self):
        origin = fx.Vector(-2, -2, -2)
        lo, hi = origin, fx.Vector(2, 2, 2)
        density = fx.isf_sphere(fx.Vector(0, 0, 0), 0.5)
        velocity = fx.make_constant(fx.Vector(1, 0, 0))
        velocity = fx.project_advection_velocity(velocity, origin, 16, 16, 16, 0.25)
        for _ in range(2):
            cm = fx.make_stamped_advection_map(velocity, 0.1, 3, lo, hi, 0.25)
            density = fx.make_warp_field(density, cm)
            velocity = fx.project_advection_velocity(
                fx.make_warp_field(velocity, cm), origin, 16, 16, 16, 0.25)
        self.assertAlmostEqual(density.eval(fx.Vector(0.2, 0, 0)), -0.5, places=4)
        self.assertAlmostEqual(velocity.eval(fx.Vector(0, 0, 0)).x, 1, places=5)

    def test_named_openvdb_scalar_and_vector_grids(self):
        density = fx.FloatGrid(0.25, 0)
        color = fx.ColorGrid(0.25)
        density.set_value(0, 0, 0, 2.0)
        color.set_value(0, 0, 0, fx.Color(1, 2, 3))
        with tempfile.TemporaryDirectory() as tmp:
            filename = str(Path(tmp) / 'fields.vdb')
            fx.save_wisp_grids(density, color, filename)
            loaded_density = fx.load_named_float_grid(filename, 'density')
            loaded_vector = fx.load_named_vector_grid(filename, 'color')
            self.assertAlmostEqual(loaded_density.get_value(0, 0, 0), 2)
            value = fx.make_vector_grid_field(loaded_vector).eval(fx.Vector(0, 0, 0))
            self.assertEqual((value.x, value.y, value.z), (1, 2, 3))
            with self.assertRaises(RuntimeError):
                fx.load_named_vector_grid(filename, 'density')

    def test_clip_preserves_negative_density_outside_collider(self):
        density = fx.make_constant(-0.2)
        collider = fx.isf_sphere(fx.Vector(0, 0, 0), 0.5)
        clipped = fx.clip_advection_field(density, collider, fx.Vector(-2,-2,-2), fx.Vector(2,2,2), True)
        self.assertEqual(clipped.eval(fx.Vector(0,0,0)), 0)
        self.assertAlmostEqual(clipped.eval(fx.Vector(0.51,0,0)), -0.2, places=6)
        self.assertEqual(clipped.eval(fx.Vector(3,0,0)), 0)


if __name__ == '__main__': unittest.main()

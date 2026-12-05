"""Run against the freshly built physics_vfx extension."""
import tempfile
from pathlib import Path
import unittest
import physics_vfx as fx


class AdvectionBindingTests(unittest.TestCase):
    def test_scale_density_values_changes_density_without_changing_coordinates(self):
        sphere = fx.isf_sphere(fx.Vector(0, 0, 0), 1.0)
        source = fx.negate(fx.mask(sphere))
        scaled = fx.scale_density_values(source, 0.1)
        self.assertAlmostEqual(scaled.eval(fx.Vector(0, 0, 0)), -0.1, places=6)
        self.assertAlmostEqual(scaled.eval(fx.Vector(0.9, 0, 0)), -0.1, places=6)
        self.assertEqual(scaled.eval(fx.Vector(2, 0, 0)), 0)
        with self.assertRaises(ValueError): fx.scale_density_values(source, -1)
    def test_checkpoint_restores_periodic_velocity_and_map(self):
        origin = fx.Vector(-1, -1, -1)
        hi = fx.Vector(1, 1, 1)
        velocity = fx.make_advection_velocity(fx.FSVals(0.5, 3, fx.Vector(0, 0, 0), 1, 2), fx.Vector(0, -2, 0), 0.3)
        projected = fx.project_advection_velocity(velocity, origin, 8, 8, 8, 0.25)
        grid = fx.make_advection_map_grid(projected, 0.1, 3, origin, hi, 0.25)
        original_map = fx.advection_map_from_grid(grid)
        with tempfile.TemporaryDirectory() as tmp:
            vel_file, map_file = str(Path(tmp) / 'velocity.bin'), str(Path(tmp) / 'map.vdb')
            fx.save_advection_velocity(projected, origin, 8, 8, 8, 0.25, vel_file)
            fx.save_advection_map_grid(grid, map_file)
            restored = fx.load_advection_velocity(origin, 8, 8, 8, 0.25, vel_file)
            restored_map = fx.advection_map_from_grid(fx.load_named_vector_grid(map_file, 'advection_map'))
            for p in (fx.Vector(0.13, 0.21, -0.17), fx.Vector(1.13, -1.2, 2.8)):
                a, b = projected.eval(p), restored.eval(p)
                c, d = original_map.eval(p), restored_map.eval(p)
                for name in ('x', 'y', 'z'):
                    self.assertAlmostEqual(getattr(a, name), getattr(b, name), places=6)
                    self.assertAlmostEqual(getattr(c, name), getattr(d, name), places=6)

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

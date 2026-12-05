"""Advection replay, frame and scene-graph contracts without Houdini or OpenUSD."""
import unittest
import tempfile
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from test_usd_sphere_stub import fixture, Prim


class AdvectionSceneTests(unittest.TestCase):
    def setUp(self):
        self.module, *_ = fixture()
        fx = self.module.fx
        fx.CollisionBoundaryMode = SimpleNamespace(FreeSlip='free', NoSlip='no')
        fx.FSVals = lambda *args: ('noise', args)
        fx.make_advection_velocity = lambda *args: ('initial', args)
        fx.clip_advection_field = lambda field, collision, lo, hi, is_density: ('clip', field, collision, is_density)
        fx.make_warp_field = lambda field, cm: ('warp', field, cm)
        self.projects, self.maps = [], []
        def project(field, origin, nx, ny, nz, voxel, collision, iterations, boundary):
            result = ('projected', len(self.projects), field)
            self.projects.append((field, origin, (nx, ny, nz), voxel, collision, iterations, boundary, result))
            return result
        def make_map(velocity, dt, steps, lo, hi, voxel):
            result = ('cm', len(self.maps))
            self.maps.append((velocity, dt, steps, lo, hi, voxel, result))
            return result
        fx.project_advection_velocity = project
        fx.make_stamped_advection_map = make_map
        self.velocity = Prim(None, '/v', {'pbvfx:velocityKind': 'perlin'})
        self.input = Prim(None, '/density', {'pbvfx:stampVoxelSize': 0.2})
        self.prim = Prim(None, '/adv', {'pbvfx:velocityInput': ['/v'],
            'pbvfx:advectionFrame': 3, 'pbvfx:advectionStartFrame': 1,
            'pbvfx:advectionVelocityVoxel': 0.5, 'pbvfx:advectionBoundary': 'free_slip'})
        self.stage = SimpleNamespace(GetPrimAtPath=lambda p: {'/v': self.velocity, '/density': self.input}.get(str(p)),
                                     GetTimeCodesPerSecond=lambda: 24.0)
        self.source = self.module.SceneObject('/density', 'wisp', 'density0', 'white', (1,1,1),
                                             is_density=True, color_field='color0', color_is_uniform=False)
        self.settings = SimpleNamespace(density_voxel_size=0.1)

    def test_each_frame_replays_previous_velocity_density_and_color(self):
        result = self.module._run_advection(self.stage, self.prim, self.source, None, self.settings, 1.0, None)
        self.assertEqual(len(self.projects), 3) # initial + one projection per step
        self.assertEqual(len(self.maps), 2)
        self.assertEqual(self.maps[0][0], self.projects[0][-1])
        self.assertEqual(self.projects[1][0], ('warp', self.projects[0][-1], self.maps[0][-1]))
        self.assertEqual(self.maps[1][0], self.projects[1][-1])
        self.assertEqual(self.projects[2][0], ('warp', self.projects[1][-1], self.maps[1][-1]))
        self.assertEqual(self.maps[0][5], 0.2) # selected density override
        self.assertAlmostEqual(self.maps[0][1], 1/24)
        self.assertEqual(self.projects[0][2], (8, 8, 8))
        self.assertEqual(self.projects[0][6], 'free')
        self.assertTrue(result.is_density)
        self.assertEqual(result.color_field, ('warp', ('warp', 'color0', self.maps[0][-1]), self.maps[1][-1]))
        self.assertEqual(result.field[1][2], self.maps[1][-1])

    def test_start_frame_and_explicit_cm_override(self):
        self.prim.values['pbvfx:advectionFrame'] = 1
        self.prim.values['pbvfx:advectionCMVoxel'] = 0.35
        self.module._run_advection(self.stage, self.prim, self.source, None, self.settings, 1.0, None)
        self.assertEqual(len(self.maps), 0)
        self.assertEqual(len(self.projects), 1)
        self.prim.values['pbvfx:advectionFrame'] = 2
        self.module._run_advection(self.stage, self.prim, self.source, None, self.settings, 1.0, None)
        self.assertEqual(self.maps[0][5], 0.35)
        # Replay is independent of the previous call; no prior result is reused.
        self.assertEqual(self.projects[1][0][0], 'initial')

    def test_substeps_boundary_and_grid_validation(self):
        self.prim.values.update({'pbvfx:advectionFrame': 2, 'pbvfx:advectionSubsteps': 2,
                                 'pbvfx:advectionBoundary': 'no_slip'})
        collider = self.module.SceneObject('/collider', 'plane', 'solid', 'white', (1,1,1))
        self.module._run_advection(self.stage, self.prim, self.source, collider, self.settings, 1.0, None)
        self.assertEqual(len(self.maps), 2)
        self.assertAlmostEqual(self.maps[0][1], 1/48)
        self.assertEqual(self.projects[0][4], 'solid')
        self.assertEqual(self.projects[0][6], 'no')
        self.prim.values['pbvfx:advectionBoundsMax'] = (-3, 2, 2)
        with self.assertRaises(ValueError):
            self.module._run_advection(self.stage, self.prim, self.source, collider, self.settings, 1.0, None)

    def test_cache_reuses_steps_resumes_and_recovers_from_corruption(self):
        fx = self.module.fx
        def make_grid(*args):
            return list(fx.make_stamped_advection_map(*args))
        fx.make_advection_map_grid = make_grid
        fx.advection_map_from_grid = lambda grid: tuple(grid)
        def save_json(value, filename):
            Path(filename).write_text(json.dumps(value))
        fx.save_advection_map_grid = save_json
        fx.load_named_vector_grid = lambda filename, name: json.loads(Path(filename).read_text())
        fx.save_advection_velocity = lambda value, origin, nx, ny, nz, vs, filename: save_json(value, filename)
        fx.load_advection_velocity = lambda origin, nx, ny, nz, vs, filename: json.loads(Path(filename).read_text())
        with tempfile.TemporaryDirectory() as tmp, patch.object(self.module, '_advection_cache_key', return_value='test'):
            self.prim.values.update({'pbvfx:advectionCacheEnabled': True, 'pbvfx:advectionCacheDirectory': tmp})
            initial = self.module._run_advection(self.stage, self.prim, self.source, None, self.settings, 1.0, None)
            self.assertEqual((len(self.projects), len(self.maps)), (3, 2))
            repeated = self.module._run_advection(self.stage, self.prim, self.source, None, self.settings, 1.0, None)
            self.assertEqual((len(self.projects), len(self.maps)), (3, 2))
            self.assertEqual(initial.field, repeated.field)
            self.assertEqual(initial.color_field, repeated.color_field)
            self.prim.values['pbvfx:advectionFrame'] = 4
            self.module._run_advection(self.stage, self.prim, self.source, None, self.settings, 1.0, None)
            self.assertEqual((len(self.projects), len(self.maps)), (4, 3))
            step2 = next(Path(tmp).rglob('step_00000002.vdb'))
            step2.write_bytes(b'corrupt')
            self.module._run_advection(self.stage, self.prim, self.source, None, self.settings, 1.0, None)
            self.assertEqual((len(self.projects), len(self.maps)), (6, 5))
            self.assertIsNotNone(self.module._advection_read_step(str(step2.parent), 2))

    def test_scene_consumes_source_and_optional_collider(self):
        prims = [self.input, self.velocity,
                 Prim(None, '/collider', {'pbvfx:field_type': 'infinite_plane'}),
                 Prim(None, '/adv', {'pbvfx:operation': 'advect', 'pbvfx:inputs': ['/density'],
                                     'pbvfx:velocityInput': ['/v'], 'pbvfx:collisionInput': ['/collider']})]
        stage = SimpleNamespace(Traverse=lambda: prims, GetPrimAtPath=lambda p: next((x for x in prims if x.path == str(p)), None))
        density_obj = self.module.SceneObject('/density', 'sphere', 'rho', 'white', (1,1,1), bounds_min=(-1,)*3, bounds_max=(1,)*3)
        solid_obj = self.module.SceneObject('/collider', 'plane', 'solid', 'white', (1,1,1))
        output = self.module.SceneObject('/adv', 'advect', 'result', 'white', (1,1,1), bounds_min=(-2,)*3, bounds_max=(2,)*3)
        with patch.object(self.module, '_unit_scale', return_value=1), \
             patch.object(self.module, '_build_wisp_objects', return_value={}), \
             patch.object(self.module, 'get_isf_object', side_effect=lambda p, *a: density_obj if p.path == '/density' else None), \
             patch.object(self.module, 'get_infinite_plane_object', return_value=solid_obj), \
             patch.object(self.module, '_prepare_object', side_effect=lambda p, obj, *a: obj), \
             patch.object(self.module, '_ensure_color_grid', side_effect=lambda obj, *_: obj), \
             patch.object(self.module, '_run_advection', return_value=output) as simulate:
            result = self.module.get_scene_objects(stage, self.settings)
        self.assertEqual(result, [output])
        self.assertIs(simulate.call_args.args[2], density_obj)
        self.assertIs(simulate.call_args.args[3], solid_obj)


if __name__ == '__main__': unittest.main()

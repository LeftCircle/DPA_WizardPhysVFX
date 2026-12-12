"""Advection replay, frame and scene-graph contracts without Houdini or OpenUSD."""
import unittest
import tempfile
import json
import pickle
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

    def test_emission_adds_per_second_and_can_start_empty(self):
        fx = self.module.fx
        fx.clip_advection_field = lambda field, *args: field
        fx.make_warp_field = lambda field, cm: field
        fx.scale_density_values = lambda field, factor: field * factor
        fx.add = lambda a, b: a + b
        fx.make_constant = lambda value: value
        source = self.module.SceneObject('/density', 'wisp', -2.0, 'pink', (1,.2,.5),
                                         is_density=True, color_field='pink', color_is_uniform=True)
        self.prim.values.update({'pbvfx:advectionFrame': 2, 'pbvfx:advectionContinuousEmission': True,
                                 'pbvfx:advectionEmissionRate': 0.5})
        for start_with_source in (False, True):
            self.prim.values['pbvfx:advectionStartWithSource'] = start_with_source
            results = []
            for substeps in (1, 4):
                self.prim.values['pbvfx:advectionSubsteps'] = substeps
                result = self.module._run_advection(self.stage, self.prim, source, None, self.settings, 1.0, None)
                self.assertTrue(result.is_density)
                self.assertEqual(result.color_field, 'pink')
                results.append(result.field)
            expected = (-2.0 if start_with_source else 0.0) - 1.0 / 24
            self.assertAlmostEqual(results[0], expected)
            self.assertAlmostEqual(results[1], expected)

    def test_emission_masks_implicit_source_and_blends_varying_colors(self):
        fx = self.module.fx
        fx.scale_density_values = lambda field, amount: ('emitted', field, amount)
        fx.add = lambda a, b: ('add', a, b)
        self.source.is_density = False
        self.prim.values.update({'pbvfx:advectionFrame': 2, 'pbvfx:advectionContinuousEmission': True,
                                 'pbvfx:advectionEmissionRate': 2.0})
        result = self.module._run_advection(self.stage, self.prim, self.source, None, self.settings, 1.0, None)
        self.assertTrue(result.is_density)
        self.assertEqual(result.field[0], 'add')
        advected, emitted = result.field[1:]
        self.assertEqual(advected[0], 'clip')
        self.assertTrue(advected[-1])
        self.assertEqual(emitted[0], 'emitted')
        self.assertEqual(emitted[1][1], ('negate', ('mask', 'density0')))
        self.assertAlmostEqual(emitted[2], 2.0 / 24)
        self.assertEqual(result.color_field[0], 'weighted_color')
        self.assertEqual(result.color_field[1], [advected, emitted])
        self.assertEqual(result.color_field[2][-1], 'color0')

    def test_cached_maps_replay_each_emission_and_color(self):
        fx = self.module.fx
        fx.scale_density_values = lambda field, amount: ('emitted', field, amount)
        fx.add = lambda a, b: ('add', a, b)
        fx.make_advection_map_grid = lambda *args: list(fx.make_stamped_advection_map(*args))
        fx.advection_map_from_grid = lambda grid: tuple(grid)
        def save_json(value, filename): Path(filename).write_text(json.dumps(value))
        fx.save_advection_map_grid = save_json
        fx.load_named_vector_grid = lambda filename, name: json.loads(Path(filename).read_text())
        fx.save_advection_velocity = lambda value, origin, nx, ny, nz, vs, filename: save_json(value, filename)
        fx.load_advection_velocity = lambda origin, nx, ny, nz, vs, filename: json.loads(Path(filename).read_text())
        with tempfile.TemporaryDirectory() as tmp, patch.object(self.module, '_advection_cache_key', return_value='test'):
            self.prim.values.update({'pbvfx:advectionCacheEnabled': True, 'pbvfx:advectionCacheDirectory': tmp,
                                     'pbvfx:advectionContinuousEmission': True, 'pbvfx:advectionEmissionRate': 1.0})
            first = self.module._run_advection(self.stage, self.prim, self.source, None, self.settings, 1.0, None)
            repeated = self.module._run_advection(self.stage, self.prim, self.source, None, self.settings, 1.0, None)
            self.assertEqual(len(self.projects), 3)
            self.assertEqual(first.field, repeated.field)
            self.assertEqual(first.color_field, repeated.color_field)

    def test_stamped_density_checkpoints_resume_and_recover(self):
        fx = self.module.fx
        fx.world_space_to_bounds = lambda lo, hi, voxel: ('bounds', voxel)
        stamps = []
        def stamp_density(voxel, background, field, bounds, negative_only):
            stamps.append(field)
            return ('density_grid', field)
        fx.stamp_grid_parallel = stamp_density
        fx.stamp_color_to_grid = lambda color, bounds, voxel: ('color_grid', color)
        fx.make_advection_map_grid = lambda *args: list(fx.make_stamped_advection_map(*args))
        fx.advection_map_from_grid = lambda grid: tuple(grid)
        def save_json(value, filename): Path(filename).write_text(json.dumps(value))
        fx.save_advection_map_grid = save_json
        fx.load_named_vector_grid = lambda filename, name: json.loads(Path(filename).read_text())
        fx.save_advection_velocity = lambda value, origin, nx, ny, nz, vs, filename: save_json(value, filename)
        fx.load_advection_velocity = lambda origin, nx, ny, nz, vs, filename: json.loads(Path(filename).read_text())
        fx.save_wisp_grids = lambda d, c, f: Path(f).write_bytes(pickle.dumps((d, c)))
        fx.load_wisp_grids = lambda f: pickle.loads(Path(f).read_bytes())
        fx.save_to_disk = lambda d, f: Path(f).write_bytes(pickle.dumps(d))
        fx.load_float_grid = lambda f: pickle.loads(Path(f).read_bytes())
        with tempfile.TemporaryDirectory() as tmp, patch.object(self.module, '_advection_cache_key', return_value='test'), \
             patch.object(self.module, '_advection_density_cache_key', return_value='density') as density_key:
            self.prim.values.update({'pbvfx:advectionCacheEnabled': True, 'pbvfx:advectionCacheDirectory': tmp,
                                     'pbvfx:advectionStampDensity': True})
            first = self.module._run_advection(self.stage, self.prim, self.source, None, self.settings, 1.0, None)
            repeated = self.module._run_advection(self.stage, self.prim, self.source, None, self.settings, 1.0, None)
            self.assertEqual(len(self.projects), 3)
            self.assertEqual(len(stamps), 2)
            self.assertEqual(first.field, repeated.field)
            self.assertEqual(first.color_field, repeated.color_field)
            self.prim.values['pbvfx:advectionFrame'] = 4
            third = self.module._run_advection(self.stage, self.prim, self.source, None, self.settings, 1.0, None)
            self.assertEqual((len(self.projects), len(stamps)), (4, 3))
            self.prim.values['pbvfx:advectionFrame'] = 2
            self.module._run_advection(self.stage, self.prim, self.source, None, self.settings, 1.0, None)
            self.assertEqual((len(self.projects), len(stamps)), (4, 3))
            self.prim.values['pbvfx:advectionFrame'] = 4
            next(Path(tmp).rglob('density_00000003.vdb')).write_bytes(b'corrupted')
            recovered = self.module._run_advection(self.stage, self.prim, self.source, None, self.settings, 1.0, None)
            self.assertEqual((len(self.projects), len(stamps)), (4, 4))
            self.assertEqual(third.field, recovered.field)
            self.assertEqual(third.color_field, recovered.color_field)
            density_key.return_value = 'changed-source'
            changed = self.module._run_advection(self.stage, self.prim, self.source, None, self.settings, 1.0, None)
            self.assertEqual((len(self.projects), len(stamps)), (4, 7))
            self.assertEqual(third.field, changed.field)

    def test_density_cache_key_tracks_source_and_emission(self):
        class KeyAttr:
            def __init__(self, name, value): self.name, self.value = name, value
            def GetName(self): return self.name
            def HasAuthoredValueOpinion(self): return True
            def HasMetadata(self, name): return False
            def Get(self): return self.value
        class KeyPrim(Prim):
            def GetTypeName(self): return 'Xform'
            def GetAttributes(self): return [KeyAttr(k, v) for k, v in self.values.items()]
            def GetRelationships(self): return []
            def GetChildren(self): return []
        point_source = KeyPrim(None, '/density', {'pbvfx:wispDensity': 1.0, 'points': [1, 2, 3]})
        self.stage.GetPrimAtPath = lambda p: point_source if str(p) == '/density' else None
        args = dict(voxel=0.2, continuous=True, emission_rate=1.0, start_with_source=True)
        def key():
            return self.module._advection_density_cache_key(self.stage, self.prim, self.source,
                                                             self.settings, None, None, args)
        original = key()
        point_source.values['points'][1] = 42
        self.assertNotEqual(original, key())
        point_source.values['points'][1] = 2
        self.assertEqual(original, key())
        args['emission_rate'] = 2.0
        self.assertNotEqual(original, key())
        args['emission_rate'] = 1.0
        with tempfile.TemporaryDirectory() as tmp:
            source_file = Path(tmp) / 'source.vdb'
            source_file.write_bytes(b'first version')
            fake_cache = SimpleNamespace(path_for=lambda prim: source_file)
            def disk_key():
                return self.module._advection_density_cache_key(self.stage, self.prim, self.source,
                                                                 self.settings, None, fake_cache, args)
            before = disk_key()
            source_file.write_bytes(b'changed version')
            self.assertNotEqual(before, disk_key())

    def test_uniform_density_checkpoint_with_emission(self):
        fx = self.module.fx
        fx.clip_advection_field = lambda field, *args: field
        fx.make_warp_field = lambda field, cm: field
        fx.make_constant = lambda value: value
        fx.scale_density_values = lambda field, factor: field * factor
        fx.add = lambda a, b: a + b
        fx.world_space_to_bounds = lambda *args: 'bounds'
        fx.make_grid_field = lambda grid: grid
        stamps = []
        fx.stamp_grid_parallel = lambda voxel, bg, field, bounds, negative: stamps.append(field) or field
        fx.make_advection_map_grid = lambda *args: list(fx.make_stamped_advection_map(*args))
        fx.advection_map_from_grid = lambda grid: tuple(grid)
        def save(value, filename): Path(filename).write_bytes(pickle.dumps(value))
        def load(filename): return pickle.loads(Path(filename).read_bytes())
        fx.save_advection_map_grid = save
        fx.load_named_vector_grid = lambda filename, name: load(filename)
        fx.save_advection_velocity = lambda value, origin, nx, ny, nz, voxel, filename: save(value, filename)
        fx.load_advection_velocity = lambda origin, nx, ny, nz, voxel, filename: load(filename)
        fx.save_to_disk = save
        fx.load_float_grid = load
        source = self.module.SceneObject('/density', 'wisp', -2.0, 'pink', (1, .2, .5),
                                         is_density=True, color_field='pink', color_is_uniform=True)
        with tempfile.TemporaryDirectory() as tmp, patch.object(self.module, '_advection_cache_key', return_value='map'), \
             patch.object(self.module, '_advection_density_cache_key', side_effect=lambda *a: json.dumps(a[-1], sort_keys=True)):
            self.prim.values.update({'pbvfx:advectionCacheEnabled': True, 'pbvfx:advectionCacheDirectory': tmp,
                                     'pbvfx:advectionStampDensity': True, 'pbvfx:advectionContinuousEmission': True,
                                     'pbvfx:advectionEmissionRate': 1.0, 'pbvfx:advectionStartWithSource': False})
            first = self.module._run_advection(self.stage, self.prim, source, None, self.settings, 1, None)
            repeated = self.module._run_advection(self.stage, self.prim, source, None, self.settings, 1, None)
            self.assertAlmostEqual(first.field, -2 / 12)
            self.assertEqual(first.field, repeated.field)
            self.assertEqual(repeated.color_field, 'pink')
            self.assertEqual(len(stamps), 2)
            self.prim.values['pbvfx:advectionEmissionRate'] = 2.0
            changed = self.module._run_advection(self.stage, self.prim, source, None, self.settings, 1, None)
            self.assertAlmostEqual(changed.field, -4 / 12)
            self.assertEqual(len(stamps), 4)
            self.assertEqual(len(self.projects), 3)

    def test_density_stamp_after_each_emission_and_color_step(self):
        fx = self.module.fx
        fx.clip_advection_field = lambda field, *args: field
        fx.make_warp_field = lambda field, cm: field
        fx.make_constant = lambda value: value
        fx.scale_density_values = lambda field, factor: field * factor
        fx.add = lambda a, b: a + b
        fx.make_density_weighted_color_field = lambda fields, colors: ('mix', fields, colors)
        fx.world_space_to_bounds = lambda lo, hi, voxel: ('bounds', voxel)
        density_stamps, color_stamps = [], []
        def stamp_density(voxel, bg, field, bounds, negative_only):
            density_stamps.append((voxel, bg, field, bounds, negative_only))
            return field
        def stamp_color(field, bounds, voxel):
            color_stamps.append((field, bounds, voxel))
            return field
        fx.stamp_grid_parallel = stamp_density
        fx.stamp_color_to_grid = stamp_color
        fx.make_grid_field = lambda grid: grid
        source = self.module.SceneObject('/density', 'wisp', -2.0, 'pink', (1, .2, .5),
                                         is_density=True, color_field='color0', color_is_uniform=False)
        self.prim.values.update({'pbvfx:advectionFrame': 2, 'pbvfx:advectionSubsteps': 2,
                                 'pbvfx:advectionStampDensity': True, 'pbvfx:advectionDensityVoxel': 0.15,
                                 'pbvfx:advectionContinuousEmission': True, 'pbvfx:advectionEmissionRate': 1.0,
                                 'pbvfx:advectionStartWithSource': False})
        result = self.module._run_advection(self.stage, self.prim, source, None, self.settings, 1.0, None)
        self.assertEqual(len(density_stamps), 2)
        self.assertEqual(len(color_stamps), 2)
        self.assertAlmostEqual(density_stamps[0][2], -2 / 48)
        self.assertAlmostEqual(density_stamps[1][2], -2 / 24)
        self.assertTrue(all(x[0] == 0.15 and x[-1] for x in density_stamps))
        self.assertEqual(color_stamps[0][0][0], 'mix')
        self.assertAlmostEqual(result.field, -2 / 24)
        self.assertTrue(result.is_density)
        self.assertEqual(result.density_voxel_size, 0.15)

    def test_stamp_converts_implicit_source_once_without_emission(self):
        fx = self.module.fx
        self.source.is_density = False
        fx.world_space_to_bounds = lambda lo, hi, voxel: ('bounds', voxel)
        fx.stamp_grid_parallel = lambda voxel, bg, field, bounds, negative_only: ('stamped', field)
        fx.stamp_color_to_grid = lambda field, bounds, voxel: ('color_stamp', field)
        self.prim.values.update({'pbvfx:advectionFrame': 2, 'pbvfx:advectionStampDensity': True})
        result = self.module._run_advection(self.stage, self.prim, self.source, None, self.settings, 1, None)
        self.assertTrue(result.is_density)
        self.assertEqual(result.density_voxel_size, 0.2)
        self.assertEqual(result.field[0], 'clip')
        self.assertIn("('negate', ('mask', 'density0'))", repr(result.field))
        self.assertIn('color_stamp', repr(result.color_field))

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

    def test_force_is_integrated_per_substep_before_projection(self):
        force = Prim(None, '/force', {'pbvfx:forceKind': 'constant',
                                     'pbvfx:forceAcceleration': (0, -4, 0)})
        self.stage.GetPrimAtPath = lambda p: {'/v': self.velocity, '/density': self.input, '/force': force}.get(str(p))
        self.prim.values.update({'pbvfx:forceInput': ['/force'], 'pbvfx:advectionFrame': 2,
                                 'pbvfx:advectionSubsteps': 4})
        self.module.fx.add = lambda a, b: ('add', a, b)
        collider = self.module.SceneObject('/collider', 'plane', 'solid', 'white', (1,1,1))
        self.module._run_advection(self.stage, self.prim, self.source, collider, self.settings, 1.0, None)
        self.assertEqual(len(self.projects), 5)
        deltas = []
        for i, projected in enumerate(self.projects[1:]):
            combined = projected[0]
            self.assertEqual(combined[0], 'add')
            self.assertEqual(combined[1], ('warp', self.projects[i][-1], self.maps[i][-1]))
            self.assertEqual(projected[4], 'solid')
            deltas.append(combined[2][1][1])
        self.assertAlmostEqual(sum(deltas), -4 / 24)

    def test_constant_force_has_same_integrated_impulse_with_more_substeps(self):
        force = Prim(None, '/force', {'pbvfx:forceKind': 'constant',
                                     'pbvfx:forceAcceleration': (0, -4, 0)})
        self.stage.GetPrimAtPath = lambda p: {'/v': self.velocity, '/density': self.input, '/force': force}.get(str(p))
        self.prim.values.update({'pbvfx:forceInput': ['/force'], 'pbvfx:advectionFrame': 2})
        fx = self.module.fx
        outputs = []
        fx.make_constant = lambda vec: tuple(vec)
        fx.add = lambda a, b: tuple(x + y for x, y in zip(a, b))
        fx.make_warp_field = lambda field, cm: field
        fx.make_stamped_advection_map = lambda *args: 'identity_map'
        def project(field, *args):
            outputs.append(field)
            return field
        fx.project_advection_velocity = project
        with patch.object(self.module, '_initial_advection_velocity', return_value=(0.0, 0.0, 0.0)):
            self.prim.values['pbvfx:advectionSubsteps'] = 1
            self.module._run_advection(self.stage, self.prim, self.source, None, self.settings, 1.0, None)
            one = outputs[-1]
            outputs.clear()
            self.prim.values['pbvfx:advectionSubsteps'] = 4
            self.module._run_advection(self.stage, self.prim, self.source, None, self.settings, 1.0, None)
            four = outputs[-1]
        self.assertAlmostEqual(one[1], -4 / 24)
        self.assertAlmostEqual(four[1], one[1])

    def test_perlin_force_uses_stage_units_and_continuous_simulated_time(self):
        force = Prim(None, '/force', {'pbvfx:forceKind': 'perlin',
            'pbvfx:forceAcceleration': (1, 2, 3), 'pbvfx:forceNoiseAmplitude': 2,
            'pbvfx:forceNoiseFrequency': 0.5, 'pbvfx:forceNoiseTranslation': (2, 0, 0),
            'pbvfx:forceNoiseDrift': (4, 0, 0)})
        self.stage.GetPrimAtPath = lambda p: {'/v': self.velocity, '/density': self.input, '/force': force}.get(str(p))
        self.prim.values.update({'pbvfx:forceInput': ['/force'], 'pbvfx:advectionFrame': 2,
                                 'pbvfx:advectionSubsteps': 2})
        self.module.fx.add = lambda a, b: ('add', a, b)
        self.module._run_advection(self.stage, self.prim, self.source, None, self.settings, 2.0, None)
        dt = 1 / 48
        for i in range(2):
            delta = self.projects[i + 1][0][2]
            self.assertEqual(delta[0], 'initial')
            vals, base, amplitude = delta[1]
            self.assertEqual(vals[0], 'noise')
            self.assertAlmostEqual(vals[1][2][0], 4 + 8 * (i + 0.5) * dt)
            self.assertEqual(vals[1][3], 0.25)
            self.assertAlmostEqual(base[0], 2 * dt)
            self.assertAlmostEqual(amplitude, 4 * dt)

    def test_invalid_force_target_fails(self):
        self.prim.values['pbvfx:forceInput'] = ['/missing']
        with self.assertRaisesRegex(ValueError, 'force prim'):
            self.module._run_advection(self.stage, self.prim, self.source, None, self.settings, 1.0, None)

    def test_force_parameters_participate_in_cache_key(self):
        class KeyAttr:
            def __init__(self, name, value): self.name, self.value = name, value
            def GetName(self): return self.name
            def HasAuthoredValueOpinion(self): return True
            def Get(self): return self.value
        class KeyPrim(Prim):
            def GetTypeName(self): return 'Xform'
            def GetAttributes(self): return [KeyAttr(k, v) for k, v in self.values.items()]
            def GetRelationships(self): return []
            def GetChildren(self): return []
        force = KeyPrim(None, '/force', {'pbvfx:forceKind': 'perlin', 'pbvfx:forceNoiseAmplitude': 2.0})
        velocity = KeyPrim(None, '/v', {'pbvfx:velocityKind': 'perlin'})
        self.stage.GetPrimAtPath = lambda p: {'/v': velocity, '/force': force}.get(str(p))
        self.prim.values['pbvfx:forceInput'] = ['/force']
        key = self.module._advection_cache_key(self.stage, self.prim, {'dt': 0.1})
        force.values['pbvfx:forceNoiseAmplitude'] = 3.0
        self.assertNotEqual(key, self.module._advection_cache_key(self.stage, self.prim, {'dt': 0.1}))
        self.prim.values['pbvfx:forceInput'] = []
        self.assertNotEqual(key, self.module._advection_cache_key(self.stage, self.prim, {'dt': 0.1}))

    def test_force_resume_uses_correct_substep_time_without_double_application(self):
        fx = self.module.fx
        force = Prim(None, '/force', {'pbvfx:forceKind': 'perlin', 'pbvfx:forceNoiseDrift': (1, 0, 0)})
        self.stage.GetPrimAtPath = lambda p: {'/v': self.velocity, '/density': self.input, '/force': force}.get(str(p))
        self.prim.values['pbvfx:forceInput'] = ['/force']
        applied = []
        fx.add = lambda a, b: applied.append(b) or ('add', a, b)
        fx.make_advection_map_grid = lambda *args: list(fx.make_stamped_advection_map(*args))
        fx.advection_map_from_grid = lambda grid: tuple(grid)
        def save_json(value, filename): Path(filename).write_text(json.dumps(value))
        fx.save_advection_map_grid = save_json
        fx.load_named_vector_grid = lambda filename, name: json.loads(Path(filename).read_text())
        fx.save_advection_velocity = lambda value, origin, nx, ny, nz, vs, filename: save_json(value, filename)
        fx.load_advection_velocity = lambda origin, nx, ny, nz, vs, filename: json.loads(Path(filename).read_text())
        with tempfile.TemporaryDirectory() as tmp, patch.object(self.module, '_advection_cache_key', return_value='test'):
            self.prim.values.update({'pbvfx:advectionCacheEnabled': True, 'pbvfx:advectionCacheDirectory': tmp})
            self.module._run_advection(self.stage, self.prim, self.source, None, self.settings, 1.0, None)
            self.assertEqual(len(applied), 2)
            self.module._run_advection(self.stage, self.prim, self.source, None, self.settings, 1.0, None)
            self.assertEqual(len(applied), 2)
            self.prim.values['pbvfx:advectionFrame'] = 4
            self.module._run_advection(self.stage, self.prim, self.source, None, self.settings, 1.0, None)
            self.assertEqual(len(applied), 3)
            # FSVals translation at midpoint of absolute substep 3.
            self.assertAlmostEqual(applied[-1][1][0][1][2][0], 2.5 / 24)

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

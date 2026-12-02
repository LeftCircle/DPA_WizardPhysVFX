"""Real USD authoring/loader integration; native rendering is stubbed here."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

try:
    from pxr import Gf, Sdf, Usd, UsdGeom, UsdVol
    HAS_USD = True
except ImportError:
    HAS_USD = False

from physvfx_houdini.author import author
from physvfx_houdini.schema import defaults
from test_usd_sphere_stub import fixture


@unittest.skipUnless(HAS_USD, 'requires OpenUSD')
class AdvectionUSDTests(unittest.TestCase):
    def test_volume_scene_replays_recorded_frame_and_uses_named_density_voxel(self):
        module, *_ = fixture()
        module.Gf, module.Usd, module.UsdGeom = Gf, Usd, UsdGeom
        fx = module.fx
        fx.CollisionBoundaryMode = SimpleNamespace(FreeSlip='free', NoSlip='no')
        fx.FSVals = lambda *args: ('noise', args)
        fx.make_advection_velocity = lambda *args: ('initial', args)
        fx.clip_advection_field = lambda field, collision, lo, hi, density: ('clip', field, density)
        fx.make_warp_field = lambda field, cm: ('warp', field, cm)
        calls, maps, loaded = [], [], []
        def project(*args):
            value = ('projected', len(calls), args[0]); calls.append(args); return value
        def make_map(*args):
            value = ('map', len(maps)); maps.append(args); return value
        fx.project_advection_velocity, fx.make_stamped_advection_map = project, make_map
        with tempfile.TemporaryDirectory() as tmp:
            vdb = Path(tmp) / 'input.vdb'
            vdb.touch()
            grid = SimpleNamespace(voxel_size=0.125, active_world_bounds=lambda: ((-0.5,)*3, (0.5,)*3))
            fx.load_named_float_grid = lambda filename, name: (loaded.append((filename, name)) or grid)
            stage = Usd.Stage.CreateInMemory()
            UsdGeom.SetStageMetersPerUnit(stage, 1.0)
            stage.SetTimeCodesPerSecond(24)
            volume = UsdVol.Volume.Define(stage, '/World/Smoke')
            field = UsdVol.OpenVDBAsset.Define(stage, '/World/Smoke/density')
            field.CreateFilePathAttr(Sdf.AssetPath(str(vdb)))
            field.CreateFieldNameAttr('smokeDensity')
            volume.CreateFieldRelationship('density', field.GetPath())
            v = defaults('velocity'); v.update(velocity_type='constant', velocity_base=(1,0,0))
            author(stage, 'velocity', v)
            a = defaults('advection'); a.update(density_path='/World/Smoke', current_frame=3,
                                                velocity_voxel=0.5)
            prim = author(stage, 'advection', a)
            settings = SimpleNamespace(density_voxel_size=0.25, color_voxel_size=0.25)
            result = module.get_scene_objects(stage, settings)
            self.assertEqual([obj.path for obj in result], ['/World/Advection'])
            self.assertTrue(result[0].is_density)
            self.assertEqual(loaded, [(str(vdb), 'smokeDensity')])
            self.assertEqual(len(calls), 3)
            self.assertEqual(len(maps), 2)
            self.assertAlmostEqual(maps[0][-1], 0.125) # USD input density's voxel size
            self.assertEqual(prim.GetAttribute('pbvfx:advectionFrame').Get(), 3)
            # Each emitted snapshot retains its own authored replay frame.
            layer = stage.Flatten()
            snapshot = Usd.Stage.Open(layer)
            self.assertEqual(snapshot.GetPrimAtPath('/World/Advection').GetAttribute('pbvfx:advectionFrame').Get(), 3)

    def test_usd_velocity_field_name_and_world_transform(self):
        module, *_ = fixture()
        module.Gf, module.Usd, module.UsdGeom = Gf, Usd, UsdGeom
        fx = module.fx
        with tempfile.TemporaryDirectory() as tmp:
            vdb = Path(tmp) / 'vel.vdb'; vdb.touch()
            stage = Usd.Stage.CreateInMemory()
            volume = UsdVol.Volume.Define(stage, '/World/VelVolume')
            field = UsdVol.OpenVDBAsset.Define(stage, '/World/VelVolume/vel')
            field.CreateFilePathAttr(Sdf.AssetPath(str(vdb)))
            field.CreateFieldNameAttr('motion')
            volume.CreateFieldRelationship('velocity', field.GetPath())
            UsdGeom.Xformable(field).AddScaleOp().Set(Gf.Vec3f(2, 2, 2))
            v = defaults('velocity')
            v.update(velocity_type='vdb', velocity_volume='/World/VelVolume', velocity_base=(1,2,3))
            author(stage, 'velocity', v)
            a = stage.DefinePrim('/World/Adv', 'Xform')
            a.CreateRelationship('pbvfx:velocityInput', custom=True).SetTargets(['/World/Velocity'])
            calls = []
            fx.load_named_vector_grid = lambda filename, name: (calls.append((filename, name)) or 'grid')
            fx.make_vector_grid_field = lambda grid: ('gridfield', grid)
            fx.affine_transform_velocity_field = lambda *args: args
            result = module._initial_advection_velocity(stage, a, 1.0)
            self.assertEqual(calls, [(str(vdb), 'motion')])
            self.assertEqual(tuple(result[2]), (0.5, 0, 0)) # inverse x axis
            self.assertEqual(tuple(result[5]), (2, 0, 0))   # world x velocity axis
            self.assertEqual(tuple(result[8]), (1, 2, 3))   # additive base velocity
            self.assertEqual(result[9], 1.0)
            source = defaults('field'); source['path'] = '/World/Source'
            author(stage, 'field', source)
            adv = defaults('advection'); adv.update(density_path='/World/Source', current_frame=1)
            author(stage, 'advection', adv)
            fx.CollisionBoundaryMode = SimpleNamespace(FreeSlip='free', NoSlip='no')
            fx.project_advection_velocity = lambda *args: ('projected', args[0])
            fx.clip_advection_field = lambda field, *args: ('clipped', field)
            settings = SimpleNamespace(density_voxel_size=0.25, color_voxel_size=0.25)
            objects = module.get_scene_objects(stage, settings)
            self.assertEqual([o.path for o in objects], ['/World/Advection'])



if __name__ == '__main__': unittest.main()

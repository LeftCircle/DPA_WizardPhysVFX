"""Cache signature checks using a real OpenUSD stage (no renderer required)."""
import importlib.util
import sys
import tempfile
from pathlib import Path
from types import ModuleType
import unittest
from unittest.mock import patch

try:
    from pxr import Gf, Sdf, Usd, UsdGeom
except ImportError:
    Usd = None


@unittest.skipIf(Usd is None, 'OpenUSD is not installed')
class CacheSignatureTests(unittest.TestCase):
    def test_invalidation_tracks_velocity_asset_and_collider_but_not_camera(self):
        spec = importlib.util.spec_from_file_location('advection_cache_test_scene', Path(__file__).with_name('usd_sphere_scene.py'))
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'physics_vfx': ModuleType('physics_vfx'), spec.name: module}):
            spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as tmp:
            asset = Path(tmp) / 'velocity.vdb'
            asset.write_bytes(b'one')
            stage = Usd.Stage.CreateInMemory()
            velocity = UsdGeom.Xform.Define(stage, '/Velocity').GetPrim()
            velocity.CreateAttribute('asset', Sdf.ValueTypeNames.Asset, True).Set(Sdf.AssetPath(str(asset)))
            collider = UsdGeom.Xform.Define(stage, '/Collider')
            collider.GetPrim().CreateAttribute('pbvfx:field_type', Sdf.ValueTypeNames.Token, True).Set('infinite_plane')
            advection = UsdGeom.Xform.Define(stage, '/Advection').GetPrim()
            advection.CreateRelationship('pbvfx:velocityInput', True).SetTargets(['/Velocity'])
            advection.CreateRelationship('pbvfx:collisionInput', True).SetTargets(['/Collider'])
            camera = UsdGeom.Camera.Define(stage, '/Camera')
            settings = {'voxel': 0.1}
            key = module._advection_cache_key(stage, advection, settings)
            camera.CreateFocalLengthAttr().Set(99)
            self.assertEqual(key, module._advection_cache_key(stage, advection, settings))
            asset.write_bytes(b'two')
            changed_asset = module._advection_cache_key(stage, advection, settings)
            self.assertNotEqual(key, changed_asset)
            collider.AddTranslateOp().Set(Gf.Vec3d(1, 0, 0))
            self.assertNotEqual(changed_asset, module._advection_cache_key(stage, advection, settings))
            self.assertNotEqual(key, module._advection_cache_key(stage, advection, {'voxel': 0.2}))


if __name__ == '__main__':
    unittest.main()

"""Offline contract tests using small USD stand-ins (not a USD implementation)."""
import sys
import types
import unittest
from unittest.mock import patch

from physvfx_houdini.author import AuthoringError, author
from physvfx_houdini.schema import FIELD_KINDS, OPERATIONS, defaults, parameters


class Path(str):
    absoluteRootPath = '/'
    def IsAbsolutePath(self): return self.startswith('/')
    def IsPrimPath(self):
        return bool(self) and all(part and part.replace('_', 'a').isalnum() for part in self[1:].split('/'))


class Attribute:
    def __init__(self, name, typ): self.name, self.typ, self.value = name, typ, None
    def Set(self, value): self.value = value
    def Get(self): return self.value
    def GetTypeName(self): return self.typ


class Relationship:
    def __init__(self): self.targets = []
    def SetTargets(self, targets): self.targets = list(targets)
    def GetTargets(self): return self.targets


class Prim:
    def __init__(self, path, type_name):
        self.path, self.type_name, self.attrs, self.rels = str(path), type_name, {}, {}
    def IsInstanceProxy(self): return False
    def GetPath(self): return self.path
    def GetAttribute(self, name): return self.attrs.get(name)
    def CreateAttribute(self, name, typ, custom=True):
        return self.attrs.setdefault(name, Attribute(name, typ))
    def CreateRelationship(self, name, custom=True): return self.rels.setdefault(name, Relationship())
    def IsA(self, cls):
        if cls is Gprim: return self.type_name in ('Sphere', 'Mesh', 'Cube', 'Cone', 'BasisCurves')
        return self.type_name == cls.type_name


class Stage:
    def __init__(self): self.prims = {}
    def GetPrimAtPath(self, path): return self.prims.get(str(path))
    def DefinePrim(self, path, typ):
        return self.prims.setdefault(str(path), Prim(path, typ))


class Schema:
    type_name = ''
    def __init__(self, prim): self.prim = prim
    def __getattr__(self, method):
        if method.startswith('Create') and method.endswith('Attr'):
            return lambda: self.prim.CreateAttribute(method[6:-4], 'native')
        if method.startswith('Create') and method.endswith('Rel'):
            return lambda: self.prim.CreateRelationship(method[6:-3])
        raise AttributeError(method)

class Sphere(Schema): type_name = 'Sphere'
class Mesh(Schema): type_name = 'Mesh'
class Points(Schema): type_name = 'Points'
class Gprim(Schema): pass
class BasisCurves(Schema):
    type_name = 'BasisCurves'
    def SetWidthsInterpolation(self, value): pass
class Imageable(Schema): pass
class Xformable(Schema):
    def SetResetXformStack(self, value):
        self.prim.CreateAttribute('resetXformStack', 'native').Set(value)
class Matrix:
    def GetDeterminant(self): return 1.0
    def GetInverse(self): return self
    def Transform(self, value): return value
class XformCache:
    def __init__(self, time): pass
    def GetLocalToWorldTransform(self, prim): return Matrix()
class Camera(Schema): type_name = 'Camera'
class SphereLight(Schema): type_name = 'SphereLight'
class LightAPI(Schema): pass
class Settings(Schema): type_name = 'RenderSettings'

class PrimvarsAPI:
    def __init__(self, prim): self.prim = prim
    def CreatePrimvar(self, name, typ, interpolation):
        return self.prim.CreateAttribute('primvars:' + name, typ)


def fake_pxr():
    pxr = types.ModuleType('pxr')
    names = types.SimpleNamespace(**{x: x for x in
        ('Float', 'Float3', 'Point3f', 'FloatArray', 'Float3Array', 'Point3fArray', 'Color3f', 'Color3fArray', 'Int', 'Bool', 'String', 'Token')})
    pxr.Sdf = types.SimpleNamespace(Path=Path, ValueTypeNames=names)
    pxr.Gf = types.SimpleNamespace(Vec3f=lambda *x: tuple(x), Vec3d=lambda *x: tuple(x), Vec2f=lambda *x: tuple(x), Vec2i=lambda *x: tuple(x))
    pxr.Usd = types.SimpleNamespace(TimeCode=types.SimpleNamespace(Default=lambda: None))
    pxr.UsdGeom = types.SimpleNamespace(Sphere=Sphere, Mesh=Mesh, Points=Points, Gprim=Gprim, Camera=Camera,
                                       BasisCurves=BasisCurves, Imageable=Imageable, Xformable=Xformable, XformCache=XformCache,
                                       PrimvarsAPI=PrimvarsAPI,
                                       Tokens=types.SimpleNamespace(constant='constant', perspective='perspective',
                                                                    linear='linear', inherited='inherited', invisible='invisible'))
    pxr.UsdLux = types.SimpleNamespace(SphereLight=SphereLight, LightAPI=LightAPI)
    pxr.UsdRender = types.SimpleNamespace(Settings=Settings)
    return pxr


class AuthoringContractTests(unittest.TestCase):
    def setUp(self):
        self.modules = patch.dict(sys.modules, {'pxr': fake_pxr()})
        self.modules.start()
        self.addCleanup(self.modules.stop)
        self.stage = Stage()

    def test_advection_emission_parameters_are_authored_and_validated(self):
        author(self.stage, 'velocity', defaults('velocity'))
        self.stage.DefinePrim('/World/Input', 'Mesh')
        values = defaults('advection')
        values.update(density_path='/World/Input', continuous_emission=True,
                      emission_rate=2.5, start_with_source=False)
        prim = author(self.stage, 'advection', values)
        self.assertTrue(prim.attrs['pbvfx:advectionContinuousEmission'].Get())
        self.assertFalse(prim.attrs['pbvfx:advectionStartWithSource'].Get())
        self.assertEqual(prim.attrs['pbvfx:advectionEmissionRate'].Get(), 2.5)
        for invalid in (-1, float('nan'), float('inf')):
            values['emission_rate'] = invalid
            with self.assertRaises(AuthoringError): author(self.stage, 'advection', values)

    def test_advection_density_stamp_options(self):
        author(self.stage, 'velocity', defaults('velocity'))
        self.stage.DefinePrim('/World/Input', 'Mesh')
        values = defaults('advection')
        values.update(density_path='/World/Input', stamp_advected_density=True,
                      override_advected_density_voxel=True, advected_density_voxel=0.12)
        prim = author(self.stage, 'advection', values)
        self.assertTrue(prim.attrs['pbvfx:advectionStampDensity'].Get())
        self.assertEqual(prim.attrs['pbvfx:advectionDensityVoxel'].Get(), 0.12)
        values['advected_density_voxel'] = 0
        with self.assertRaises(AuthoringError): author(self.stage, 'advection', values)
        values['override_advected_density_voxel'] = False
        self.assertEqual(author(self.stage, 'advection', values).attrs['pbvfx:advectionDensityVoxel'].Get(), 0)

    def test_advection_authors_velocity_relationships_and_frame(self):
        velocity = defaults('velocity')
        author(self.stage, 'velocity', velocity)
        self.stage.DefinePrim('/World/Input', 'Mesh')
        self.stage.DefinePrim('/World/Collider', 'Mesh')
        v = defaults('advection')
        v.update(density_path='/World/Input', collision_path='/World/Collider', current_frame=8,
                 boundary_mode='no_slip')
        prim = author(self.stage, 'advection', v)
        self.assertEqual(prim.attrs['pbvfx:operation'].Get(), 'advect')
        self.assertEqual(prim.attrs['pbvfx:advectionFrame'].Get(), 8)
        self.assertEqual(prim.attrs['pbvfx:advectionCMVoxel'].Get(), 0)
        self.assertEqual(prim.attrs['pbvfx:advectionBoundary'].Get(), 'no_slip')
        self.assertFalse(prim.attrs['pbvfx:advectionCacheEnabled'].Get())
        self.assertEqual(prim.rels['pbvfx:inputs'].GetTargets(), ['/World/Input'])
        self.assertEqual(prim.rels['pbvfx:velocityInput'].GetTargets(), ['/World/Velocity'])
        self.assertEqual(prim.rels['pbvfx:collisionInput'].GetTargets(), ['/World/Collider'])
        v['override_cm_voxel'], v['cm_voxel'] = True, 0.2
        author(self.stage, 'advection', v)
        self.assertEqual(prim.attrs['pbvfx:advectionCMVoxel'].Get(), 0.2)
        v.update(use_advection_cache=True, advection_cache_dir='/tmp/advection-test')
        author(self.stage, 'advection', v)
        self.assertTrue(prim.attrs['pbvfx:advectionCacheEnabled'].Get())
        self.assertEqual(prim.attrs['pbvfx:advectionCacheDirectory'].Get(), '/tmp/advection-test')
        v['advection_cache_dir'] = ''
        with self.assertRaises(AuthoringError): author(self.stage, 'advection', v)
        v['advection_cache_dir'] = '/tmp/advection-test'
        v['collision_path'] = '/World/Input'
        with self.assertRaises(AuthoringError): author(self.stage, 'advection', v)

    def test_force_and_advection_relationships(self):
        author(self.stage, 'velocity', defaults('velocity'))
        self.stage.DefinePrim('/World/Input', 'Mesh')
        force = defaults('force')
        force.update(acceleration=(0, -2, 0), amplitude=3, drift=(0, 1, 0))
        prim = author(self.stage, 'force', force)
        self.assertEqual(prim.attrs['pbvfx:forceKind'].Get(), 'perlin')
        self.assertEqual(prim.attrs['pbvfx:forceAcceleration'].Get(), (0, -2, 0))
        self.assertEqual(prim.attrs['pbvfx:forceNoiseDrift'].Get(), (0, 1, 0))
        advection = defaults('advection')
        advection.update(density_path='/World/Input', force_path='/World/Force')
        adv = author(self.stage, 'advection', advection)
        self.assertEqual(adv.rels['pbvfx:forceInput'].GetTargets(), ['/World/Force'])
        advection['force_path'] = ''
        author(self.stage, 'advection', advection)
        self.assertEqual(adv.rels['pbvfx:forceInput'].GetTargets(), [])
        advection['force_path'] = '/World/missing'
        with self.assertRaises(AuthoringError): author(self.stage, 'advection', advection)
        force['amplitude'] = -1
        with self.assertRaises(AuthoringError): author(self.stage, 'force', force)

    def test_wisp_spline_flow_offset_is_authored_and_checked(self):
        from physvfx_houdini.spline_channels import default_guides
        values = defaults('wisp_spline')
        values['guides'] = default_guides()
        values['flow_offset'] = -0.25
        prim = author(self.stage, 'wisp_spline', values)
        self.assertEqual(prim.attrs['pbvfx:splineFlowOffset'].Get(), -0.25)
        values['flow_offset'] = float('nan')
        with self.assertRaises(AuthoringError):
            author(self.stage, 'wisp_spline', values)

    def test_point_noise_authors_defaults_on_existing_points(self):
        prim = self.stage.DefinePrim('/World/points', 'Points')
        values = defaults('point_noise')
        author(self.stage, 'point_noise', values)
        self.assertEqual(prim.attrs['pbvfx:field_type'].Get(), 'point_noise')
        self.assertEqual(prim.attrs['pbvfx:pointNoise_fade'].Get(), .5)
        self.assertEqual(prim.attrs['pbvfx:pointNoise_noise_seed'].Get(), 0)
        self.assertEqual(prim.attrs['pbvfx:pointNoise_noise_translation'].Get(), (0, 0, 0))
        values['noise_seed'] = -42
        values['noise_translation'] = (1, 2, -3)
        author(self.stage, 'point_noise', values)
        self.assertEqual(prim.attrs['pbvfx:pointNoise_noise_seed'].Get(), -42)
        self.assertEqual(prim.attrs['pbvfx:pointNoise_noise_translation'].Get(), (1, 2, -3))
        values['fade'] = 0
        with self.assertRaises(AuthoringError):
            author(self.stage, 'point_noise', values)

    def test_wisp_spline_authors_per_guide_color_tints(self):
        from physvfx_houdini.spline_channels import default_guides
        values = defaults('wisp_spline')
        values['guides'] = default_guides()
        values['ramp_subdivisions'] = 2
        values['splineMin_color'] = (1, 0, 0)
        values['splineMax_color'] = (0, 0, 1)
        values['splineRamp_color'] = types.SimpleNamespace(lookup=lambda t: t)
        prim = author(self.stage, 'wisp_spline', values)
        colors = prim.attrs['pbvfx:spline_color'].Get()
        self.assertEqual(colors, [(1, 0, 0), (.5, 0, .5), (0, 0, 1)])

    def test_interfaces_cover_all_loader_fields(self):
        field = defaults('field')
        self.assertEqual({x[0] for x in FIELD_KINDS}, {
            'isf_sphere', 'isf_torus', 'isf_cone', 'isf_box', 'isf_icosahedron',
            'isf_steiner_patch', 'isf_ellipse', 'isf_cylinder', 'mesh', 'plane', 'infinite_plane', 'wisp'})
        for prefix in ('wispNoise1', 'wispNoise2'):
            for suffix in ('Roughness', 'Octaves', 'Translation', 'Frequency', 'FrequencyJump'):
                self.assertIn(prefix + suffix, field)
        for kind in ('field', 'operation', 'camera', 'light', 'settings'):
            names = [p.name for p in parameters(kind)]
            self.assertEqual(len(names), len(set(names)), kind)

    def test_wisp_spline_ramps_are_sampled_and_guide_is_excluded(self):
        from physvfx_houdini.spline_channels import default_guides
        v = defaults('wisp_spline'); v['guides'] = default_guides()
        v['ramp_subdivisions'] = 4
        v['splineMin_density'], v['splineMax_density'] = 1, 5
        v['splineRamp_density'] = types.SimpleNamespace(lookup=lambda t: t*t)
        prim = author(self.stage, 'wisp_spline', v)
        self.assertEqual(prim.attrs['pbvfx:field_type'].value, 'wisp_spline')
        self.assertEqual(len(prim.attrs['pbvfx:splinePositions'].value), 5)
        self.assertAlmostEqual(prim.attrs['pbvfx:spline_density'].value[2], 2)
        guide = self.stage.GetPrimAtPath('/World/WispSpline/__physvfx_spline_guide')
        self.assertTrue(guide.attrs['pbvfx:preview'].value)
        self.assertEqual(len(guide.attrs['Points'].value), 20)
        v['show_preview'] = False
        author(self.stage, 'wisp_spline', v)
        self.assertEqual(guide.attrs['Visibility'].value, 'invisible')

    def test_static_cache_marker_requires_name_and_is_authored(self):
        values = defaults('operation')
        values['input_a'] = '/World/input'
        values['input_b'] = '/World/input2'
        self.stage.DefinePrim('/World/input', 'Mesh')
        self.stage.DefinePrim('/World/input2', 'Mesh')
        values['static_cache'] = True
        values['cache_name'] = 'ground_terrain'
        prim = author(self.stage, 'operation', values)
        self.assertTrue(prim.attrs['pbvfx:staticStampCache'].Get())
        self.assertEqual(prim.attrs['pbvfx:cacheName'].Get(), 'ground_terrain')
        values['cache_name'] = ''
        with self.assertRaises(AuthoringError):
            author(self.stage, 'operation', values)

    def test_wisp_spline_manual_guides_and_degenerate_validation(self):
        from physvfx_houdini.spline_channels import default_guides
        v = defaults('wisp_spline'); v.update(guides=default_guides(), mode='manual')
        v['guides'][1]['density'] = 4
        prim = author(self.stage, 'wisp_spline', v)
        self.assertEqual(prim.attrs['pbvfx:spline_density'].value, [1.0, 4.0])
        v['guides'][1]['position'] = v['guides'][0]['position']
        with self.assertRaisesRegex(AuthoringError, 'distinct'):
            author(self.stage, 'wisp_spline', v)

    def test_spline_ramps_use_arc_length_and_clamp(self):
        from physvfx_houdini.spline_channels import default_guides, resolve_guides
        v = defaults('wisp_spline'); v['guides'] = default_guides()
        v['guides'][1]['position'] = (0, 1, 0)
        end = dict(v['guides'][1]); end['position'] = (0, 4, 0)
        v['guides'].append(end)
        v.update(ramp_subdivisions=2, splineMin_density=0, splineMax_density=4)
        v['splineRamp_density'] = types.SimpleNamespace(lookup=lambda t: t)
        _, samples = resolve_guides(v)
        self.assertEqual([s['density'] for s in samples], [0, 0.5, 1, 2.5, 4])
        v['splineRamp_density'] = types.SimpleNamespace(lookup=lambda t: 2*t - 0.5)
        _, samples = resolve_guides(v)
        self.assertEqual(samples[0]['density'], 0)
        self.assertEqual(samples[-1]['density'], 4)

    def test_shape_ramp_offset_wraps_without_changing_endpoints_at_full_cycles(self):
        from physvfx_houdini.spline_channels import default_guides, resolve_guides
        v = defaults('wisp_spline'); v['guides'] = default_guides()
        v.update(ramp_subdivisions=4, splineMin_density=0, splineMax_density=1,
                 splineMin_noise1Frequency=1, splineMax_noise1Frequency=2)
        v['splineRamp_density'] = types.SimpleNamespace(lookup=lambda t: t)
        v['splineRamp_noise1Frequency'] = types.SimpleNamespace(lookup=lambda t: t)
        def sampled(offset):
            v['shape_ramp_offset'] = offset
            return resolve_guides(v)[1]
        baseline = sampled(0)
        self.assertEqual([s['density'] for s in baseline], [0, .25, .5, .75, 1])
        for offset in (1, -1, 2):
            self.assertEqual([s['density'] for s in sampled(offset)], [s['density'] for s in baseline])
        shifted = sampled(.5)
        self.assertEqual([s['density'] for s in shifted], [.5, .75, 0, .25, .5])
        self.assertEqual([s['noise1Frequency'] for s in shifted], [s['noise1Frequency'] for s in baseline])
        self.assertEqual([s['density'] for s in sampled(-.5)], [s['density'] for s in shifted])
        v['mode'] = 'manual'
        v['shape_ramp_offset'] = float('nan')
        self.assertEqual(len(resolve_guides(v)[1]), 2)
        v['mode'] = 'ramp'
        with self.assertRaisesRegex(ValueError, 'offset'):
            resolve_guides(v)

    def test_spline_position_ramp_moves_path_and_markers(self):
        from physvfx_houdini.spline_channels import default_guides
        v = defaults('wisp_spline'); v['guides'] = default_guides()
        v['ramp_subdivisions'] = 2
        v['splineMax_positionOffset'] = (2, 0, 0)
        v['splineRamp_positionOffset'] = types.SimpleNamespace(lookup=lambda t: t)
        prim = author(self.stage, 'wisp_spline', v)
        self.assertEqual(prim.attrs['pbvfx:splinePositions'].value[-1], (2, 2, 0))
        guide = self.stage.GetPrimAtPath('/World/WispSpline/__physvfx_spline_guide')
        self.assertEqual(tuple(guide.attrs['Points'].value[3]), (2, 2, 0))

    def test_each_field_kind_authors_correct_tags_and_options(self):
        for kind, _ in FIELD_KINDS:
            with self.subTest(kind=kind):
                stage = Stage()
                v = defaults('field'); v.update(kind=kind, path='/World/Thing',
                    color_mode='display', color=(0.2, 0.4, 0.6), stamp=True, cache_name='thing_1')
                if kind == 'mesh':
                    stage.DefinePrim('/World/Thing', 'Mesh').CreateAttribute('points', 'Point3fArray').Set([(-1, -2, -3), (1, 2, 3)])
                prim = author(stage, 'field', v)
                tag = 'pbvfx:isf_type' if kind.startswith('isf_') else 'pbvfx:field_type'
                if kind != 'mesh': self.assertEqual(prim.attrs[tag].value, kind)
                else: self.assertEqual(prim.attrs['pbvfx:meshHalfWidth'].value, 3.0)
                self.assertEqual(prim.attrs['pbvfx:stamp'].value, True)
                self.assertEqual(prim.attrs['pbvfx:cacheName'].value, 'thing_1')
                self.assertEqual(prim.attrs['primvars:displayColor'].value, [(0.2, 0.4, 0.6)])
                if kind == 'plane':
                    self.assertEqual(prim.attrs['pbvfx:boundsMin'].typ, 'Point3f')
                if kind == 'wisp':
                    self.assertEqual(prim.attrs['pbvfx:wispDots'].value, 100000)
                    self.assertIn('pbvfx:wispNoise2Translation', prim.attrs)

    def test_field_child_path_uses_existing_parent_and_name(self):
        parent = defaults('field'); parent.update(path='/World/Parent')
        author(self.stage, 'field', parent)
        child = defaults('field'); child.update(path='/World/Child', parent_path='/World/Parent', kind='isf_torus')
        prim = author(self.stage, 'field', child)
        self.assertEqual(prim.GetPath(), '/World/Parent/Child')
        self.assertEqual(prim.attrs['pbvfx:isf_type'].value, 'isf_torus')
        child['parent_path'] = '/World/Missing'
        with self.assertRaisesRegex(AuthoringError, 'parent prim does not exist'):
            author(self.stage, 'field', child)
        child['parent_path'] = 'relative'
        with self.assertRaisesRegex(AuthoringError, 'absolute USD prim path'):
            author(self.stage, 'field', child)

    def test_stamp_controls_author_and_red_guide(self):
        v = defaults('field')
        v.update(path='/World/Thing', stamp=True, use_stamp_voxel_size=True,
                 stamp_voxel_size=0.05, use_stamp_bounds=True,
                 stamp_bounds_min=(-1, -2, -3), stamp_bounds_max=(1, 2, 3),
                 show_stamp_bounds=True)
        prim = author(self.stage, 'field', v)
        self.assertEqual(prim.attrs['pbvfx:stampVoxelSize'].value, 0.05)
        self.assertTrue(prim.attrs['pbvfx:useStampBounds'].value)
        self.assertEqual(prim.attrs['pbvfx:stampBoundsMin'].value, (-1, -2, -3))
        guide = self.stage.GetPrimAtPath('/World/Thing/__physvfx_stamp_bounds')
        self.assertTrue(guide.attrs['pbvfx:preview'].value)
        self.assertEqual(guide.attrs['primvars:displayColor'].value, [(1, 0, 0)])
        self.assertEqual(min(p[2] for p in guide.attrs['Points'].value), -3)
        v['show_stamp_bounds'] = False
        author(self.stage, 'field', v)
        self.assertEqual(guide.attrs['Visibility'].value, 'invisible')

    def test_plane_grid_follows_normal_and_can_be_hidden(self):
        for kind in ('plane', 'infinite_plane'):
            stage = Stage()
            v = defaults('field'); v.update(kind=kind, normal=(1, 2, 3), plane_guide_size=7)
            author(stage, 'field', v)
            guide = stage.GetPrimAtPath('/World/PhysVFXField/__physvfx_plane_grid')
            self.assertTrue(guide.attrs['pbvfx:preview'].value)
            for point in guide.attrs['Points'].value:
                self.assertAlmostEqual(sum(a*b for a, b in zip(point, (1, 2, 3))), 0, places=6)
            v['show_preview'] = False
            author(stage, 'field', v)
            self.assertEqual(guide.attrs['Visibility'].value, 'invisible')

    def test_shadow_region_authors_bounds_and_viewport_guide(self):
        v = defaults('shadow_region')
        v.update(path='/World/Shadow', bounds_min=(-1,-2,-3), bounds_max=(1,2,3))
        prim = author(self.stage, 'shadow_region', v)
        self.assertTrue(prim.attrs['pbvfx:shadowRegion'].value)
        self.assertEqual(prim.attrs['pbvfx:shadowBoundsMin'].value, (-1,-2,-3))
        guide = self.stage.GetPrimAtPath('/World/Shadow/__physvfx_bounds')
        self.assertTrue(guide.attrs['pbvfx:preview'].value)
        self.assertEqual(guide.attrs['primvars:displayColor'].value, [(1.0, 0.0, 0.0)])

    def test_shadow_cache_node_targets_existing_region(self):
        region_values = defaults('shadow_region'); region_values['path'] = '/World/Shadow'
        region = author(self.stage, 'shadow_region', region_values)
        v = defaults('shadow_cache')
        v.update(region_path='/World/Shadow', shadow_cache_dir='/tmp/shadow', shadow_cache_load=True)
        author(self.stage, 'shadow_cache', v)
        self.assertEqual(region.attrs['pbvfx:shadowCacheDir'].value, '/tmp/shadow')
        self.assertTrue(region.attrs['pbvfx:shadowCacheLoad'].value)
        v['region_path'] = '/World/Absent'
        with self.assertRaises(AuthoringError): author(self.stage, 'shadow_cache', v)

    def test_preview_geometry_tracks_field_bounds_and_can_be_hidden(self):
        v = defaults('field'); v.update(kind='isf_torus', path='/World/Torus', majorRadius=2.0, minorRadius=0.5)
        prim = author(self.stage, 'field', v)
        proxy = self.stage.GetPrimAtPath('/World/Torus/__physvfx_bounds')
        surface = self.stage.GetPrimAtPath('/World/Torus/__physvfx_surface')
        self.assertEqual(surface.type_name, 'Mesh')
        self.assertTrue(surface.attrs['pbvfx:preview'].value)
        self.assertGreater(len(surface.attrs['Points'].value), 0)
        self.assertEqual(proxy.type_name, 'BasisCurves')
        self.assertTrue(proxy.attrs['pbvfx:preview'].value)
        points = proxy.attrs['Points'].value
        self.assertEqual(len(points), 24)
        self.assertEqual(min(point[0] for point in points), -2.5)
        self.assertEqual(max(point[0] for point in points), 2.5)
        v['majorRadius'] = 3.0
        author(self.stage, 'field', v)
        self.assertEqual(max(point[0] for point in proxy.attrs['Points'].value), 3.5)
        v['show_preview'] = False
        author(self.stage, 'field', v)
        self.assertEqual(proxy.attrs['Visibility'].value, 'invisible')
        self.assertEqual(surface.attrs['Visibility'].value, 'invisible')
        self.assertEqual(prim.attrs['pbvfx:isf_type'].value, 'isf_torus')

    def test_torus_surface_tracks_authored_axis(self):
        v = defaults('field'); v.update(kind='isf_torus', path='/World/T', majorRadius=2.0, minorRadius=0.5)
        author(self.stage, 'field', v)
        surface = self.stage.GetPrimAtPath('/World/T/__physvfx_surface')
        points = surface.attrs['Points'].value
        extent = [max(abs(p[i]) for p in points) for i in range(3)]
        self.assertGreater(extent[0], 2.2)
        self.assertLess(extent[1], 0.65)
        v['normal'] = (1.0, 0.0, 0.0)
        author(self.stage, 'field', v)
        points = surface.attrs['Points'].value
        extent = [max(abs(p[i]) for p in points) for i in range(3)]
        self.assertLess(extent[0], 0.65)
        self.assertGreater(extent[1], 2.2)

    def test_analytic_surface_tracks_each_shape_parameter(self):
        cases = {
            'isf_torus': [('majorRadius', 1.8), ('minorRadius', 0.65), ('normal', (1, 0, 0))],
            'isf_cone': [('height', 3.0), ('theta', 0.8), ('normal', (1, 0, 0))],
            'isf_box': [('radius', 1.8), ('roundingExponent', 1)],
            'isf_ellipse': [('majorRadius', 1.8), ('minorRadius', 0.65), ('normal', (1, 0, 0))],
            'isf_cylinder': [('radius', 1.8), ('height', 3.0), ('normal', (1, 0, 0))],
        }
        for kind, changes in cases.items():
            for key, value in changes:
                with self.subTest(kind=kind, parameter=key):
                    stage = Stage()
                    v = defaults('field'); v.update(kind=kind, path='/World/Shape')
                    author(stage, 'field', v)
                    surface = stage.GetPrimAtPath('/World/Shape/__physvfx_surface')
                    before = list(surface.attrs['Points'].value)
                    v[key] = value
                    author(stage, 'field', v)
                    self.assertNotEqual(before, surface.attrs['Points'].value)

    def test_reserved_preview_path_is_not_overwritten(self):
        self.stage.DefinePrim('/World/Thing/__physvfx_bounds', 'Mesh')
        v = defaults('field'); v.update(path='/World/Thing', kind='isf_torus')
        with self.assertRaisesRegex(AuthoringError, 'reserved preview path'):
            author(self.stage, 'field', v)

    def test_all_wisp_parameters_are_authored(self):
        v = defaults('field'); v.update(kind='wisp', path='/World/Wisp', cache_name='named')
        prim = author(self.stage, 'field', v)
        expected = ['wispDots', 'wispDensity', 'wispClump', 'wispPscale', 'wispSeed',
                    'wispMin', 'wispMax', 'wispDisplacement']
        for prefix in ('wispNoise1', 'wispNoise2'):
            expected.extend(prefix + suffix for suffix in
                            ('Roughness', 'Octaves', 'Translation', 'Frequency', 'FrequencyJump'))
        for name in expected:
            self.assertIn('pbvfx:' + name, prim.attrs)

    def test_sphere_radius_inherits_usd_unless_overridden(self):
        v = defaults('field')
        prim = author(self.stage, 'field', v)
        self.assertNotIn('pbvfx:radius', prim.attrs)
        v.update(override_radius=True, radius=2.5)
        self.assertEqual(author(self.stage, 'field', v).attrs['pbvfx:radius'].value, 2.5)
        self.assertEqual(prim.attrs['Radius'].value, 2.5)
        self.assertIsNone(self.stage.GetPrimAtPath('/World/PhysVFXField/__physvfx_surface'))
        v['radius'] = 4
        author(self.stage, 'field', v)
        self.assertEqual(prim.attrs['Radius'].value, 4)

    def test_operations_write_ordered_relationships_and_correct_parameters(self):
        a = defaults('field'); a.update(path='/World/A')
        b = defaults('field'); b.update(path='/World/B')
        author(self.stage, 'field', a); author(self.stage, 'field', b)
        for op, _ in OPERATIONS:
            with self.subTest(operation=op):
                v = defaults('operation'); v.update(path='/World/Op_' + op, operation=op,
                    input_a='/World/A', input_b='/World/B')
                prim = author(self.stage, 'operation', v)
                self.assertEqual(prim.attrs['pbvfx:operation'].value, op)
                expected = ['/World/A'] if op in ('pyro', 'noise_warp', 'terrain_displace') else ['/World/A', '/World/B']
                self.assertEqual(prim.rels['pbvfx:inputs'].targets, expected)
                self.assertNotIn('pbvfx:boundsMax', prim.attrs)
                if op == 'pyro': self.assertIn('pbvfx:iterations', prim.attrs)
                if op == 'noise_warp': self.assertIn('pbvfx:normal', prim.attrs)
                if op == 'terrain_displace':
                    self.assertEqual(prim.attrs['pbvfx:terrainIterations'].value, 1)
                    self.assertEqual(prim.attrs['pbvfx:terrainAmpPos'].value, 1.0)

    def test_camera_light_settings_and_shadow_override(self):
        camera = author(self.stage, 'camera', defaults('camera'))
        self.assertEqual(camera.attrs['Projection'].value, 'perspective')
        self.assertEqual(camera.attrs['ClippingRange'].value, (0.1, 100.0))
        guide = self.stage.GetPrimAtPath('/World/Camera/__physvfx_camera_range')
        self.assertTrue(guide.attrs['pbvfx:preview'].value)
        self.assertEqual(guide.type_name, 'BasisCurves')
        v = defaults('camera'); v['show_camera_preview'] = False
        author(self.stage, 'camera', v)
        self.assertEqual(guide.attrs['Visibility'].value, 'invisible')
        v = defaults('light'); v.update(override_shadow=True, shadowKappa=0.7)
        light = author(self.stage, 'light', v)
        self.assertEqual(light.attrs['pbvfx:shadowKappa'].value, 0.7)
        settings = author(self.stage, 'settings', defaults('settings'))
        self.assertEqual(settings.rels['Camera'].targets, ['/World/Camera'])
        self.assertEqual(settings.attrs['Resolution'].value, (960, 540))
        self.assertEqual(settings.attrs['pbvfx:densityVoxelSize'].value, 0.025)

    def test_terrain_noise_warp_authoring(self):
        v = defaults('field'); v['path'] = '/World/A'
        author(self.stage, 'field', v)
        op = defaults('operation')
        op.update(operation='noise_warp', input_a='/World/A', noise_type='fstn',
                  terrainAmpPos=2, terrainAmpNeg=3, terrainGammaPos=4,
                  terrainGammaNeg=0.5, terrainTransition=0.2)
        prim = author(self.stage, 'operation', op)
        self.assertEqual(prim.attrs['pbvfx:noiseType'].value, 'fstn')
        for key in ('terrainAmpPos', 'terrainAmpNeg', 'terrainGammaPos', 'terrainGammaNeg', 'terrainTransition'):
            self.assertEqual(prim.attrs['pbvfx:' + key].value, op[key])
        op['terrainTransition'] = 0
        with self.assertRaises(AuthoringError):
            author(self.stage, 'operation', op)

    def test_signed_pyro_ignores_old_bounds_controls(self):
        v = defaults('field'); v['path'] = '/World/A'
        author(self.stage, 'field', v)
        op = defaults('operation')
        op.update(operation='pyro', input_a='/World/A', amplitude=-0.5,
                  use_pyro_bounds=True, bounds_min=(-4, -3, -2), bounds_max=(4, 3, 2))
        prim = author(self.stage, 'operation', op)
        self.assertEqual(prim.attrs['pbvfx:amplitude'].value, -0.5)
        self.assertNotIn('pbvfx:usePyroBounds', prim.attrs)
        self.assertNotIn('pbvfx:boundsMin', prim.attrs)

    def test_camera_guide_points_use_ray_distance(self):
        import math
        from physvfx_houdini.preview import camera_range_lines
        lines = camera_range_lines(2, 8, 20, 10, 25)
        for line in lines:
            for point in line:
                self.assertTrue(any(math.isclose(math.sqrt(sum(x*x for x in point)), r)
                                    for r in (2, 8)))

    def test_custom_color_and_validation_errors(self):
        v = defaults('field'); v.update(color_mode='physvfx', color=(1, 0.2, 0.3))
        prim = author(self.stage, 'field', v)
        self.assertEqual(prim.attrs['pbvfx:color'].typ, 'Color3f')
        prim.CreateAttribute('primvars:displayColor', 'Color3fArray').Set([(1, 1, 1)])
        with self.assertRaisesRegex(AuthoringError, 'takes precedence'):
            author(self.stage, 'field', v)
        v.update(path='/World/Bad', cache_name='../unsafe')
        with self.assertRaisesRegex(AuthoringError, 'Cache name'):
            author(self.stage, 'field', v)
        v.update(path='/World/Bad', cache_name='', kind='plane', bounds_min=(1, 0, 0), bounds_max=(0, 1, 1))
        with self.assertRaisesRegex(AuthoringError, 'bounds minimum'):
            author(self.stage, 'field', v)
        op = defaults('operation'); op.update(input_a='/World/Missing', input_b='/World/PhysVFXField')
        with self.assertRaisesRegex(AuthoringError, 'does not exist'):
            author(self.stage, 'operation', op)


if __name__ == '__main__': unittest.main()

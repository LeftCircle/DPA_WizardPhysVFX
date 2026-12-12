"""Author the USD contract understood by python/usd_sphere_scene.py.

Functions take ordinary Python dictionaries so they also work without Houdini
when the OpenUSD Python bindings are installed. Units are USD stage units.
"""
import math
import re

from .schema import FIELD_KINDS, OPERATIONS
from .spline_channels import CHANNELS, default_guides, resolve_guides


class AuthoringError(ValueError):
    pass


def _pxr():
    from pxr import Gf, Sdf, UsdGeom, UsdLux, UsdRender
    return Gf, Sdf, UsdGeom, UsdLux, UsdRender


def _path(text, label):
    _, Sdf, _, _, _ = _pxr()
    try:
        result = Sdf.Path(str(text).strip())
        if not result.IsAbsolutePath() or not result.IsPrimPath() or result == Sdf.Path.absoluteRootPath:
            raise ValueError()
        return result
    except (ValueError, TypeError, RuntimeError) as exc:
        raise AuthoringError(f'{label} must be an absolute USD prim path') from exc


def _number(value, label, minimum=None, strict=False):
    try:
        value = float(value)
    except (ValueError, TypeError) as exc:
        raise AuthoringError(f'{label} must be a finite number') from exc
    if not math.isfinite(value) or (minimum is not None and (value <= minimum if strict else value < minimum)):
        raise AuthoringError(f'{label} is out of range')
    return value


def _vec(value, size, label):
    if not isinstance(value, (tuple, list)) or len(value) != size:
        raise AuthoringError(f'{label} must have {size} components')
    return tuple(_number(x, label) for x in value)


def _normal(value, label='Normal'):
    result = _vec(value, 3, label)
    if sum(x * x for x in result) <= 1e-20:
        raise AuthoringError(f'{label} must be nonzero')
    return result


def _bounds(values):
    lo = _vec(values['bounds_min'], 3, 'Bounds minimum')
    hi = _vec(values['bounds_max'], 3, 'Bounds maximum')
    if any(a >= b for a, b in zip(lo, hi)):
        raise AuthoringError('Each bounds minimum must be less than its maximum')
    return lo, hi


def _positive(value, name):
    return _number(value, name, 0, strict=True)


def _integer(value, name, minimum, maximum=2147483647):
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise AuthoringError(f'{name} must be an integer between {minimum} and {maximum}')
    return value


def _color(value):
    rgb = _vec(value, 3, 'Color')
    if min(rgb) < 0:
        raise AuthoringError('Color components must be non-negative')
    return rgb


def _cache_name(value):
    value = str(value)
    if value and not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', value):
        raise AuthoringError('Cache name must start with a letter or digit and contain only letters, digits, _, - or .')
    return value


def _tag(prim, name):
    attr = prim.GetAttribute('pbvfx:' + name)
    if not attr:
        return None
    value = attr.Get()
    if value is None:
        raise AuthoringError(f'{prim.GetPath()}: pbvfx:{name} has no default value; fix it upstream')
    return value


def _existing_or_create(stage, path, create, type_name):
    prim = stage.GetPrimAtPath(path)
    if not prim:
        if not create:
            raise AuthoringError(f'{path}: prim does not exist')
        prim = stage.DefinePrim(path, type_name)
    if not prim:
        raise AuthoringError(f'{path}: could not define prim')
    if prim.IsInstanceProxy():
        raise AuthoringError(f'{path}: cannot edit an instance proxy; edit its source instead')
    return prim


def _attr(prim, name, type_name, value):
    _, Sdf, _, _, _ = _pxr()
    type_value = getattr(Sdf.ValueTypeNames, type_name)
    existing = prim.GetAttribute('pbvfx:' + name)
    if existing and existing.GetTypeName() != type_value:
        raise AuthoringError(f'{prim.GetPath()}: pbvfx:{name} has an incompatible USD type')
    prim.CreateAttribute('pbvfx:' + name, type_value, custom=True).Set(value)


def _float(prim, name, value):
    _attr(prim, name, 'Float', value)


def _float3(prim, name, value, point=False):
    Gf, _, _, _, _ = _pxr()
    _attr(prim, name, 'Point3f' if point else 'Float3', Gf.Vec3f(*value))


def _stamp(prim, values):
    _attr(prim, 'stamp', 'Bool', bool(values['stamp']))
    size = _positive(values.get('stamp_voxel_size', 0.025), 'Object density voxel size') if values.get('use_stamp_voxel_size', False) else 0.0
    _float(prim, 'stampVoxelSize', size)
    enabled = bool(values.get('use_stamp_bounds', False))
    _attr(prim, 'useStampBounds', 'Bool', enabled)
    if enabled or values.get('show_stamp_bounds', False):
        lo = _vec(values.get('stamp_bounds_min', (-2, -2, -2)), 3, 'Stamp bounds minimum')
        hi = _vec(values.get('stamp_bounds_max', (2, 2, 2)), 3, 'Stamp bounds maximum')
        if any(a >= b for a, b in zip(lo, hi)):
            raise AuthoringError('Each stamp bounds minimum must be less than its maximum')
        _float3(prim, 'stampBoundsMin', lo, point=True)
        _float3(prim, 'stampBoundsMax', hi, point=True)
    # An empty authored string also overrides an upstream cache name.
    name = _cache_name(values['cache_name'])
    static = bool(values.get('static_cache', False))
    if static and not name:
        raise AuthoringError('Static Stamp Cache requires a Stamp Cache Name')
    _attr(prim, 'cacheName', 'String', name)
    _attr(prim, 'staticStampCache', 'Bool', static)


def _display_color(prim, values):
    mode = values['color_mode']
    if mode == 'inherit':
        return
    if mode not in ('display', 'physvfx'):
        raise AuthoringError(f'Unknown color authoring mode: {mode}')
    Gf, Sdf, UsdGeom, _, _ = _pxr()
    color = _color(values['color'])
    if mode == 'physvfx':
        # The renderer prioritizes any authored displayColor over pbvfx:color.
        existing = prim.GetAttribute('primvars:displayColor')
        if existing and existing.Get() is not None:
            raise AuthoringError(f'{prim.GetPath()}: displayColor takes precedence; use USD Display Color or remove it upstream')
        _attr(prim, 'color', 'Color3f', Gf.Vec3f(*color))
    else:
        primvar = UsdGeom.PrimvarsAPI(prim).CreatePrimvar(
            'displayColor', Sdf.ValueTypeNames.Color3fArray, UsdGeom.Tokens.constant)
        primvar.Set([Gf.Vec3f(*color)])


def _write_bounds(prim, values):
    lo, hi = _bounds(values)
    _float3(prim, 'boundsMin', lo, point=True)
    _float3(prim, 'boundsMax', hi, point=True)


def _write_wisp(prim, v):
    _integer(v['wispDots'], 'Dot count', 1)
    _integer(v['wispSeed'], 'Seed', -2147483648)
    for name in ('wispDensity', 'wispClump', 'wispPscale'):
        _positive(v[name], name)
    lo, hi = _number(v['wispMin'], 'Sample minimum'), _number(v['wispMax'], 'Sample maximum')
    if lo >= hi:
        raise AuthoringError('Wisp sample minimum must be less than maximum')
    _attr(prim, 'wispDots', 'Int', v['wispDots'])
    _attr(prim, 'wispSeed', 'Int', v['wispSeed'])
    for name in ('wispDensity', 'wispClump', 'wispPscale', 'wispMin', 'wispMax'):
        _float(prim, name, float(v[name]))
    _float3(prim, 'wispDisplacement', _vec(v['wispDisplacement'], 3, 'Wisp displacement'))
    for prefix in ('wispNoise1', 'wispNoise2'):
        for suffix in ('Roughness', 'Octaves', 'Frequency', 'FrequencyJump'):
            name = prefix + suffix
            value = _number(v[name], name, 0, strict=suffix != 'Roughness')
            _float(prim, name, value)
        name = prefix + 'Translation'
        _float3(prim, name, _vec(v[name], 3, name))


def author_field(stage, v):
    _, _, UsdGeom, _, _ = _pxr()
    kind = v['kind']
    if kind not in dict(FIELD_KINDS):
        raise AuthoringError(f'Unsupported field type: {kind}')
    path = _path(v['path'], 'Prim path')
    parent_text = str(v.get('parent_path', '')).strip()
    if parent_text:
        parent_path = _path(parent_text, 'Parent prim path')
        if not stage.GetPrimAtPath(parent_path):
            raise AuthoringError(f'{parent_path}: parent prim does not exist in the upstream stage')
        child_name = str(path).rsplit('/', 1)[-1]
        path = _path(str(parent_path) + '/' + child_name, 'Child prim path')
    # Validate these before mutating the stage.
    _cache_name(v['cache_name'])
    if v['color_mode'] != 'inherit':
        _color(v['color'])
    if kind in ('plane', 'infinite_plane'):
        if kind == 'plane':
            _bounds(v)
        _normal(v['normal'])
        _positive(v.get('plane_guide_size', 5.0), 'Plane grid half size')
    if kind == 'mesh' and not stage.GetPrimAtPath(path):
        raise AuthoringError(f'{path}: select an existing USD Mesh')
    prim = _existing_or_create(stage, path, bool(v['create']),
                               'Sphere' if kind == 'isf_sphere' else 'Xform')
    if _tag(prim, 'operation') is not None or _tag(prim, 'velocityKind') is not None or _tag(prim, 'forceKind') is not None:
        raise AuthoringError(f'{path}: operation and velocity prims cannot also be field prims')
    old_isf, old_type = _tag(prim, 'isf_type'), _tag(prim, 'field_type')
    if kind == 'mesh':
        if not prim.IsA(UsdGeom.Mesh):
            raise AuthoringError(f'{path}: mesh mode requires a USD Mesh')
        if old_isf is not None or old_type is not None:
            raise AuthoringError(f'{path}: remove upstream field tags before using mesh mode')
        _float(prim, 'meshHalfWidth', _positive(v['meshHalfWidth'], 'Mesh half width'))
    elif kind.startswith('isf_'):
        if old_type is not None:
            raise AuthoringError(f'{path}: remove upstream pbvfx:field_type before assigning an ISF')
        if kind == 'isf_sphere' and not v['override_radius'] and _tag(prim, 'radius') is not None:
            raise AuthoringError(f'{path}: remove upstream pbvfx:radius or enable Override Sphere Radius')
        _attr(prim, 'isf_type', 'Token', kind)
        if (kind == 'isf_sphere' and v['override_radius']) or kind in ('isf_box', 'isf_cylinder'):
            _float(prim, 'radius', _positive(v['radius'], 'Radius'))
        if kind == 'isf_sphere' and v['override_radius'] and prim.IsA(UsdGeom.Sphere):
            # The native USD sphere is the viewport geometry. Keep it in sync
            # with the PhysVFX override instead of drawing two different spheres.
            UsdGeom.Sphere(prim).CreateRadiusAttr().Set(float(v['radius']))
        if kind in ('isf_torus', 'isf_ellipse'):
            for name in ('majorRadius', 'minorRadius'):
                _float(prim, name, _positive(v[name], name))
        if kind in ('isf_cone', 'isf_cylinder'):
            _float(prim, 'height', _positive(v['height'], 'Height'))
        if kind in ('isf_torus', 'isf_cone', 'isf_ellipse', 'isf_cylinder'):
            _float3(prim, 'normal', _normal(v['normal']))
        if kind == 'isf_cone':
            theta = _positive(v['theta'], 'Cone angle')
            if theta >= math.pi / 2:
                raise AuthoringError('Cone angle must be less than pi/2 radians')
            _float(prim, 'theta', theta)
        if kind == 'isf_box':
            _attr(prim, 'roundingExponent', 'Int', _integer(v['roundingExponent'], 'Box exponent', 1))
    else:
        if old_isf is not None or (old_type is not None and str(old_type) != kind):
            raise AuthoringError(f'{path}: remove incompatible upstream field tags before assigning {kind}')
        _attr(prim, 'field_type', 'Token', kind)
        if kind in ('plane', 'infinite_plane'):
            _float3(prim, 'normal', _normal(v['normal']))
            if kind == 'plane':
                _write_bounds(prim, v)
        else:
            _write_wisp(prim, v)
    _stamp(prim, v)
    _display_color(prim, v)
    from .preview import author_preview
    try:
        author_preview(stage, prim, kind, dict(v, show_preview=False) if kind == 'infinite_plane' else v)
        from .preview import author_plane_grid
        author_plane_grid(stage, prim, kind, v)
        from .preview import author_stamp_preview
        author_stamp_preview(stage, prim, v)
    except ValueError as exc:
        raise AuthoringError(str(exc)) from exc
    return prim


def author_wisp_spline(stage, v):
    Gf, _, UsdGeom, _, _ = _pxr()
    path = _path(v['path'], 'Spline prim path')
    parent = str(v.get('parent_path', '')).strip()
    if parent:
        parent = _path(parent, 'Parent prim path')
        if not stage.GetPrimAtPath(parent):
            raise AuthoringError(f'{parent}: parent prim does not exist in the upstream stage')
        path = _path(str(parent) + '/' + str(path).rsplit('/', 1)[-1], 'Spline prim path')
    _integer(v['dots'], 'Dot count', 1)
    _integer(v['seed'], 'Seed', -2147483648)
    flow_offset = _number(v.get('flow_offset', 0.0), 'Spline flow offset')
    _cache_name(v['cache_name'])
    _positive(v['guide_size'], 'Guide marker size')
    if v['use_stamp_voxel_size']:
        _positive(v['stamp_voxel_size'], 'Object density voxel size')
    try:
        if 'spline_samples' in v and 'guide_positions' in v:
            positions, samples = v['guide_positions'], v['spline_samples']
        else:
            data = dict(v)
            if data.get('guides') is None:
                data['guides'] = default_guides()
            positions, samples = resolve_guides(data)
    except (KeyError, ValueError, TypeError) as exc:
        raise AuthoringError(str(exc)) from exc
    prim = _existing_or_create(stage, path, True, 'Xform')
    if prim.IsA(UsdGeom.Gprim) or _tag(prim, 'isf_type') is not None or _tag(prim, 'operation') is not None or _tag(prim, 'forceKind') is not None:
        raise AuthoringError(f'{path}: choose a separate Xform for the wisp spline')
    old_type = _tag(prim, 'field_type')
    if old_type is not None and old_type != 'wisp_spline':
        raise AuthoringError(f'{path}: remove incompatible upstream field tags')
    _attr(prim, 'field_type', 'Token', 'wisp_spline')
    _attr(prim, 'splineDots', 'Int', v['dots'])
    _attr(prim, 'splineSeed', 'Int', v['seed'])
    _attr(prim, 'splineFlowOffset', 'Float', flow_offset)
    _attr(prim, 'splinePositions', 'Point3fArray', [Gf.Vec3f(*g['position']) for g in samples])
    for name, _, kind, _ in CHANNELS:
        data = [Gf.Vec3f(*g[name]) if kind == 'vector' else float(g[name]) for g in samples]
        _attr(prim, 'spline_' + name, 'Float3Array' if kind == 'vector' else 'FloatArray', data)
    _stamp(prim, dict(v, stamp=False))
    _display_color(prim, v)
    from .preview import author_wisp_spline_preview
    try:
        author_wisp_spline_preview(stage, prim, positions, v, [g['position'] for g in samples])
    except ValueError as exc:
        raise AuthoringError(str(exc)) from exc
    return prim


def author_operation(stage, v):
    _, Sdf, UsdGeom, _, _ = _pxr()
    name = v['operation']
    if name not in dict(OPERATIONS):
        raise AuthoringError(f'Unsupported field operation: {name}')
    path = _path(v['path'], 'Operation path')
    targets = [_path(v['input_a'], 'Input A')]
    if name not in ('pyro', 'noise_warp', 'terrain_displace'):
        targets.append(_path(v['input_b'], 'Input B'))
    if path in targets:
        raise AuthoringError('An operation cannot reference itself')
    for target in targets:
        source = stage.GetPrimAtPath(target)
        if not source:
            raise AuthoringError(f'{target}: input prim does not exist in the upstream stage')
        if not (source.IsA(UsdGeom.Mesh) or _tag(source, 'field_type') is not None or
                _tag(source, 'isf_type') is not None or _tag(source, 'operation') is not None):
            raise AuthoringError(f'{target}: input is not a PhysVFX field, operation, or USD Mesh')
    _cache_name(v['cache_name'])
    if v['color_mode'] != 'inherit':
        _color(v['color'])
    if name in ('pyro', 'noise_warp', 'terrain_displace'):
        for key in ('octaves', 'frequency', 'frequencyJump'):
            _positive(v[key], key)
        _number(v['roughness'], 'roughness', 0)
        _number(v['amplitude'], 'amplitude', None if name == 'pyro' else 0)
        _vec(v['noiseTranslation'], 3, 'Noise translation')
        if name == 'pyro':
            _positive(v['gamma'], 'Gamma')
            _integer(v['iterations'], 'Iterations', 1)
        elif name == 'terrain_displace':
            for key in ('terrainAmpPos', 'terrainAmpNeg'):
                _number(v.get(key, 1.0), key, 0)
            for key, default in (('terrainGammaPos', 1.0), ('terrainGammaNeg', 1.0), ('terrainTransition', 0.3)):
                _positive(v.get(key, default), key)
            _integer(v.get('terrainIterations', 1), 'Terrain iterations', 1)
        else:
            _normal(v['normal'], 'Warp direction')
            noise_type = v.get('noise_type', 'fspn')
            if noise_type not in ('fspn', 'fstn'):
                raise AuthoringError('Unsupported warp noise type')
            if noise_type == 'fstn':
                for key in ('terrainAmpPos', 'terrainAmpNeg'):
                    _number(v.get(key, 1.0), key, 0)
                for key, default in (('terrainGammaPos', 1.0), ('terrainGammaNeg', 1.0), ('terrainTransition', 0.3)):
                    _positive(v.get(key, default), key)
    prim = _existing_or_create(stage, path, True, 'Xform')
    if (prim.IsA(UsdGeom.Gprim) or _tag(prim, 'field_type') is not None or
            _tag(prim, 'isf_type') is not None or _tag(prim, 'velocityKind') is not None or _tag(prim, 'forceKind') is not None):
        raise AuthoringError(f'{path}: choose a separate Xform for the operation')
    _attr(prim, 'operation', 'Token', name)
    prim.CreateRelationship('pbvfx:inputs', custom=True).SetTargets(targets)
    if name in ('pyro', 'noise_warp', 'terrain_displace'):
        for key in ('roughness', 'octaves', 'frequency', 'frequencyJump', 'amplitude'):
            _float(prim, key, float(v[key]))
        _float3(prim, 'noiseTranslation', _vec(v['noiseTranslation'], 3, 'Noise translation'))
        if name == 'pyro':
            _float(prim, 'gamma', float(v['gamma']))
            _attr(prim, 'iterations', 'Int', v['iterations'])
        elif name == 'terrain_displace':
            for key, default in (('terrainAmpPos', 1.0), ('terrainAmpNeg', 1.0),
                                 ('terrainGammaPos', 1.0), ('terrainGammaNeg', 1.0),
                                 ('terrainTransition', 0.3)):
                _float(prim, key, float(v.get(key, default)))
            _attr(prim, 'terrainIterations', 'Int', v.get('terrainIterations', 1))
        else:
            _float3(prim, 'normal', _normal(v['normal'], 'Warp direction'))
            noise_type = v.get('noise_type', 'fspn')
            _attr(prim, 'noiseType', 'Token', noise_type)
            if noise_type == 'fstn':
                for key, default in (('terrainAmpPos', 1.0), ('terrainAmpNeg', 1.0),
                                     ('terrainGammaPos', 1.0), ('terrainGammaNeg', 1.0),
                                     ('terrainTransition', 0.3)):
                    _float(prim, key, float(v.get(key, default)))
    _stamp(prim, v)
    _display_color(prim, v)
    from .preview import author_stamp_preview
    try:
        author_stamp_preview(stage, prim, v)
    except ValueError as exc:
        raise AuthoringError(str(exc)) from exc
    return prim


def author_velocity(stage, v):
    _, _, UsdGeom, _, _ = _pxr()
    path = _path(v['path'], 'Velocity path')
    kind = str(v['velocity_type'])
    if kind not in ('constant', 'perlin', 'vdb'):
        raise AuthoringError('Unsupported velocity type')
    volume_path = None
    if kind == 'vdb':
        volume_path = _path(v['velocity_volume'], 'Velocity volume path')
        volume = stage.GetPrimAtPath(volume_path)
        if not volume or getattr(volume, 'GetTypeName', lambda: '')() != 'Volume':
            raise AuthoringError(f'{volume_path}: select an existing USD Volume')
        if volume_path == path:
            raise AuthoringError('Velocity prim and volume path must be different')
    base = _vec(v['velocity_base'], 3, 'Base velocity')
    translation = _vec(v['translation'], 3, 'Noise translation')
    amplitude = _number(v['velocity_amplitude'], 'Noise amplitude', 0)
    roughness = _number(v['roughness'], 'Roughness', 0)
    octaves = _positive(v['octaves'], 'Octaves')
    frequency = _positive(v['frequency'], 'Frequency')
    jump = _positive(v['frequency_jump'], 'Frequency jump')
    prim = _existing_or_create(stage, path, True, 'Xform')
    if (prim.IsA(UsdGeom.Gprim) or _tag(prim, 'field_type') is not None or
            _tag(prim, 'isf_type') is not None or _tag(prim, 'operation') is not None or _tag(prim, 'forceKind') is not None):
        raise AuthoringError(f'{path}: choose a separate Xform for the velocity field')
    _attr(prim, 'velocityKind', 'Token', kind)
    prim.CreateRelationship('pbvfx:velocityVolume', custom=True).SetTargets([volume_path] if volume_path else [])
    _float3(prim, 'velocityBase', base)
    _float3(prim, 'velocityNoiseTranslation', translation)
    for name, val in (('velocityNoiseAmplitude', amplitude), ('velocityNoiseRoughness', roughness),
                      ('velocityNoiseOctaves', octaves), ('velocityNoiseFrequency', frequency),
                      ('velocityNoiseFrequencyJump', jump)):
        _float(prim, name, val)
    return prim


def author_force(stage, v):
    _, _, UsdGeom, _, _ = _pxr()
    path = _path(v['path'], 'Force path')
    kind = str(v['force_type'])
    if kind not in ('constant', 'perlin'):
        raise AuthoringError('Unsupported force type')
    acceleration = _vec(v['acceleration'], 3, 'Constant acceleration')
    translation = _vec(v['translation'], 3, 'Noise translation')
    drift = _vec(v['drift'], 3, 'Noise drift velocity')
    amplitude = _number(v['amplitude'], 'Noise acceleration', 0)
    roughness = _number(v['roughness'], 'Roughness', 0)
    octaves = _positive(v['octaves'], 'Octaves')
    frequency = _positive(v['frequency'], 'Frequency')
    jump = _positive(v['frequency_jump'], 'Frequency jump')
    prim = _existing_or_create(stage, path, True, 'Xform')
    if (prim.IsA(UsdGeom.Gprim) or _tag(prim, 'field_type') is not None or
            _tag(prim, 'isf_type') is not None or _tag(prim, 'operation') is not None or
            _tag(prim, 'velocityKind') is not None):
        raise AuthoringError(f'{path}: choose a separate Xform for the force')
    _attr(prim, 'forceKind', 'Token', kind)
    _float3(prim, 'forceAcceleration', acceleration)
    _float3(prim, 'forceNoiseTranslation', translation)
    _float3(prim, 'forceNoiseDrift', drift)
    for name, value in (('forceNoiseAmplitude', amplitude), ('forceNoiseRoughness', roughness),
                        ('forceNoiseOctaves', octaves), ('forceNoiseFrequency', frequency),
                        ('forceNoiseFrequencyJump', jump)):
        _float(prim, name, value)
    return prim


def author_advection(stage, v):
    _, _, UsdGeom, _, _ = _pxr()
    path = _path(v['path'], 'Advection output path')
    density_path = _path(v['density_path'], 'Initial density path')
    velocity_path = _path(v['velocity_path'], 'Initial velocity path')
    collision_text = str(v.get('collision_path', '')).strip()
    collision_path = _path(collision_text, 'Collision path') if collision_text else None
    force_text = str(v.get('force_path', '')).strip()
    force_path = _path(force_text, 'Force path') if force_text else None
    if path in (density_path, velocity_path, collision_path, force_path) or density_path == collision_path:
        raise AuthoringError('Advection output, density, and collision paths must be distinct')
    for target in (density_path, collision_path):
        if target is None: continue
        source = stage.GetPrimAtPath(target)
        if not source or not (source.IsA(UsdGeom.Mesh) or getattr(source, 'GetTypeName', lambda: '')() == 'Volume' or _tag(source, 'field_type') is not None or
                              _tag(source, 'isf_type') is not None or _tag(source, 'operation') is not None):
            raise AuthoringError(f'{target}: select an existing PhysVFX field, operation, USD Mesh, or USD Volume')
    velocity = stage.GetPrimAtPath(velocity_path)
    if not velocity or _tag(velocity, 'velocityKind') is None:
        raise AuthoringError(f'{velocity_path}: select an existing PhysVFX Velocity prim')
    if force_path:
        force = stage.GetPrimAtPath(force_path)
        if not force or _tag(force, 'forceKind') not in ('constant', 'perlin'):
            raise AuthoringError(f'{force_path}: select an existing PhysVFX Force prim')
    lo, hi = _bounds(v)
    velocity_voxel = _positive(v['velocity_voxel'], 'Velocity voxel size')
    cm_voxel = _positive(v['cm_voxel'], 'CM voxel size') if v['override_cm_voxel'] else 0.0
    time_scale = _positive(v['time_scale'], 'Simulation time scale')
    emission_rate = _number(v.get('emission_rate', 1.0), 'Emission rate', 0)
    boundary = str(v['boundary_mode'])
    if boundary not in ('free_slip', 'no_slip'):
        raise AuthoringError('Unsupported collision boundary mode')
    for key in ('boundary_iterations', 'substeps', 'igs_steps'):
        _integer(v[key], key, 1)
    for key in ('start_frame', 'current_frame'):
        _integer(v[key], key, -2147483648)
    prim = _existing_or_create(stage, path, True, 'Xform')
    old_operation = _tag(prim, 'operation')
    if (prim.IsA(UsdGeom.Gprim) or _tag(prim, 'field_type') is not None or
            _tag(prim, 'isf_type') is not None or _tag(prim, 'velocityKind') is not None or _tag(prim, 'forceKind') is not None or
            (old_operation is not None and str(old_operation) != 'advect')):
        raise AuthoringError(f'{path}: choose a separate Xform for advection')
    _attr(prim, 'operation', 'Token', 'advect')
    prim.CreateRelationship('pbvfx:inputs', custom=True).SetTargets([density_path])
    prim.CreateRelationship('pbvfx:velocityInput', custom=True).SetTargets([velocity_path])
    prim.CreateRelationship('pbvfx:collisionInput', custom=True).SetTargets([collision_path] if collision_path else [])
    prim.CreateRelationship('pbvfx:forceInput', custom=True).SetTargets([force_path] if force_path else [])
    _attr(prim, 'advectionRenderCollider', 'Bool', bool(v['render_collider']))
    _attr(prim, 'advectionBoundary', 'Token', boundary)
    _attr(prim, 'advectionContinuousEmission', 'Bool', bool(v.get('continuous_emission', False)))
    _attr(prim, 'advectionStartWithSource', 'Bool', bool(v.get('start_with_source', True)))
    _float(prim, 'advectionEmissionRate', emission_rate)
    stamp_density = bool(v.get('stamp_advected_density', False))
    density_voxel = (_positive(v.get('advected_density_voxel', 0.025), 'Advected density voxel size')
                     if stamp_density and v.get('override_advected_density_voxel', False) else 0.0)
    _attr(prim, 'advectionStampDensity', 'Bool', stamp_density)
    _float(prim, 'advectionDensityVoxel', density_voxel)
    cache_enabled = bool(v.get('use_advection_cache', False))
    cache_dir = str(v.get('advection_cache_dir', '')).strip()
    if cache_enabled and not cache_dir:
        raise AuthoringError('Advection Cache Directory is required when caching is enabled')
    _attr(prim, 'advectionCacheEnabled', 'Bool', cache_enabled)
    _attr(prim, 'advectionCacheDirectory', 'String', cache_dir)
    for name, val in (('advectionIterations', v['boundary_iterations']), ('advectionStartFrame', v['start_frame']),
                      ('advectionFrame', v['current_frame']), ('advectionSubsteps', v['substeps']),
                      ('advectionIGSSteps', v['igs_steps'])):
        _attr(prim, name, 'Int', int(val))
    for name, val in (('advectionVelocityVoxel', velocity_voxel), ('advectionCMVoxel', cm_voxel),
                      ('advectionTimeScale', time_scale)):
        _float(prim, name, val)
    _float3(prim, 'advectionBoundsMin', lo, point=True)
    _float3(prim, 'advectionBoundsMax', hi, point=True)
    from .preview import author_advection_bounds_preview
    try:
        author_advection_bounds_preview(stage, prim, lo, hi, v.get('show_simulation_bounds', True))
    except ValueError as exc:
        raise AuthoringError(str(exc)) from exc
    return prim


def author_camera(stage, v):
    Gf, _, UsdGeom, _, _ = _pxr()
    path = _path(v['path'], 'Camera path')
    focal = _positive(v['focal_length'], 'Focal length')
    horizontal = _positive(v['horizontal_aperture'], 'Horizontal aperture')
    vertical = _positive(v['vertical_aperture'], 'Vertical aperture')
    near, far = _vec(v['clipping'], 2, 'Clipping range')
    if near < 0 or far <= near:
        raise AuthoringError('Clipping requires 0 <= near < far')
    prim = _existing_or_create(stage, path, bool(v['create']), 'Camera')
    if not prim.IsA(UsdGeom.Camera):
        raise AuthoringError(f'{path}: expected a USD Camera')
    camera = UsdGeom.Camera(prim)
    camera.CreateProjectionAttr().Set(UsdGeom.Tokens.perspective)
    camera.CreateFocalLengthAttr().Set(focal)
    camera.CreateHorizontalApertureAttr().Set(horizontal)
    camera.CreateVerticalApertureAttr().Set(vertical)
    camera.CreateHorizontalApertureOffsetAttr().Set(0.0)
    camera.CreateVerticalApertureOffsetAttr().Set(0.0)
    camera.CreateClippingRangeAttr().Set(Gf.Vec2f(near, far))
    from .preview import author_camera_preview
    try:
        author_camera_preview(stage, prim, v)
    except ValueError as exc:
        raise AuthoringError(str(exc)) from exc
    return prim


def author_light(stage, v):
    Gf, _, _, UsdLux, _ = _pxr()
    path = _path(v['path'], 'Light path')
    color = _color(v['color'])
    intensity = _number(v['intensity'], 'Intensity', 0)
    exposure = _number(v['exposure'], 'Exposure')
    if v['override_shadow']:
        _number(v['shadowKappa'], 'Shadow kappa', 0)
    prim = _existing_or_create(stage, path, bool(v['create']), 'SphereLight')
    if not prim.IsA(UsdLux.SphereLight):
        raise AuthoringError(f'{path}: expected a USD SphereLight')
    api = UsdLux.LightAPI(prim)
    api.CreateColorAttr().Set(Gf.Vec3f(*color))
    api.CreateIntensityAttr().Set(intensity)
    api.CreateExposureAttr().Set(exposure)
    if v['override_shadow']:
        _float(prim, 'shadowKappa', float(v['shadowKappa']))
    return prim


def author_settings(stage, v):
    Gf, _, UsdGeom, _, UsdRender = _pxr()
    path = _path(v['path'], 'Settings path')
    camera_path = _path(v['camera'], 'Camera path')
    camera = stage.GetPrimAtPath(camera_path)
    if not camera or not camera.IsA(UsdGeom.Camera):
        raise AuthoringError(f'{camera_path}: select an existing USD Camera')
    resolution = v['resolution']
    if not isinstance(resolution, (tuple, list)) or len(resolution) != 2:
        raise AuthoringError('Resolution requires width and height')
    width, height = (_integer(x, 'Resolution', 1) for x in resolution)
    for key in ('minStep', 'maxStep', 'shadowStep', 'densityVoxelSize', 'colorVoxelSize',
                'shadowVoxelSize', 'kappa'):
        _positive(v[key], key)
    _number(v['shadowKappa'], 'shadowKappa', 0)
    if float(v['maxStep']) < float(v['minStep']):
        raise AuthoringError('Maximum ray step must be at least the minimum')
    prim = _existing_or_create(stage, path, True, 'RenderSettings')
    if not prim.IsA(UsdRender.Settings):
        raise AuthoringError(f'{path}: expected a USD RenderSettings prim')
    settings = UsdRender.Settings(prim)
    settings.CreateCameraRel().SetTargets([camera_path])
    settings.CreateResolutionAttr().Set(Gf.Vec2i(width, height))
    settings.CreatePixelAspectRatioAttr().Set(1.0)
    for key in ('minStep', 'maxStep', 'shadowStep', 'densityVoxelSize', 'colorVoxelSize',
                'shadowVoxelSize', 'kappa', 'shadowKappa'):
        _float(prim, key, float(v[key]))
    return prim


def author_shadow_region(stage, v):
    path = _path(v['path'], 'Shadow region path')
    lo, hi = _bounds(v)
    prim = _existing_or_create(stage, path, True, 'Xform')
    _attr(prim, 'shadowRegion', 'Bool', True)
    _float3(prim, 'shadowBoundsMin', lo, point=True)
    _float3(prim, 'shadowBoundsMax', hi, point=True)
    from .preview import author_shadow_region_preview
    try:
        author_shadow_region_preview(stage, prim, v)
    except ValueError as exc:
        raise AuthoringError(str(exc)) from exc
    return prim


def author_shadow_cache(stage, v):
    path = _path(v['region_path'], 'Shadow region path')
    prim = stage.GetPrimAtPath(path)
    if not prim or _tag(prim, 'shadowRegion') is not True:
        raise AuthoringError(f'{path}: select an existing PhysVFX shadow region')
    directory = str(v['shadow_cache_dir']).strip()
    if not directory:
        raise AuthoringError('Set a shadow cache directory')
    if prim.IsInstanceProxy():
        raise AuthoringError(f'{path}: cannot cache an instance proxy')
    _attr(prim, 'shadowCacheLoad', 'Bool', bool(v['shadow_cache_load']))
    _attr(prim, 'shadowCacheDir', 'String', directory)
    return prim


def author_point_noise(stage, v):
    _, _, UsdGeom, _, _ = _pxr()
    path = _path(v['path'], 'Point cloud prim path')
    prim = stage.GetPrimAtPath(path)
    if not prim or not prim.IsA(UsdGeom.Points):
        raise AuthoringError(f'{path}: select an existing USD Points prim')
    old_type = _tag(prim, 'field_type')
    if old_type is not None and old_type != 'point_noise':
        raise AuthoringError(f'{path}: remove incompatible upstream field tags')
    if _tag(prim, 'isf_type') is not None or _tag(prim, 'operation') is not None:
        raise AuthoringError(f'{path}: remove incompatible upstream field or operation tags')
    for name in ('radius', 'fade', 'frequency', 'octaves', 'frequency_jump'):
        _positive(v[name], name)
    _number(v['density'], 'density', 0)
    _number(v['roughness'], 'roughness', 0)
    _integer(v['noise_seed'], 'Noise seed', -2147483648)
    translation = _vec(v['noise_translation'], 3, 'Noise translation')
    _cache_name(v['cache_name'])
    if v['use_stamp_voxel_size']:
        _positive(v['stamp_voxel_size'], 'Object density voxel size')
    _attr(prim, 'field_type', 'Token', 'point_noise')
    for name in ('radius', 'fade', 'density', 'frequency', 'roughness', 'octaves', 'frequency_jump'):
        _attr(prim, 'pointNoise_' + name, 'Float', float(v[name]))
    _attr(prim, 'pointNoise_noise_seed', 'Int', v['noise_seed'])
    _float3(prim, 'pointNoise_noise_translation', translation)
    _stamp(prim, dict(v, stamp=False))
    _display_color(prim, v)
    return prim


AUTHORS = {'force': author_force, 'velocity': author_velocity, 'advection': author_advection, 'point_noise': author_point_noise, 'wisp_spline': author_wisp_spline, 'shadow_cache': author_shadow_cache, 'shadow_region': author_shadow_region, 'field': author_field, 'operation': author_operation, 'camera': author_camera,
           'light': author_light, 'settings': author_settings}


def author(stage, kind, values):
    if kind not in AUTHORS:
        raise AuthoringError(f'Unknown PhysVFX node type: {kind}')
    return AUTHORS[kind](stage, values)

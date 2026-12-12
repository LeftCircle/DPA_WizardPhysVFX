"""Translate USD stages into PhysVFX settings, cameras, lights and fields."""
import argparse
import hashlib
import json
import uuid
import math
import os
import re
import tempfile
import time
import sys
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from pxr import Gf, Usd, UsdGeom, UsdLux, UsdRender
import physics_vfx as fx


def _progress(message):
    print(f'[PhysVFX] {message}', flush=True)


@contextmanager
def _timed(label):
    _progress(f'{label}: starting')
    start = time.perf_counter()
    try:
        yield
    except Exception:
        _progress(f'{label}: failed after {time.perf_counter() - start:.2f}s')
        raise
    else:
        _progress(f'{label}: completed in {time.perf_counter() - start:.2f}s')


def _vec(value, scale=1.0):
    result = tuple(float(x) * scale for x in value)
    if not all(math.isfinite(x) for x in result):
        raise ValueError('Scene vectors must have finite components')
    return result


def _fxvec(value):
    return fx.Vector(*value)


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _length(v):
    return math.sqrt(_dot(v, v))


def _basis(matrix, path, uniform=False):
    axes = [_vec(matrix.TransformDir(Gf.Vec3d(*axis))) for axis in
            ((1, 0, 0), (0, 1, 0), (0, 0, 1))]
    lengths = [_length(axis) for axis in axes]
    if not all(math.isfinite(x) and x > 1e-10 for x in lengths):
        raise ValueError(f'{path}: singular or non-finite transform')
    if any(abs(_dot(axes[i], axes[j])) > 1e-5 * lengths[i] * lengths[j]
           for i in range(3) for j in range(i)):
        raise ValueError(f'{path}: shear is not supported')
    if uniform and max(lengths) - min(lengths) > 1e-5 * max(lengths):
        raise ValueError(f'{path}: non-uniform scale is not supported for spheres')
    return [tuple(x / length for x in axis) for axis, length in zip(axes, lengths)], lengths


def _positive(value, label, allow_zero=False):
    value = float(value)
    if not math.isfinite(value) or (value < 0 if allow_zero else value <= 0):
        raise ValueError(f"{label} must be {'non-negative' if allow_zero else 'positive'} and finite")
    return value


def _custom(prim, name, default):
    attr = prim.GetAttribute('pbvfx:' + name)
    if not attr:
        return default
    value = attr.Get()
    if value is None:
        raise ValueError(f'{prim.GetPath()}: pbvfx:{name} has no value')
    return value


def _one(items, description):
    items = list(items)
    if len(items) != 1:
        raise ValueError(f'Expected exactly one {description}, found {len(items)}')
    return items[0]


def _unit_scale(stage, volume_meters_per_unit):
    return _positive(UsdGeom.GetStageMetersPerUnit(stage), 'metersPerUnit') / _positive(
        volume_meters_per_unit, 'volume_meters_per_unit')


def _settings_prim(stage):
    return _one((p for p in stage.Traverse() if p.IsA(UsdRender.Settings)), 'RenderSettings')


@dataclass
class CameraInfo:
    native: object
    eye: tuple
    view: tuple
    up: tuple
    horizontal_fov: float
    near: float
    far: float


def get_camera_info(stage, volume_meters_per_unit=1.0):
    """Construct a camera and its clip distances from the settings' camera relationship."""
    scale = _unit_scale(stage, volume_meters_per_unit)
    settings = UsdRender.Settings(_settings_prim(stage))
    path = _one(settings.GetCameraRel().GetTargets(), 'camera relationship target')
    prim = stage.GetPrimAtPath(path)
    if not prim or not prim.IsA(UsdGeom.Camera):
        raise ValueError(f'{path}: camera relationship must target a Camera')
    camera = UsdGeom.Camera(prim)
    if str(camera.GetProjectionAttr().Get()) != 'perspective':
        raise ValueError('Only perspective cameras are supported')
    for attr in (camera.GetHorizontalApertureOffsetAttr(), camera.GetVerticalApertureOffsetAttr()):
        if abs(float(attr.Get())) > 1e-8:
            raise ValueError('Camera aperture offsets are not supported')
    focal = _positive(camera.GetFocalLengthAttr().Get(), 'focal length')
    horizontal = _positive(camera.GetHorizontalApertureAttr().Get(), 'horizontal aperture')
    vertical = _positive(camera.GetVerticalApertureAttr().Get(), 'vertical aperture')
    resolution = settings.GetResolutionAttr().Get()
    if not resolution or resolution[0] <= 0 or resolution[1] <= 0:
        raise ValueError('Render resolution must be positive')
    if not math.isclose(float(settings.GetPixelAspectRatioAttr().Get()), 1.0, rel_tol=1e-5):
        raise ValueError('Only square pixels are supported')
    aspect = int(resolution[0]) / int(resolution[1])
    if not math.isclose(horizontal / vertical, aspect, rel_tol=1e-4):
        raise ValueError('Camera aperture and image aspect ratios must match')
    fov = math.degrees(2 * math.atan(horizontal / (2 * focal)))
    matrix = UsdGeom.XformCache(Usd.TimeCode.Default()).GetLocalToWorldTransform(prim)
    basis, _ = _basis(matrix, prim.GetPath())
    eye, up = _vec(matrix.ExtractTranslation(), scale), basis[1]
    view = tuple(-x for x in basis[2])
    near, far = camera.GetClippingRangeAttr().Get()
    near = _positive(near, 'near clip', allow_zero=True) * scale
    far = _positive(far, 'far clip') * scale
    if far <= near:
        raise ValueError('Far clip must be greater than near clip')
    native = fx.Camera()
    native.set_eye_view_up(_fxvec(eye), _fxvec(view), _fxvec(up))
    native.set_fov(fov)
    native.set_aspect_ratio(aspect)
    return CameraInfo(native, eye, view, up, fov, near, far)


def get_camera(stage, volume_meters_per_unit=1.0):
    """Return a native fx.Camera from the stage."""
    return get_camera_info(stage, volume_meters_per_unit).native


def get_render_settings(stage, volume_meters_per_unit=1.0, camera_info=None):
    """Build fx.RenderSettings from a stage and its render camera."""
    scale = _unit_scale(stage, volume_meters_per_unit)
    prim = _settings_prim(stage)
    settings = UsdRender.Settings(prim)
    camera = camera_info or get_camera_info(stage, volume_meters_per_unit)
    width, height = settings.GetResolutionAttr().Get()
    rs = fx.RenderSettings()
    rs.width, rs.height = int(width), int(height)
    rs.near_dist, rs.far_dist = camera.near, camera.far
    for name, attr in (('minStep', 'min_step'), ('maxStep', 'max_step'),
                       ('shadowStep', 'shadow_step'), ('densityVoxelSize', 'density_voxel_size'),
                       ('colorVoxelSize', 'color_voxel_size'), ('shadowVoxelSize', 'shadow_voxel_size')):
        value = _custom(prim, name, None)
        if value is not None:
            setattr(rs, attr, _positive(value, 'pbvfx:' + name) * scale)
    rs.kappa = _positive(_custom(prim, 'kappa', rs.kappa), 'pbvfx:kappa')
    rs.shadow_kappa = _positive(_custom(prim, 'shadowKappa', rs.shadow_kappa), 'pbvfx:shadowKappa', allow_zero=True)
    if rs.max_step < rs.min_step:
        raise ValueError('pbvfx:maxStep must be at least pbvfx:minStep')
    return rs


def get_lights(stage, settings=None, volume_meters_per_unit=1.0):
    """Construct one fx.PointLight per USD SphereLight."""
    scale = _unit_scale(stage, volume_meters_per_unit)
    settings = settings or get_render_settings(stage, volume_meters_per_unit)
    cache = UsdGeom.XformCache(Usd.TimeCode.Default())
    lights = []
    for prim in stage.Traverse():
        if not prim.IsA(UsdLux.SphereLight):
            continue
        api = UsdLux.LightAPI(prim)
        if api.GetNormalizeAttr().Get() or api.GetEnableColorTemperatureAttr().Get():
            raise ValueError('Light normalization and color temperature are not supported')
        color = _vec(api.GetColorAttr().Get())
        if not all(c >= 0 for c in color):
            raise ValueError('Light color must be finite and non-negative')
        intensity = _positive(api.GetIntensityAttr().Get(), 'light intensity', allow_zero=True)
        exposure = float(api.GetExposureAttr().Get())
        if not math.isfinite(exposure):
            raise ValueError('Light exposure must be finite')
        try:
            rgb = tuple(c * intensity * 2.0 ** exposure for c in color)
        except OverflowError as exc:
            raise ValueError('Light exposure is too large') from exc
        if not all(math.isfinite(c) for c in rgb):
            raise ValueError('Light color and intensity are too large')
        pos = _vec(cache.GetLocalToWorldTransform(prim).ExtractTranslation(), scale)
        kappa = _positive(_custom(prim, 'shadowKappa', settings.shadow_kappa),
                          'light pbvfx:shadowKappa', allow_zero=True)
        lights.append(fx.PointLight(fx.Color(*rgb, 0), _fxvec(pos), kappa))
    return lights


@dataclass
class SceneObject:
    path: str
    kind: str
    field: object
    color: object
    rgb: tuple
    center: tuple = None
    radius: float = None
    bounds_min: tuple = None
    bounds_max: tuple = None
    stamped: bool = False
    is_density: bool = False
    cache_hit: bool = False
    color_field: object = None
    color_is_uniform: bool = True
    density_voxel_size: float = None


def _display_color(prim):
    # Constant displayColor is also readable by common USD viewers.
    attr = prim.GetAttribute('primvars:displayColor')
    values = attr.Get() if attr else None
    rgb = _vec(values[0]) if values is not None and len(values) == 1 else None
    if values is not None and len(values) != 1:
        raise ValueError(f'{prim.GetPath()}: only a single constant displayColor is supported')
    if rgb is None:
        rgb = _vec(_custom(prim, 'color', (1, 1, 1)))
    if not all(x >= 0 for x in rgb):
        raise ValueError(f'{prim.GetPath()}: color must be non-negative')
    return rgb


def _normal(prim):
    v = _vec(_custom(prim, 'normal', (0, 1, 0)))
    length = _length(v)
    if length <= 1e-10:
        raise ValueError(f'{prim.GetPath()}: normal must be nonzero')
    return _fxvec(tuple(x / length for x in v))


def _world_to_local(field, matrix, scale, path, color=False):
    determinant = float(matrix.GetDeterminant())
    if not math.isfinite(determinant) or abs(determinant) < 1e-12:
        raise ValueError(f'{path}: singular or non-finite transform')
    inverse = matrix.GetInverse()
    origin = _vec(inverse.Transform(Gf.Vec3d(0, 0, 0)))
    axes = []
    for axis in ((1, 0, 0), (0, 1, 0), (0, 0, 1)):
        p = _vec(inverse.Transform(Gf.Vec3d(*(x / scale for x in axis))))
        axes.append(tuple(p[i] - origin[i] for i in range(3)))
    if not all(math.isfinite(x) for vec in (origin, *axes) for x in vec):
        raise ValueError(f'{path}: singular or non-finite transform')
    transform = fx.affine_transform_color_field if color else fx.affine_transform_field
    return transform(field, _fxvec(origin), *(_fxvec(x) for x in axes))


ISF_TYPES = ('isf_sphere', 'isf_torus', 'isf_cone', 'isf_box', 'isf_icosahedron',
             'isf_steiner_patch', 'isf_ellipse', 'isf_cylinder')


def _transformed_voxel_size(voxel, matrix, unit_scale):
    """Smallest transformed axis spacing for a scalar, uniformly spaced grid."""
    lengths = [_length(_vec(matrix.TransformDir(Gf.Vec3d(*axis)))) for axis in
               ((1, 0, 0), (0, 1, 0), (0, 0, 1))]
    return _positive(voxel * min(lengths) * unit_scale, 'transformed density voxel size')


def _transformed_bounds(matrix, half_extent, unit_scale):
    """Conservatively transform a local box into world-space bounds."""
    corners = []
    for x in (-half_extent, half_extent):
        for y in (-half_extent, half_extent):
            for z in (-half_extent, half_extent):
                corners.append(_vec(matrix.Transform(Gf.Vec3d(x, y, z)), unit_scale))
    return (tuple(min(p[i] for p in corners) for i in range(3)),
            tuple(max(p[i] for p in corners) for i in range(3)))


def get_isf_object(prim, cache, unit_scale):
    """Convert a prim tagged with pbvfx:isf_type to an analytic field."""
    kind = _custom(prim, 'isf_type', None)
    if kind is None:
        return None
    kind = str(kind)
    if kind not in ISF_TYPES:
        raise ValueError(f'{prim.GetPath()}: unknown pbvfx:isf_type {kind!r}')
    origin, normal = fx.Vector(0, 0, 0), _normal(prim)
    radius = _positive(_custom(prim, 'radius', 1.0), 'pbvfx:radius')
    major = _positive(_custom(prim, 'majorRadius', 1.0), 'pbvfx:majorRadius')
    minor = _positive(_custom(prim, 'minorRadius', 0.4), 'pbvfx:minorRadius')
    height = _positive(_custom(prim, 'height', 2.0), 'pbvfx:height')
    matrix = cache.GetLocalToWorldTransform(prim)
    center = radius_world = None
    if kind == 'isf_sphere':
        if prim.IsA(UsdGeom.Sphere) and not prim.GetAttribute('pbvfx:radius'):
            radius = _positive(UsdGeom.Sphere(prim).GetRadiusAttr().Get(), 'sphere radius')
        try:
            _, lengths = _basis(matrix, prim.GetPath(), uniform=True)
        except ValueError:
            # Arbitrary invertible affine transforms have the same semantics as
            # the other implicit fields: evaluate the local sphere at M^-1 P.
            # Such a field is not an exact world-space signed distance field.
            field = _world_to_local(fx.isf_sphere(origin, radius), matrix, unit_scale, prim.GetPath())
            bounds_min, bounds_max = _transformed_bounds(matrix, radius, unit_scale)
        else:
            center = _vec(matrix.ExtractTranslation(), unit_scale)
            radius_world = radius * lengths[0] * unit_scale
            field = fx.isf_sphere(_fxvec(center), radius_world)
            bounds_min = tuple(v - radius_world for v in center)
            bounds_max = tuple(v + radius_world for v in center)
    else:
        if kind == 'isf_torus':
            field = fx.isf_torus(origin, major, minor, normal)
            extent = major + minor
        elif kind == 'isf_cone':
            theta = _positive(_custom(prim, 'theta', 0.5), 'pbvfx:theta')
            if theta >= math.pi / 2:
                raise ValueError('pbvfx:theta must be less than pi/2 radians')
            field = fx.isf_cone(origin, normal, height, theta)
            extent = height * (1.0 + math.tan(theta))
        elif kind == 'isf_box':
            exponent = int(_custom(prim, 'roundingExponent', 3))
            if exponent <= 0:
                raise ValueError('pbvfx:roundingExponent must be positive')
            field = fx.isf_box(origin, radius, exponent)
            extent = radius
        elif kind == 'isf_icosahedron':
            field = fx.isf_icosahedron(origin)
            extent = math.pi * 1.8
        elif kind == 'isf_steiner_patch':
            field = fx.isf_steiner_patch(origin)
            extent = 1.0
        elif kind == 'isf_ellipse':
            field = fx.isf_ellipse(origin, normal, major, minor)
            extent = max(major, minor)
        else:
            field = fx.isf_cylinder(origin, normal, radius, height)
            extent = radius + height / 2.0
        field = _world_to_local(field, matrix, unit_scale, prim.GetPath())
        bounds_min, bounds_max = _transformed_bounds(matrix, extent, unit_scale)
    rgb = _display_color(prim)
    return SceneObject(str(prim.GetPath()), kind, field, fx.Color(*rgb, 0), rgb,
                       center, radius_world, bounds_min, bounds_max)


class StampCache:
    """Named VDB caches; names are explicit keys and are not auto-invalidated."""
    def __init__(self, directory, static_directory=None):
        self.directory = Path(directory) if directory is not None else None
        self.static_directory = Path(static_directory) if static_directory is not None else None
        self.owners = {}

    def path_for(self, prim):
        name = _custom(prim, 'cacheName', None)
        if name is None or name == '':
            return None
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', name):
            raise ValueError(f'{prim.GetPath()}: invalid pbvfx:cacheName')
        path = str(prim.GetPath())
        if name in self.owners and self.owners[name] != path:
            raise ValueError(f'{path}: duplicate pbvfx:cacheName {name!r}')
        self.owners[name] = path
        static = _custom(prim, 'staticStampCache', False)
        if not isinstance(static, bool):
            raise ValueError(f'{path}: pbvfx:staticStampCache must be a bool')
        directory = self.static_directory if static and self.static_directory is not None else self.directory
        if directory is None:
            return None
        return directory / (name + '.vdb')

    def load(self, prim):
        path = self.path_for(prim)
        if path is None or not path.exists():
            return None
        with _timed(f'Load stamp cache {prim.GetPath()} ({path})'):
            grid = fx.load_float_grid(str(path))
        _progress(f'Stamp cache hit for {prim.GetPath()}; skipping cached work')
        return grid

    def save(self, prim, grid):
        path = self.path_for(prim)
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(prefix='.stamp-', suffix='.vdb', dir=path.parent)
        os.close(fd)
        try:
            with _timed(f'Save stamp cache {prim.GetPath()} ({path})'):
                fx.save_to_disk(grid, temp)
                os.replace(temp, path)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)

    def load_wisp(self, prim):
        path = self.path_for(prim)
        if path is None or not path.exists(): return None
        try:
            return fx.load_wisp_grids(str(path))
        except RuntimeError as exc:
            if 'Wisp cache does not contain density and color grids' not in str(exc): raise
            _progress(f'Legacy density-only cache {path}; rebuilding with color')
            return None

    def save_wisp(self, prim, density, color):
        path = self.path_for(prim)
        if path is None: return
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(prefix='.stamp-', suffix='.vdb', dir=str(path.parent))
        os.close(fd)
        try:
            fx.save_wisp_grids(density, color, temp)
            os.replace(temp, path)
        finally:
            if os.path.exists(temp): os.unlink(temp)


def _include_grid_bounds(item, grid):
    bounds = grid.active_world_bounds()
    if bounds is not None:
        pad = grid.voxel_size
        item.bounds_min = tuple(min(item.bounds_min[i], bounds[0][i] - pad) for i in range(3))
        item.bounds_max = tuple(max(item.bounds_max[i], bounds[1][i] + pad) for i in range(3))


def _object_voxel_size(prim, settings, scale, override_multiplier=1.0):
    value = _positive(_custom(prim, 'stampVoxelSize', 0.0), 'pbvfx:stampVoxelSize', allow_zero=True)
    return value * scale * override_multiplier if value else _positive(settings.density_voxel_size, 'density voxel size')


def _stamp_world_bounds(prim, matrix, scale):
    lo = _vec(_custom(prim, 'stampBoundsMin', None))
    hi = _vec(_custom(prim, 'stampBoundsMax', None))
    if any(a >= b for a, b in zip(lo, hi)):
        raise ValueError(f'{prim.GetPath()}: invalid local stamp bounds')
    corners = [_vec(matrix.Transform(Gf.Vec3d(x, y, z)), scale)
               for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]
    return (tuple(min(p[i] for p in corners) for i in range(3)),
            tuple(max(p[i] for p in corners) for i in range(3)))


def get_mesh_object(prim, settings, volume_meters_per_unit=1.0, stamp_cache=None, unit_scale=1.0, preview=None):
    """Convert a USD Mesh to a grid-backed field, optionally reusing a cache."""
    from usd_mesh import mesh_prim_to_field, mesh_world_bounds
    half_width = _positive(_custom(prim, 'meshHalfWidth', 3.0), 'pbvfx:meshHalfWidth')
    voxel_size = _object_voxel_size(prim, settings, unit_scale, preview.voxel_multiplier if preview else 1.0)
    name = _custom(prim, 'cacheName', None)
    grid = stamp_cache.load(prim) if stamp_cache and name else None
    hit = grid is not None
    if hit:
        field = fx.make_grid_field(grid)
    elif stamp_cache and name:
        from usd_mesh import mesh_prim_to_grid
        with _timed(f'Voxelize mesh {prim.GetPath()}'):
            grid = mesh_prim_to_grid(prim, voxel_size, half_width, volume_meters_per_unit)
        field = fx.make_grid_field(grid)
        if not _custom(prim, 'stamp', False):
            stamp_cache.save(prim, grid)
    else:
        with _timed(f'Voxelize mesh {prim.GetPath()}'):
            field = mesh_prim_to_field(prim, voxel_size, half_width, volume_meters_per_unit)
    rgb = _display_color(prim)
    bounds_min, bounds_max = mesh_world_bounds(prim, volume_meters_per_unit)
    item = SceneObject(str(prim.GetPath()), 'mesh', field, fx.Color(*rgb, 0), rgb,
                       bounds_min=bounds_min, bounds_max=bounds_max, cache_hit=hit,
                       density_voxel_size=(grid.voxel_size if hit else voxel_size))
    if hit:
        _include_grid_bounds(item, grid)
    return item


def _bounds(prim, scale):
    lo, hi = _custom(prim, 'boundsMin', None), _custom(prim, 'boundsMax', None)
    if lo is None or hi is None:
        raise ValueError(f'{prim.GetPath()}: explicit pbvfx:boundsMin and pbvfx:boundsMax are required')
    lo, hi = _vec(lo, scale), _vec(hi, scale)
    if any(a >= b for a, b in zip(lo, hi)):
        raise ValueError(f'{prim.GetPath()}: invalid operation bounds')
    return lo, hi


def _clip_field(field, lo, hi):
    for axis in range(3):
        for value, sign in ((lo[axis], -1), (hi[axis], 1)):
            point = [0.0, 0.0, 0.0]
            normal = [0.0, 0.0, 0.0]
            point[axis], normal[axis] = value, sign
            field = fx.intersection(field, fx.make_plane(_fxvec(point), _fxvec(normal)))
    return field


def get_plane_object(prim, cache, scale):
    """Create a transformed plane clipped to authored world-space bounds."""
    lo, hi = _bounds(prim, scale)
    matrix = cache.GetLocalToWorldTransform(prim)
    plane = fx.make_plane(fx.Vector(0, 0, 0), _normal(prim))
    field = _clip_field(_world_to_local(plane, matrix, scale, prim.GetPath()), lo, hi)
    rgb = _display_color(prim)
    return SceneObject(str(prim.GetPath()), 'plane', field, fx.Color(*rgb, 0), rgb,
                       bounds_min=lo, bounds_max=hi)


def get_infinite_plane_object(prim, cache, scale):
    matrix = cache.GetLocalToWorldTransform(prim)
    field = _world_to_local(fx.make_plane(fx.Vector(0, 0, 0), _normal(prim)), matrix, scale, prim.GetPath())
    rgb = _display_color(prim)
    return SceneObject(str(prim.GetPath()), 'infinite_plane', field, fx.Color(*rgb, 0), rgb,
                       bounds_min=None, bounds_max=None)


def get_wisp_object(prim, cache, settings, unit_scale, stamp_cache=None, preview=None):
    """Create a seeded wisp density grid in local coordinates."""
    if _custom(prim, 'field_type', None) != 'wisp':
        return None
    dots = int(_custom(prim, 'wispDots', 100000))
    if dots <= 0 or dots > 2147483647:
        raise ValueError(f'{prim.GetPath()}: pbvfx:wispDots must be between 1 and 2147483647')
    density = _positive(_custom(prim, 'wispDensity', 1.0), 'pbvfx:wispDensity')
    if preview:
        original_dots = dots
        dots = max(1, round(dots * preview.dot_fraction))
        # Dots are deposited into voxels as density samples. Preserve the
        # approximate integrated density when reducing dots or enlarging voxels.
        density *= (original_dots / dots / preview.voxel_multiplier /
                    preview.voxel_multiplier / preview.voxel_multiplier)
    clump = _positive(_custom(prim, 'wispClump', 1.0), 'pbvfx:wispClump')
    pscale = _positive(_custom(prim, 'wispPscale', 1.0), 'pbvfx:wispPscale')
    minimum = float(_custom(prim, 'wispMin', -1.0))
    maximum = float(_custom(prim, 'wispMax', 1.0))
    if not math.isfinite(minimum) or not math.isfinite(maximum) or minimum >= maximum:
        raise ValueError(f'{prim.GetPath()}: invalid wisp sampling range')
    def noise(prefix):
        return fx.FSVals(_positive(_custom(prim, prefix + 'Roughness', 0.5), prefix + 'Roughness', allow_zero=True),
                         _positive(_custom(prim, prefix + 'Octaves', 2.0), prefix + 'Octaves'),
                         _fxvec(_vec(_custom(prim, prefix + 'Translation', (0, 0, 0)))),
                         _positive(_custom(prim, prefix + 'Frequency', 1.0), prefix + 'Frequency'),
                         _positive(_custom(prim, prefix + 'FrequencyJump', 1.0), prefix + 'FrequencyJump'))
    seed = int(_custom(prim, 'wispSeed', 1))
    displacement = _fxvec(_vec(_custom(prim, 'wispDisplacement', (1, 1, 1))))
    voxel = _object_voxel_size(prim, settings, unit_scale, preview.voxel_multiplier if preview else 1.0) / unit_scale
    rgb = _display_color(prim)
    grids = stamp_cache.load_wisp(prim) if stamp_cache else None
    hit = grids is not None
    if not hit:
        grid = fx.FloatGrid(voxel, 0.0)
        color_grid = fx.ColorGrid(voxel)
        wisp = fx.wisp_uniform(dots, -density, clump, pscale, noise('wispNoise1'),
                               noise('wispNoise2'), displacement, fx.Vector(0, 0, 0),
                               fx.CoordinateSys(), seed, fx.Color(*rgb, 1), minimum, maximum)
        with _timed(f'Stamp wisp {prim.GetPath()} ({dots} dots)'):
            wisp.stamp_colored(grid, color_grid)
            fx.normalize_wisp_colors(grid, color_grid)
        if stamp_cache:
            stamp_cache.save_wisp(prim, grid, color_grid)
    else:
        grid, color_grid = grids
        voxel = grid.voxel_size
    bounds = grid.active_world_bounds()
    if bounds is None:
        raise ValueError(f'{prim.GetPath()}: wisp generated an empty grid')
    lo, hi = bounds
    matrix = cache.GetLocalToWorldTransform(prim)
    corners = [_vec(matrix.Transform(Gf.Vec3d(x, y, z)), unit_scale)
               for x in (lo[0] - voxel, hi[0] + voxel)
               for y in (lo[1] - voxel, hi[1] + voxel)
               for z in (lo[2] - voxel, hi[2] + voxel)]
    bounds_min = tuple(min(p[i] for p in corners) for i in range(3))
    bounds_max = tuple(max(p[i] for p in corners) for i in range(3))
    field = _world_to_local(fx.make_grid_field(grid), matrix, unit_scale, prim.GetPath())
    color_field = _world_to_local(fx.make_grid_field(color_grid), matrix, unit_scale, prim.GetPath(), color=True)
    return SceneObject(str(prim.GetPath()), 'wisp', field, fx.Color(*rgb, 0), rgb,
                       bounds_min=bounds_min, bounds_max=bounds_max, stamped=True, is_density=True, cache_hit=hit,
                       color_field=color_field, color_is_uniform=False,
                       density_voxel_size=_transformed_voxel_size(voxel, matrix, unit_scale))


def get_wisp_spline_object(prim, cache, settings, unit_scale, stamp_cache=None, preview=None):
    """Stamp resolved local-space guide data to a density grid, or load its cache."""
    path = str(prim.GetPath())
    dots = int(_custom(prim, 'splineDots', 0))
    seed = int(_custom(prim, 'splineSeed', 1))
    flow_offset = float(_custom(prim, 'splineFlowOffset', 0.0))
    if not math.isfinite(flow_offset):
        raise ValueError(f'{path}: pbvfx:splineFlowOffset must be finite')
    if not 1 <= dots <= 2147483647 or not -2147483648 <= seed <= 2147483647:
        raise ValueError(f'{path}: invalid spline dot count or seed')
    positions = _custom(prim, 'splinePositions', None)
    if positions is None or len(positions) < 2:
        raise ValueError(f'{path}: wisp spline needs at least two positions')
    positions = [_vec(p) for p in positions]
    for a, b in zip(positions, positions[1:]):
        if _length(tuple(x-y for x, y in zip(a, b))) <= 1e-10:
            raise ValueError(f'{path}: neighboring spline positions must be distinct')
    scalar_names = ('density', 'clump', 'pscale', 'noise1Roughness', 'noise1Octaves',
                    'noise1Frequency', 'noise1FrequencyJump', 'noise2Roughness',
                    'noise2Octaves', 'noise2Frequency', 'noise2FrequencyJump')
    vector_names = ('displacement', 'axisT', 'axisN', 'axisB', 'noise1Translation', 'noise2Translation', 'color')
    channels = {}
    for name in scalar_names + vector_names:
        arr = _custom(prim, 'spline_' + name, None)
        if name == 'color' and arr is None:
            arr = [(1, 1, 1)] * len(positions)
        if arr is None or len(arr) != len(positions):
            raise ValueError(f'{path}: spline_{name} must have one value per position')
        if name in vector_names:
            channels[name] = [_vec(v) for v in arr]
            if name == 'color' and any(min(v) < 0 for v in channels[name]):
                raise ValueError(f'{path}: spline_color must be non-negative')
            if name.startswith('axis') and any(_length(v) <= 1e-10 for v in channels[name]):
                raise ValueError(f'{path}: spline_{name} must be nonzero')
        else:
            channels[name] = [_positive(v, 'pbvfx:spline_' + name,
                                        allow_zero=(name == 'density' or name.endswith('Roughness'))) for v in arr]
    if preview:
        original_dots = dots
        dots = max(1, round(dots * preview.dot_fraction))
        compensation = (original_dots / dots / preview.voxel_multiplier /
                        preview.voxel_multiplier / preview.voxel_multiplier)
        channels['density'] = [x * compensation for x in channels['density']]
    voxel = _object_voxel_size(prim, settings, unit_scale, preview.voxel_multiplier if preview else 1.0) / unit_scale
    rgb = _display_color(prim)
    grids = stamp_cache.load_wisp(prim) if stamp_cache else None
    hit = grids is not None
    if not hit:
        guides = []
        for i, pos in enumerate(positions):
            def noise(prefix):
                return fx.FSVals(channels[prefix+'Roughness'][i], channels[prefix+'Octaves'][i],
                                 _fxvec(channels[prefix+'Translation'][i]), channels[prefix+'Frequency'][i],
                                 channels[prefix+'FrequencyJump'][i])
            axis = fx.CoordinateSys()
            axis.t, axis.n, axis.b = (_fxvec(channels[key][i]) for key in ('axisT', 'axisN', 'axisB'))
            guides.append(fx.WispGuideParticle(1, -channels['density'][i], channels['clump'][i],
                          channels['pscale'][i], noise('noise1'), noise('noise2'),
                          _fxvec(channels['displacement'][i]), _fxvec(pos), axis, i,
                          fx.Color(*(rgb[j] * channels['color'][i][j] for j in range(3)), 1)))
        with _timed(f'Stamp wisp spline {path} ({dots} dots)'):
            grid, color_grid = fx.WispSpline(guides, dots, voxel, seed, flow_offset).stamp_colored()
        if stamp_cache:
            stamp_cache.save_wisp(prim, grid, color_grid)
    else:
        grid, color_grid = grids
        voxel = grid.voxel_size
    bounds = grid.active_world_bounds()
    if bounds is None:
        raise ValueError(f'{path}: wisp spline generated an empty grid')
    lo, hi = bounds
    matrix = cache.GetLocalToWorldTransform(prim)
    corners = [_vec(matrix.Transform(Gf.Vec3d(x, y, z)), unit_scale)
               for x in (lo[0]-voxel, hi[0]+voxel) for y in (lo[1]-voxel, hi[1]+voxel)
               for z in (lo[2]-voxel, hi[2]+voxel)]
    bounds_min = tuple(min(p[i] for p in corners) for i in range(3))
    bounds_max = tuple(max(p[i] for p in corners) for i in range(3))
    field = _world_to_local(fx.make_grid_field(grid), matrix, unit_scale, prim.GetPath())
    color_field = _world_to_local(fx.make_grid_field(color_grid), matrix, unit_scale, prim.GetPath(), color=True)
    return SceneObject(path, 'wisp_spline', field, fx.Color(*rgb, 0), rgb,
                       bounds_min=bounds_min, bounds_max=bounds_max, stamped=True, is_density=True, cache_hit=hit,
                       color_field=color_field, color_is_uniform=False,
                       density_voxel_size=_transformed_voxel_size(voxel, matrix, unit_scale))


def _prepare_object(prim, item, settings, stamp_cache=None, matrix=None, unit_scale=1.0, preview=None):
    """Optionally sample an object field into its own world-space grid."""
    stamp = _custom(prim, 'stamp', False)
    if not isinstance(stamp, bool):
        raise ValueError(f'{prim.GetPath()}: pbvfx:stamp must be a bool')
    if _custom(prim, 'useStampBounds', False) and (item.is_density or not stamp):
        raise ValueError(f'{prim.GetPath()}: specified stamp bounds require Stamp Field on a non-wisp field')
    if stamp and not item.is_density:
        if item.bounds_min is None and not _custom(prim, 'useStampBounds', False):
            raise ValueError(f'{prim.GetPath()}: unbounded fields require specified stamp bounds')
        if _custom(prim, 'useStampBounds', False):
            if matrix is None:
                raise ValueError(f'{prim.GetPath()}: missing transform for stamp bounds')
            item.bounds_min, item.bounds_max = _stamp_world_bounds(prim, matrix, unit_scale)
            item.field = _clip_field(item.field, item.bounds_min, item.bounds_max)
        if item.cache_hit:
            item.stamped = True
            return item
        grid = stamp_cache.load(prim) if stamp_cache else None
        if grid is not None:
            item.field = fx.make_grid_field(grid)
            item.stamped = True
            item.cache_hit = True
            item.density_voxel_size = grid.voxel_size
            _include_grid_bounds(item, grid)
            return item
        voxel_size = _object_voxel_size(prim, settings, unit_scale, preview.voxel_multiplier if preview else 1.0)
        padding = 2.0 * voxel_size
        lo = tuple(x - padding for x in item.bounds_min)
        hi = tuple(x + padding for x in item.bounds_max)
        bounds = fx.world_space_to_bounds(_fxvec(lo), _fxvec(hi), voxel_size)
        with _timed(f'Stamp field {prim.GetPath()}'):
            grid = fx.stamp_grid_parallel(voxel_size, 3.0 * voxel_size, item.field, bounds)
        item.field = fx.make_grid_field(grid)
        item.stamped = True
        item.density_voxel_size = voxel_size
        if stamp_cache:
            stamp_cache.save(prim, grid)
    return item


def _ensure_color_grid(item, settings):
    """Represent a constant color as a compact OpenVDB background grid.

    Density gates color at render time, so a uniform background is exact and
    avoids filling a potentially enormous terrain bounding box with voxels.
    Existing spatial color grids/fields remain intact.
    """
    if item.color_field is None:
        voxel = _positive(settings.color_voxel_size, 'color voxel size')
        item.color_field = fx.make_grid_field(fx.create_grid(voxel, item.color))
    return item


# Operation callbacks take (prim, input SceneObjects, stage-to-renderer unit scale).
# Applications may register additional scalar-field operations here. Custom
# operations must author explicit bounds with pbvfx:boundsMin/Max.
FIELD_OPERATIONS = {}


def _binary_operation(name):
    return lambda prim, inputs, scale: getattr(fx, name)(inputs[0].field, inputs[1].field)


def _noise_warp_operation(prim, inputs, scale):
    roughness = _positive(_custom(prim, 'roughness', 0.5), 'pbvfx:roughness', allow_zero=True)
    octaves = _positive(_custom(prim, 'octaves', 3.0), 'pbvfx:octaves')
    frequency = _positive(_custom(prim, 'frequency', 1.0), 'pbvfx:frequency') / scale
    jump = _positive(_custom(prim, 'frequencyJump', 2.0), 'pbvfx:frequencyJump')
    translation = _fxvec(_vec(_custom(prim, 'noiseTranslation', (0, 0, 0)), scale))
    amplitude = _positive(_custom(prim, 'amplitude', 0.5), 'pbvfx:amplitude', allow_zero=True) * scale
    direction = _normal(prim)
    noise_type = str(_custom(prim, 'noiseType', 'fspn'))
    if noise_type == 'fspn':
        noise = fx.make_fspn(roughness, octaves, translation, frequency, jump)
    elif noise_type == 'fstn':
        vals = fx.FSVals(roughness, octaves, translation, frequency, jump)
        amp_pos = _positive(_custom(prim, 'terrainAmpPos', 1.0), 'pbvfx:terrainAmpPos', allow_zero=True)
        amp_neg = _positive(_custom(prim, 'terrainAmpNeg', 1.0), 'pbvfx:terrainAmpNeg', allow_zero=True)
        gamma_pos = _positive(_custom(prim, 'terrainGammaPos', 1.0), 'pbvfx:terrainGammaPos')
        gamma_neg = _positive(_custom(prim, 'terrainGammaNeg', 1.0), 'pbvfx:terrainGammaNeg')
        transition = _positive(_custom(prim, 'terrainTransition', 0.3), 'pbvfx:terrainTransition')
        noise = fx.make_fstn(vals, amp_pos, amp_neg, gamma_pos, gamma_neg, transition)
    else:
        raise ValueError(f'{prim.GetPath()}: unsupported pbvfx:noiseType {noise_type!r}')
    return fx.noise_warp_field(inputs[0].field, noise, direction, amplitude)


def _terrain_displace_operation(prim, inputs, scale):
    roughness = _positive(_custom(prim, 'roughness', 0.5), 'pbvfx:roughness', allow_zero=True)
    octaves = _positive(_custom(prim, 'octaves', 3.0), 'pbvfx:octaves')
    frequency = _positive(_custom(prim, 'frequency', 1.0), 'pbvfx:frequency') / scale
    jump = _positive(_custom(prim, 'frequencyJump', 2.0), 'pbvfx:frequencyJump')
    translation = _fxvec(_vec(_custom(prim, 'noiseTranslation', (0, 0, 0)), scale))
    amplitude = _positive(_custom(prim, 'amplitude', 0.25), 'pbvfx:amplitude', allow_zero=True) * scale
    amp_pos = _positive(_custom(prim, 'terrainAmpPos', 1.0), 'pbvfx:terrainAmpPos', allow_zero=True)
    amp_neg = _positive(_custom(prim, 'terrainAmpNeg', 1.0), 'pbvfx:terrainAmpNeg', allow_zero=True)
    gamma_pos = _positive(_custom(prim, 'terrainGammaPos', 1.0), 'pbvfx:terrainGammaPos')
    gamma_neg = _positive(_custom(prim, 'terrainGammaNeg', 1.0), 'pbvfx:terrainGammaNeg')
    transition = _positive(_custom(prim, 'terrainTransition', 0.3), 'pbvfx:terrainTransition')
    iters = int(_custom(prim, 'terrainIterations', 1))
    if iters < 1:
        raise ValueError(f'{prim.GetPath()}: terrain iterations must be positive')
    vals = fx.FSVals(roughness, octaves, translation, frequency, jump)
    return fx.terrain_displace(inputs[0].field, vals, amplitude * amp_pos, amplitude * amp_neg,
                               gamma_pos, gamma_neg, transition, iters)


def _pyro_operation(prim, inputs, scale):
    roughness = _positive(_custom(prim, 'roughness', 0.5), 'pbvfx:roughness', allow_zero=True)
    octaves = _positive(_custom(prim, 'octaves', 3.0), 'pbvfx:octaves')
    frequency = _positive(_custom(prim, 'frequency', 1.0), 'pbvfx:frequency')
    jump = _positive(_custom(prim, 'frequencyJump', 2.0), 'pbvfx:frequencyJump')
    amplitude = float(_custom(prim, 'amplitude', 0.25))
    if not math.isfinite(amplitude):
        raise ValueError('pbvfx:amplitude must be finite')
    amplitude *= scale
    gamma = _positive(_custom(prim, 'gamma', 1.0), 'pbvfx:gamma')
    iters = int(_custom(prim, 'iterations', 1))
    if iters < 1:
        raise ValueError(f'{prim.GetPath()}: pbvfx:iterations must be positive')
    translation = _fxvec(_vec(_custom(prim, 'noiseTranslation', (0, 0, 0)), scale))
    return fx.make_pyro(inputs[0].field, roughness, octaves, translation,
                        frequency, jump, amplitude, gamma, iters)


# Entries are (input count, callable, bounds policy).
# 'inputs' is safe for CSG operations; pyro uses separate bounds handling;
# 'explicit' requires bounds supplied by the USD author.
FIELD_OPERATIONS.update({
    'union': (2, _binary_operation('union_fields'), 'inputs'),
    'intersection': (2, _binary_operation('intersection'), 'inputs'),
    'cutout': (2, _binary_operation('cutout'), 'inputs'),
    'pyro': (1, _pyro_operation, 'displacement'),
    'noise_warp': (1, _noise_warp_operation, 'displacement'),
    'terrain_displace': (1, _terrain_displace_operation, 'displacement'),
    'add': (2, _binary_operation('add'), 'inputs'),
    'subtract': (2, _binary_operation('subtract'), 'inputs'),
})


def get_point_noise_object(prim, cache, settings, unit_scale, stamp_cache=None, preview=None):
    """Stamp an imported USD point cloud into one additive smoke grid."""
    path = str(prim.GetPath())
    attr = prim.GetAttribute('points')
    points = attr.Get() if attr else None
    if points is None or len(points) == 0:
        raise ValueError(f'{path}: point noise requires nonempty USD Points')
    matrix = cache.GetLocalToWorldTransform(prim)
    _, axes = _basis(matrix, path, uniform=True)
    scale = axes[0] * unit_scale
    centers = [_vec(matrix.Transform(Gf.Vec3d(*p)), unit_scale) for p in points]
    names = ('radius', 'fade', 'density', 'frequency', 'roughness', 'octaves', 'frequency_jump')
    defaults = (1.0, .5, 1.0, 1.0, .5, 3.0, 2.0)
    values = {}
    for name, default in zip(names, defaults):
        default = _custom(prim, 'pointNoise_' + name, default)
        pv = UsdGeom.PrimvarsAPI(prim).GetPrimvar(name)
        data = pv.ComputeFlattened() if pv and pv.HasAuthoredValue() else None
        if data is None:
            data = [default] * len(centers)
        elif isinstance(data, (float, int)):
            data = [data] * len(centers)
        else:
            data = list(data)
            if len(data) == 1:
                data *= len(centers)
            if len(data) != len(centers):
                raise ValueError(f'{path}: primvars:{name} must have one value per point')
        values[name] = [_positive(x, f'{path}: {name}', allow_zero=name in ('density', 'roughness')) for x in data]
    def primvar_values(name, default, vector=False):
        pv = UsdGeom.PrimvarsAPI(prim).GetPrimvar(name)
        data = pv.ComputeFlattened() if pv and pv.HasAuthoredValue() else None
        if data is None:
            return [default] * len(centers)
        if not vector and isinstance(data, (float, int)):
            return [data] * len(centers)
        data = list(data)
        if vector and len(data) == 3 and all(isinstance(x, (float, int)) for x in data):
            return [data] * len(centers)
        if len(data) == 1:
            data *= len(centers)
        if len(data) != len(centers):
            raise ValueError(f'{path}: primvars:{name} must have one value per point')
        return data
    seeds = primvar_values('noise_seed', _custom(prim, 'pointNoise_noise_seed', 0))
    for seed in seeds:
        if isinstance(seed, bool) or not isinstance(seed, (float, int)) or not math.isfinite(seed) or int(seed) != seed or not -2147483648 <= seed <= 2147483647:
            raise ValueError(f'{path}: noise_seed must be a 32-bit integer')
    translation_default = _custom(prim, 'pointNoise_noise_translation', (0, 0, 0))
    translations = [_vec(v) for v in primvar_values('noise_translation', translation_default, vector=True)]
    if any(len(v) != 3 for v in translations):
        raise ValueError(f'{path}: noise_translation must have three components per point')
    # Primvar translations are local vectors; carry rotation and scale into
    # the world-space grid, just as for centers and frequencies.
    translations = [_vec(matrix.TransformDir(Gf.Vec3d(*v)), unit_scale) for v in translations]
    color_default = _vec(_custom(prim, 'color', (1, 1, 1)))
    color_name = None
    for candidate in ('color', 'displayColor', 'Cd'):
        pv = UsdGeom.PrimvarsAPI(prim).GetPrimvar(candidate)
        if pv and pv.HasAuthoredValue():
            color_name = candidate
            break
    colors = [_vec(v) for v in (primvar_values(color_name, color_default, vector=True)
                                if color_name else [color_default] * len(centers))]
    if any(len(v) != 3 or min(v) < 0 for v in colors):
        raise ValueError(f'{path}: point colors must have three non-negative finite components')
    radii = [r * scale for r in values['radius']]
    lo = tuple(min(p[i] - r for p, r in zip(centers, radii)) for i in range(3))
    hi = tuple(max(p[i] + r for p, r in zip(centers, radii)) for i in range(3))
    voxel = _object_voxel_size(prim, settings, unit_scale, preview.voxel_multiplier if preview else 1.0)
    grids = stamp_cache.load_wisp(prim) if stamp_cache else None
    hit = grids is not None
    if not hit:
        grid = fx.FloatGrid(voxel, 0.0)
        color_grid = fx.ColorGrid(voxel)
        with _timed(f'Stamp point noise {path} ({len(centers)} points)'):
            for i, center in enumerate(centers):
                fx.stamp_point_noise(grid, _fxvec(center), radii[i], values['fade'][i],
                                     values['density'][i], values['roughness'][i], values['octaves'][i],
                                     values['frequency'][i] / scale, values['frequency_jump'][i],
                                     _fxvec(translations[i]), int(seeds[i]), color_grid, fx.Color(*colors[i], 1))
            fx.normalize_wisp_colors(grid, color_grid)
        if stamp_cache:
            stamp_cache.save_wisp(prim, grid, color_grid)
    else:
        grid, color_grid = grids
    rgb = tuple(colors[0])
    return SceneObject(path, 'point_noise', fx.make_grid_field(grid), fx.Color(*rgb, 0), rgb,
                       bounds_min=lo, bounds_max=hi, stamped=True, is_density=True, cache_hit=hit,
                       color_field=fx.make_grid_field(color_grid), color_is_uniform=False,
                       density_voxel_size=grid.voxel_size)


def _build_wisp_objects(prims, settings, scale, cache_dir, preview, static_cache_dir=None):
    """Stamp independent wisps concurrently, keeping a grid pair per prim.

    Each worker has its own USD transform cache and stamp-cache bookkeeping.
    The stage is read-only and cache-name collisions are validated beforehand.
    Limit concurrency to bound the memory used by simultaneous VDB grids.
    """
    wisps = [p for p in prims if _custom(p, 'operation', None) is None and
             _custom(p, 'field_type', None) in ('wisp', 'wisp_spline')]
    if not wisps:
        return {}

    def build(prim):
        if _custom(prim, 'isf_type', None) is not None:
            raise ValueError(f'{prim.GetPath()}: choose either pbvfx:field_type or pbvfx:isf_type')
        transforms = UsdGeom.XformCache(Usd.TimeCode.Default())
        cache = StampCache(cache_dir, static_cache_dir)
        create = (get_wisp_object if _custom(prim, 'field_type', None) == 'wisp'
                  else get_wisp_spline_object)
        return str(prim.GetPath()), create(prim, transforms, settings, scale, cache, preview)

    if len(wisps) == 1:
        return dict([build(wisps[0])])
    workers = min(len(wisps), os.cpu_count() or 1, 4)
    _progress(f'Stamping {len(wisps)} independent wisps with up to {workers} workers')
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix='physvfx-wisp') as executor:
        return dict(executor.map(build, wisps))


def _is_usd_volume(prim):
    return getattr(prim, 'GetTypeName', lambda: '')() == 'Volume'


def _usd_volume_asset(stage, prim, field_name):
    path = str(prim.GetPath())
    rel = prim.GetRelationship('field:' + field_name)
    targets = [str(p) for p in rel.GetTargets()] if rel else []
    if len(targets) != 1:
        raise ValueError(f'{path}: USD Volume requires one field:{field_name} target')
    asset_prim = stage.GetPrimAtPath(targets[0])
    if not asset_prim or getattr(asset_prim, 'GetTypeName', lambda: '')() != 'OpenVDBAsset':
        raise ValueError(f'{path}: field:{field_name} must target an OpenVDBAsset')
    file_attr = asset_prim.GetAttribute('filePath')
    asset = file_attr.Get() if file_attr else None
    if not asset:
        raise ValueError(f'{targets[0]}: OpenVDB filePath is required')
    resolved = getattr(asset, 'resolvedPath', '') or ''
    raw = getattr(asset, 'path', str(asset))
    filename = resolved or (raw if os.path.isabs(raw) else '')
    if not filename:
        raise ValueError(f'{targets[0]}: OpenVDB asset path {raw!r} could not be resolved')
    name_attr = asset_prim.GetAttribute('fieldName')
    name = str(name_attr.Get() or field_name) if name_attr else field_name
    return asset_prim, filename, name


def _usd_volume_object(stage, prim, cache, scale):
    """Load a USD Volume's named OpenVDB density as a negative density field."""
    path = str(prim.GetPath())
    asset_prim, filename, name = _usd_volume_asset(stage, prim, 'density')
    with _timed(f'Load USD volume {path} ({name})'):
        grid = fx.load_named_float_grid(str(filename), name)
    bounds = grid.active_world_bounds()
    if bounds is None:
        raise ValueError(f'{path}: OpenVDB density grid is empty')
    voxel = _positive(grid.voxel_size, 'OpenVDB density voxel size')
    lo, hi = bounds
    matrix = cache.GetLocalToWorldTransform(asset_prim)
    corners = [_vec(matrix.Transform(Gf.Vec3d(x, y, z)), scale)
               for x in (lo[0]-voxel, hi[0]+voxel)
               for y in (lo[1]-voxel, hi[1]+voxel)
               for z in (lo[2]-voxel, hi[2]+voxel)]
    bounds_min = tuple(min(p[i] for p in corners) for i in range(3))
    bounds_max = tuple(max(p[i] for p in corners) for i in range(3))
    density_voxel = _transformed_voxel_size(voxel, matrix, scale)
    # USD/Houdini fog density is normally positive; PhysVFX density is negative.
    field = _world_to_local(fx.negate(fx.make_grid_field(grid)), matrix, scale, str(asset_prim.GetPath()))
    rgb = _display_color(prim)
    return SceneObject(path, 'usd_volume', field, fx.Color(*rgb, 0), rgb,
                       bounds_min=bounds_min, bounds_max=bounds_max, is_density=True,
                       density_voxel_size=density_voxel)


def _relationship_target(prim, name, required=True):
    rel = prim.GetRelationship('pbvfx:' + name)
    targets = [str(target) for target in rel.GetTargets()] if rel else []
    if len(targets) > 1 or (required and len(targets) != 1):
        raise ValueError(f'{prim.GetPath()}: pbvfx:{name} requires {"one target" if required else "at most one target"}')
    return targets[0] if targets else None


def _initial_advection_velocity(stage, prim, scale):
    path = _relationship_target(prim, 'velocityInput')
    velocity = stage.GetPrimAtPath(path)
    if not velocity:
        raise ValueError(f'{prim.GetPath()}: velocity prim {path} does not exist')
    kind = str(_custom(velocity, 'velocityKind', ''))
    base = _fxvec(_vec(_custom(velocity, 'velocityBase', (0, 0, 0)), scale))
    if kind == 'constant':
        return fx.make_constant(base)
    amplitude = _positive(_custom(velocity, 'velocityNoiseAmplitude', 1.0), 'velocity amplitude', allow_zero=True)
    if kind == 'vdb':
        volume_path = _relationship_target(velocity, 'velocityVolume')
        volume = stage.GetPrimAtPath(volume_path)
        if not volume or not _is_usd_volume(volume):
            raise ValueError(f'{path}: velocity input must reference a USD Volume')
        asset, filename, name = _usd_volume_asset(stage, volume, 'velocity')
        with _timed(f'Load USD velocity {volume_path} ({name})'):
            grid = fx.load_named_vector_grid(str(filename), name)
        matrix = UsdGeom.XformCache(Usd.TimeCode.Default()).GetLocalToWorldTransform(asset)
        determinant = float(matrix.GetDeterminant())
        if not math.isfinite(determinant) or abs(determinant) < 1e-12:
            raise ValueError(f'{volume_path}: singular velocity transform')
        inverse = matrix.GetInverse()
        origin = _vec(inverse.Transform(Gf.Vec3d(0, 0, 0)))
        axes = []
        world_axes = []
        for axis in ((1, 0, 0), (0, 1, 0), (0, 0, 1)):
            p = _vec(inverse.Transform(Gf.Vec3d(*(x / scale for x in axis))))
            axes.append(tuple(p[i] - origin[i] for i in range(3)))
            world_axes.append(_vec(matrix.TransformDir(Gf.Vec3d(*axis)), scale))
        return fx.affine_transform_velocity_field(fx.make_vector_grid_field(grid), _fxvec(origin),
            *(_fxvec(axis) for axis in axes), *(_fxvec(axis) for axis in world_axes), base, amplitude)
    if kind != 'perlin':
        raise ValueError(f'{path}: expected a PhysVFX Velocity prim')
    roughness = _positive(_custom(velocity, 'velocityNoiseRoughness', 0.5), 'velocity roughness', allow_zero=True)
    octaves = _positive(_custom(velocity, 'velocityNoiseOctaves', 3.0), 'velocity octaves')
    frequency = _positive(_custom(velocity, 'velocityNoiseFrequency', 1.0), 'velocity frequency') / scale
    jump = _positive(_custom(velocity, 'velocityNoiseFrequencyJump', 2.0), 'velocity frequency jump')
    translation = _fxvec(_vec(_custom(velocity, 'velocityNoiseTranslation', (0, 0, 0)), scale))
    amplitude *= scale
    return fx.make_advection_velocity(fx.FSVals(roughness, octaves, translation, frequency, jump), base, amplitude)


def _read_advection_force(stage, prim, scale):
    """Read static force parameters; animated pattern motion uses simulated time."""
    path = _relationship_target(prim, 'forceInput', required=False)
    if not path:
        return None
    force = stage.GetPrimAtPath(path)
    if not force:
        raise ValueError(f'{prim.GetPath()}: force prim {path} does not exist')
    kind = str(_custom(force, 'forceKind', ''))
    if kind not in ('constant', 'perlin'):
        raise ValueError(f'{path}: expected a PhysVFX Force prim')
    acceleration = _vec(_custom(force, 'forceAcceleration', (0, 0, 0)), scale)
    if len(acceleration) != 3:
        raise ValueError(f'{path}: force acceleration must have three components')
    result = {'kind': kind, 'acceleration': acceleration}
    if kind == 'perlin':
        translation = _vec(_custom(force, 'forceNoiseTranslation', (0, 0, 0)), scale)
        drift = _vec(_custom(force, 'forceNoiseDrift', (0, 0, 0)), scale)
        if len(translation) != 3 or len(drift) != 3:
            raise ValueError(f'{path}: noise translation and drift must have three components')
        result.update(translation=translation, drift=drift,
            amplitude=_positive(_custom(force, 'forceNoiseAmplitude', 1.0), 'force noise amplitude', allow_zero=True) * scale,
            roughness=_positive(_custom(force, 'forceNoiseRoughness', 0.5), 'force noise roughness', allow_zero=True),
            octaves=_positive(_custom(force, 'forceNoiseOctaves', 3.0), 'force noise octaves'),
            frequency=_positive(_custom(force, 'forceNoiseFrequency', 1.0), 'force noise frequency') / scale,
            jump=_positive(_custom(force, 'forceNoiseFrequencyJump', 2.0), 'force noise frequency jump'))
    return result


def _advection_force_delta(force, dt, elapsed):
    """Integrate acceleration over one substep; time is measured from simulation start."""
    base = _fxvec(tuple(value * dt for value in force['acceleration']))
    if force['kind'] == 'constant':
        return fx.make_constant(base)
    offset = _fxvec(tuple(x + v * elapsed for x, v in zip(force['translation'], force['drift'])))
    vals = fx.FSVals(force['roughness'], force['octaves'], offset, force['frequency'], force['jump'])
    return fx.make_advection_velocity(vals, base, force['amplitude'] * dt)


def _advection_cache_key(stage, prim, settings):
    """Hash velocity/collider inputs, including referenced file contents.

    Density is a passive tracer: it does not affect the simulated velocity or
    maps. It is applied afresh to the cached maps on every render.
    """
    digest = hashlib.sha256()
    def feed(value):
        data = str(value).encode('utf-8')
        digest.update(len(data).to_bytes(8, 'little'))
        digest.update(data)
    def file_hash(filename):
        with open(filename, 'rb') as stream:
            while True:
                chunk = stream.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
    feed('physvfx-advection-map-cache-v1')
    feed(sys.byteorder)
    feed(json.dumps(settings, sort_keys=True))
    # Include implementation versions, so rebuilding the extension or updating
    # the renderer cannot silently reuse results produced by older algorithms.
    for filename in (__file__, getattr(fx, '__file__', None)):
        if filename and os.path.isfile(filename):
            file_hash(filename)
    xforms = UsdGeom.XformCache(Usd.TimeCode.Default())
    visited = set()
    def visit(path):
        path = str(path)
        if path in visited:
            return
        visited.add(path)
        item = stage.GetPrimAtPath(path)
        if not item:
            raise ValueError(f'{prim.GetPath()}: cache input {path} does not exist')
        if (_custom(item, 'stamp', False) or item.IsA(UsdGeom.Mesh) or
                _custom(item, 'field_type', '') in ('wisp', 'wisp_spline', 'point_noise')):
            raise ValueError(f'{path}: advection caching does not support a stamped or mesh collider; disable the cache or use an analytic collider')
        feed(path)
        feed(item.GetTypeName())
        feed(xforms.GetLocalToWorldTransform(item))
        for attr in sorted(item.GetAttributes(), key=lambda a: a.GetName()):
            if not attr.HasAuthoredValueOpinion():
                continue
            value = attr.Get()
            feed(attr.GetName())
            feed(repr(value))
            if hasattr(value, 'path') and hasattr(value, 'resolvedPath') and value.path:
                filename = value.resolvedPath
                if not filename:
                    root = stage.GetRootLayer().realPath
                    filename = os.path.join(os.path.dirname(root), value.path) if root else value.path
                if not os.path.isfile(filename):
                    raise ValueError(f'{path}: cannot fingerprint referenced asset {filename}')
                file_hash(filename)
        for rel in sorted(item.GetRelationships(), key=lambda r: r.GetName()):
            feed(rel.GetName())
            targets = sorted(str(target) for target in rel.GetTargets())
            for target in targets:
                feed(target)
                visit(target.split('.')[0])
        for child in sorted(item.GetChildren(), key=lambda c: str(c.GetPath())):
            if not _custom(child, 'preview', False):
                visit(child.GetPath())
    visit(_relationship_target(prim, 'velocityInput'))
    collision_path = _relationship_target(prim, 'collisionInput', required=False)
    if collision_path:
        visit(collision_path)
    force_path = _relationship_target(prim, 'forceInput', required=False)
    if force_path:
        visit(force_path)
    return digest.hexdigest()


def _advection_density_cache_key(stage, prim, source, settings, preview, stamp_cache, params):
    """Fingerprint the evaluated source independently from the velocity maps."""
    digest = hashlib.sha256()
    def feed(value):
        data = str(value).encode('utf-8')
        digest.update(len(data).to_bytes(8, 'little'))
        digest.update(data)
    def file_hash(filename):
        with open(filename, 'rb') as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                digest.update(chunk)
    def value_hash(value):
        if hasattr(value, 'path') and hasattr(value, 'resolvedPath'):
            feed(repr(value))
            if value.path:
                filename = value.resolvedPath
                if not filename:
                    root = stage.GetRootLayer().realPath
                    filename = os.path.join(os.path.dirname(root), value.path) if root else value.path
                if not os.path.isfile(filename):
                    raise ValueError(f'{prim.GetPath()}: cannot fingerprint referenced asset {filename}')
                file_hash(filename)
        elif type(value).__module__.startswith('pxr.Vt') or isinstance(value, (list, tuple)):
            feed(len(value))
            for element in value:
                value_hash(element)
        else:
            feed(repr(value))
    feed('physvfx-advected-density-v1')
    feed(sys.byteorder)
    feed(json.dumps(params, sort_keys=True))
    feed((source.kind, source.is_density, source.color_is_uniform, source.rgb,
          source.density_voxel_size, source.bounds_min, source.bounds_max))
    feed((settings.density_voxel_size, getattr(settings, 'color_voxel_size', None)))
    if preview:
        feed((preview.voxel_multiplier, preview.dot_fraction))
    xforms = UsdGeom.XformCache(Usd.TimeCode.Default())
    visited = set()
    def visit(path):
        path = str(path)
        if path in visited:
            return
        visited.add(path)
        item = stage.GetPrimAtPath(path)
        if not item:
            raise ValueError(f'{prim.GetPath()}: density cache input {path} does not exist')
        feed(path)
        feed(item.GetTypeName())
        feed(xforms.GetLocalToWorldTransform(item))
        for attr in sorted(item.GetAttributes(), key=lambda a: a.GetName()):
            if not attr.HasAuthoredValueOpinion():
                continue
            feed(attr.GetName())
            if attr.HasMetadata('interpolation'):
                feed(attr.GetMetadata('interpolation'))
            value_hash(attr.Get())
        if stamp_cache:
            filename = stamp_cache.path_for(item)
            if filename is not None and filename.is_file():
                feed('source-stamp-cache')
                file_hash(filename)
        for rel in sorted(item.GetRelationships(), key=lambda r: r.GetName()):
            feed(rel.GetName())
            for target in sorted(str(t) for t in rel.GetTargets()):
                feed(target)
                visit(target.split('.')[0])
        for child in sorted(item.GetChildren(), key=lambda c: str(c.GetPath())):
            if not _custom(child, 'preview', False):
                visit(child.GetPath())
    visit(source.path)
    return digest.hexdigest()


@contextmanager
def _advection_cache_lock(directory):
    # Workers rendering a sequence may overlap; serialize readers/writers for
    # the same simulation so a checkpoint is never observed half-written.
    import fcntl
    os.makedirs(directory, exist_ok=True)
    with open(os.path.join(directory, '.lock'), 'a+b') as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _advection_step_paths(directory, step):
    prefix = os.path.join(directory, f'step_{step:08d}')
    return prefix + '.vdb', prefix + '.velocity', prefix + '.complete'


def _advection_read_step(directory, step):
    mapfile, velocityfile, marker = _advection_step_paths(directory, step)
    if not all(os.path.isfile(p) for p in (mapfile, velocityfile, marker)):
        return None
    try:
        with open(marker, 'r', encoding='utf-8') as f:
            metadata = json.load(f)
        for name, filename in (('map', mapfile), ('velocity', velocityfile)):
            h = hashlib.sha256()
            with open(filename, 'rb') as f:
                for chunk in iter(lambda: f.read(1024 * 1024), b''):
                    h.update(chunk)
            if h.hexdigest() != metadata[name]:
                return None
        return mapfile, velocityfile
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _density_checkpoint_paths(directory, step):
    prefix = os.path.join(directory, f'density_{step:08d}')
    return prefix + '.vdb', prefix + '.complete'


def _read_density_checkpoint(directory, step, has_varying_color):
    filename, marker = _density_checkpoint_paths(directory, step)
    if not os.path.isfile(filename) or not os.path.isfile(marker):
        return None
    try:
        with open(marker, 'r', encoding='utf-8') as f:
            metadata = json.load(f)
        if metadata['varying_color'] != has_varying_color:
            return None
        digest = hashlib.sha256()
        with open(filename, 'rb') as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b''):
                digest.update(chunk)
        if digest.hexdigest() != metadata['sha256']:
            return None
        if has_varying_color:
            return fx.load_wisp_grids(filename)
        return (fx.load_float_grid(filename), None)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        return None


def _save_density_checkpoint(directory, step, density_grid, color_grid):
    os.makedirs(directory, exist_ok=True)
    filename, marker = _density_checkpoint_paths(directory, step)
    suffix = '.tmp-' + uuid.uuid4().hex
    temp_file, temp_marker = filename + suffix, marker + suffix
    try:
        if color_grid is None:
            fx.save_to_disk(density_grid, temp_file)
        else:
            fx.save_wisp_grids(density_grid, color_grid, temp_file)
        digest = hashlib.sha256()
        with open(temp_file, 'rb') as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b''):
                digest.update(chunk)
        with open(temp_marker, 'w', encoding='utf-8') as f:
            json.dump({'sha256': digest.hexdigest(), 'varying_color': color_grid is not None}, f)
        if os.path.exists(marker):
            os.unlink(marker)
        os.replace(temp_file, filename)
        os.replace(temp_marker, marker)
    finally:
        for item in (temp_file, temp_marker):
            if os.path.exists(item):
                os.unlink(item)


def _advection_save_step(directory, step, grid, velocity, lower, dims, voxel):
    mapfile, velocityfile, marker = _advection_step_paths(directory, step)
    suffix = '.tmp-' + uuid.uuid4().hex
    temp_map, temp_velocity, temp_marker = (p + suffix for p in (mapfile, velocityfile, marker))
    try:
        fx.save_advection_map_grid(grid, temp_map)
        fx.save_advection_velocity(velocity, lower, *dims, voxel, temp_velocity)
        hashes = {}
        for name, filename in (('map', temp_map), ('velocity', temp_velocity)):
            h = hashlib.sha256()
            with open(filename, 'rb') as f:
                for chunk in iter(lambda: f.read(1024 * 1024), b''):
                    h.update(chunk)
            hashes[name] = h.hexdigest()
        with open(temp_marker, 'w', encoding='utf-8') as f:
            json.dump(hashes, f)
        # A stale marker must never describe a new pair of files.
        if os.path.exists(marker):
            os.unlink(marker)
        os.replace(temp_map, mapfile)
        os.replace(temp_velocity, velocityfile)
        os.replace(temp_marker, marker)
    finally:
        for filename in (temp_map, temp_velocity, temp_marker):
            if os.path.exists(filename):
                os.unlink(filename)


def _run_advection(stage, prim, source, collider, settings, scale, preview, stamp_cache=None):
    path = str(prim.GetPath())
    lo = _vec(_custom(prim, 'advectionBoundsMin', (-2, -2, -2)), scale)
    hi = _vec(_custom(prim, 'advectionBoundsMax', (2, 2, 2)), scale)
    if any(a >= b for a, b in zip(lo, hi)):
        raise ValueError(f'{path}: invalid simulation bounds')
    voxel = _positive(_custom(prim, 'advectionVelocityVoxel', 0.1), 'velocity voxel size') * scale
    override = _positive(_custom(prim, 'advectionCMVoxel', 0.0), 'CM voxel size', allow_zero=True)
    source_prim = stage.GetPrimAtPath(source.path)
    multiplier = preview.voxel_multiplier if preview else 1.0
    source_voxel = (source.density_voxel_size if source.density_voxel_size is not None
                    else _object_voxel_size(source_prim, settings, scale, multiplier))
    cm_voxel = override * scale if override else source_voxel
    dims = tuple(max(1, math.ceil((b - a) / voxel - 1e-9)) for a, b in zip(lo, hi))
    start = int(_custom(prim, 'advectionStartFrame', 1))
    frame = int(_custom(prim, 'advectionFrame', start))
    substeps = int(_custom(prim, 'advectionSubsteps', 1))
    igs_steps = int(_custom(prim, 'advectionIGSSteps', 3))
    iterations = int(_custom(prim, 'advectionIterations', 10))
    if min(substeps, igs_steps, iterations) < 1:
        raise ValueError(f'{path}: simulation step and projection counts must be positive')
    time_scale = _positive(_custom(prim, 'advectionTimeScale', 1.0), 'simulation time scale')
    fps = _positive(stage.GetTimeCodesPerSecond(), 'stage time codes per second')
    dt = time_scale / (fps * substeps)
    boundary = str(_custom(prim, 'advectionBoundary', 'free_slip'))
    modes = {'free_slip': fx.CollisionBoundaryMode.FreeSlip, 'no_slip': fx.CollisionBoundaryMode.NoSlip}
    if boundary not in modes:
        raise ValueError(f'{path}: unsupported collision boundary {boundary!r}')
    collision = collider.field if collider is not None else None
    force = _read_advection_force(stage, prim, scale)
    lower, upper = _fxvec(lo), _fxvec(hi)
    continuous = bool(_custom(prim, 'advectionContinuousEmission', False))
    emission_rate = _positive(_custom(prim, 'advectionEmissionRate', 1.0), 'emission rate', allow_zero=True)
    start_with_source = bool(_custom(prim, 'advectionStartWithSource', True))
    stamp_density = bool(_custom(prim, 'advectionStampDensity', False))
    density_override = _positive(_custom(prim, 'advectionDensityVoxel', 0.0),
                                 'advected density voxel size', allow_zero=True)
    density_voxel = density_override * scale if density_override else source_voxel
    density_bounds = fx.world_space_to_bounds(lower, upper, density_voxel) if stamp_density else None
    # A signed implicit field must become negative fog density before it can
    # be added; re-masking an already accumulated density would erase strength.
    result_is_density = source.is_density or continuous or stamp_density
    emitter = None
    if continuous or stamp_density:
        source_density = source.field if source.is_density else fx.negate(fx.mask(source.field))
        emitter = fx.clip_advection_field(source_density, collision, lower, upper, True)
        field = emitter if not continuous or start_with_source else fx.make_constant(0.0)
        if continuous:
            emitted = fx.scale_density_values(emitter, emission_rate * dt)
    else:
        field = fx.clip_advection_field(source.field, collision, lower, upper, source.is_density)
    color = source.color_field
    count = max(0, frame - start) * substeps
    def apply_map(cm):
        nonlocal field, color
        field = fx.clip_advection_field(fx.make_warp_field(field, cm), collision, lower, upper, result_is_density)
        if color is not None and not source.color_is_uniform:
            color = fx.make_warp_field(color, cm)
        if continuous and emission_rate > 0:
            # Composite the source with the transported density; color is
            # density-weighted using exactly the same emission impulse.
            if color is not None and not source.color_is_uniform:
                color = fx.make_density_weighted_color_field([field, emitted], [color, source.color_field])
            field = fx.add(field, emitted)
        if stamp_density:
            # Materialize after emission, so each sample includes all density
            # and color added during this substep. Zero is empty fog density.
            with _timed(f'Stamp advected density {path}'):
                density_grid = fx.stamp_grid_parallel(density_voxel, 0.0, field, density_bounds, True)
                color_grid = None
                if color is not None and not source.color_is_uniform:
                    color_grid = fx.stamp_color_to_grid(color, density_bounds, density_voxel)
                    color = fx.make_grid_field(color_grid)
                field = fx.clip_advection_field(fx.make_grid_field(density_grid), collision, lower, upper, True)
            return density_grid, color_grid
        return None

    def simulate(directory=None, density_directory=None):
        nonlocal field, color
        cached = 0
        velocity = None
        if density_directory:
            # A complete density+velocity pair is a full restart state; earlier
            # maps and stamps do not need to be read or evaluated.
            varying = color is not None and not source.color_is_uniform
            for step in range(count, 0, -1):
                grids = _read_density_checkpoint(density_directory, step, varying)
                if grids is None:
                    continue
                files = _advection_read_step(directory, step)
                if files is None:
                    continue
                try:
                    velocity = fx.load_advection_velocity(lower, *dims, voxel, files[1])
                except (OSError, ValueError, RuntimeError):
                    continue
                field = fx.clip_advection_field(fx.make_grid_field(grids[0]), collision, lower, upper, True)
                if varying:
                    color = fx.make_grid_field(grids[1])
                cached = step
                _progress(f'Advection density cache hit for {path}: resumed at step {cached}/{count}')
                break
        elif directory:
            # Rebuild the field from the exact stored map chain. The final
            # velocity checkpoint alone is sufficient to resume simulation.
            for step in range(1, count + 1):
                files = _advection_read_step(directory, step)
                if files is None:
                    break
                mapfile, velocityfile = files
                cm = fx.advection_map_from_grid(fx.load_named_vector_grid(mapfile, 'advection_map'))
                apply_map(cm)
                cached = step
            if cached:
                velocity = fx.load_advection_velocity(lower, *dims, voxel, velocityfile)
                _progress(f'Advection cache hit for {path}: reused {cached}/{count} steps')
        if velocity is None and not (density_directory and count > 0):
            with _timed(f'Project initial velocity {path}'):
                velocity = fx.project_advection_velocity(_initial_advection_velocity(stage, prim, scale), lower, *dims,
                                                          voxel, collision, iterations, modes[boundary])
        for step in range(cached, count):
          with _timed(f'Advection {path} step {step + 1}/{count}'):
            files = _advection_read_step(directory, step + 1) if density_directory else None
            if files is not None:
                cm = fx.advection_map_from_grid(fx.load_named_vector_grid(files[0], 'advection_map'))
                density_grids = apply_map(cm)
                velocity = fx.load_advection_velocity(lower, *dims, voxel, files[1])
                _save_density_checkpoint(density_directory, step + 1, *density_grids)
                continue
            if velocity is None:
                with _timed(f'Project initial velocity {path}'):
                    velocity = fx.project_advection_velocity(_initial_advection_velocity(stage, prim, scale), lower, *dims,
                                                              voxel, collision, iterations, modes[boundary])
            if directory:
                grid = fx.make_advection_map_grid(velocity, dt, igs_steps, lower, upper, cm_voxel)
                cm = fx.advection_map_from_grid(grid)
            else:
                cm = fx.make_stamped_advection_map(velocity, dt, igs_steps, lower, upper, cm_voxel)
            density_grids = apply_map(cm)
            advected_velocity = fx.make_warp_field(velocity, cm)
            if force is not None:
                # Add the acceleration impulse once per substep, then project
                # the combined velocity and enforce the collision boundary.
                force_delta = _advection_force_delta(force, dt, (step + 0.5) * dt)
                advected_velocity = fx.add(advected_velocity, force_delta)
            velocity = fx.project_advection_velocity(advected_velocity, lower, *dims, voxel,
                                                     collision, iterations, modes[boundary])
            if directory:
                _advection_save_step(directory, step + 1, grid, velocity, lower, dims, voxel)
                # Continue with exactly the same reconstruction used on resume.
                velocity = fx.load_advection_velocity(lower, *dims, voxel,
                                                      _advection_step_paths(directory, step + 1)[1])
                if density_directory:
                    _save_density_checkpoint(density_directory, step + 1, *density_grids)

    if bool(_custom(prim, 'advectionCacheEnabled', False)):
        root = str(_custom(prim, 'advectionCacheDirectory', '')).strip()
        if not root:
            raise ValueError(f'{path}: Advection Cache Directory is required')
        if '$' in root:
            raise ValueError(f'{path}: Advection Cache Directory contains an unexpanded variable: {root}')
        params = dict(lo=lo, hi=hi, dims=dims, voxel=voxel, cm_voxel=cm_voxel, start=start,
                      dt=dt, igs_steps=igs_steps, iterations=iterations, boundary=boundary, scale=scale)
        key = _advection_cache_key(stage, prim, params)
        node_key = hashlib.sha256(path.encode('utf-8')).hexdigest()[:16]
        directory = os.path.join(os.path.abspath(os.path.expanduser(root)), node_key, key)
        density_directory = None
        if stamp_density:
            density_params = dict(voxel=density_voxel, continuous=continuous,
                                  emission_rate=emission_rate, start_with_source=start_with_source)
            density_key = _advection_density_cache_key(stage, prim, source, settings, preview,
                                                       stamp_cache, density_params)
            density_directory = os.path.join(directory, 'density', density_key)
        with _advection_cache_lock(directory):
            simulate(directory, density_directory)
    else:
        simulate()
    return SceneObject(path, 'advect', field, source.color, source.rgb, bounds_min=lo, bounds_max=hi,
                       is_density=result_is_density, color_field=color, color_is_uniform=source.color_is_uniform,
                       density_voxel_size=density_voxel if stamp_density else source_voxel)


def get_scene_objects(stage, settings, volume_meters_per_unit=1.0, cache_dir="cache", preview=None, static_cache_dir=None):
    """Resolve geometry and operation relationships; return unconsumed roots."""
    scale = _unit_scale(stage, volume_meters_per_unit)
    cache = UsdGeom.XformCache(Usd.TimeCode.Default())
    stamp_cache = StampCache(None if preview else cache_dir, None if preview else static_cache_dir)
    # Houdini viewport guides are geometry but are not renderer scene objects.
    prims = [p for p in stage.Traverse() if not _custom(p, 'preview', False)]
    operations = {}
    objects = {}
    volume_inputs = set()
    for candidate in prims:
        if _custom(candidate, 'operation', None) == 'advect':
            for relationship in ('inputs', 'collisionInput'):
                target = _relationship_target(candidate, relationship, required=(relationship == 'inputs'))
                if target: volume_inputs.add(target)
    # Reject ambiguous names before creating any cache files.
    for prim in prims:
        if (_custom(prim, 'field_type', None) in ('wisp', 'wisp_spline', 'point_noise') or
            prim.IsA(UsdGeom.Mesh) or _custom(prim, 'stamp', False) is True):
            stamp_cache.path_for(prim)
    wisp_objects = _build_wisp_objects(prims, settings, scale, stamp_cache.directory, preview, stamp_cache.static_directory)
    for prim in prims:
        path = str(prim.GetPath())
        op = _custom(prim, 'operation', None)
        if op is not None:
            operations[path] = (prim, str(op))
            continue
        field_type = _custom(prim, 'field_type', None)
        if field_type is not None and field_type not in ('wisp', 'wisp_spline', 'point_noise', 'plane', 'infinite_plane'):
            raise ValueError(f'{path}: unknown pbvfx:field_type {field_type!r}')
        if field_type and _custom(prim, 'isf_type', None) is not None:
            raise ValueError(f'{path}: choose either pbvfx:field_type or pbvfx:isf_type')
        if path in volume_inputs and _is_usd_volume(prim):
            item = _usd_volume_object(stage, prim, cache, scale)
        elif field_type == 'point_noise':
            item = get_point_noise_object(prim, cache, settings, scale, stamp_cache, preview)
        elif field_type == 'wisp':
            item = wisp_objects[path]
        elif field_type == 'wisp_spline':
            item = wisp_objects[path]
        elif field_type == 'plane':
            item = get_plane_object(prim, cache, scale)
        elif field_type == 'infinite_plane':
            item = get_infinite_plane_object(prim, cache, scale)
        else:
            item = get_isf_object(prim, cache, scale)
        if item is None and prim.IsA(UsdGeom.Mesh):
            item = get_mesh_object(prim, settings, volume_meters_per_unit, stamp_cache, scale, preview)
        elif item is None and _is_usd_volume(prim):
            # A velocity-only or otherwise unrelated USD Volume is not a
            # renderable scalar field unless referenced by an advection node.
            continue
        elif item is None and prim.IsA(UsdGeom.Gprim):
            raise ValueError(f'{path}: untagged geometry must be a USD Mesh')
        if item is not None:
            item = _prepare_object(prim, item, settings, stamp_cache, cache.GetLocalToWorldTransform(prim), scale, preview)
            objects[path] = _ensure_color_grid(item, settings)

    consumed, active = set(), set()

    def resolve(path):
        if path in objects:
            return objects[path]
        if path in active:
            raise ValueError(f'{path}: cyclic field operation')
        if path not in operations:
            raise ValueError(f'{path}: field operation input does not reference a field prim')
        prim, name = operations[path]
        if name == 'advect':
            density_path = _relationship_target(prim, 'inputs')
            collision_path = _relationship_target(prim, 'collisionInput', required=False)
            if collision_path == density_path:
                raise ValueError(f'{path}: collision and density must be different fields')
            active.add(path)
            try:
                source = resolve(density_path)
                collider = resolve(collision_path) if collision_path else None
            finally:
                active.remove(path)
            consumed.add(density_path)
            if collision_path and not bool(_custom(prim, 'advectionRenderCollider', False)):
                consumed.add(collision_path)
            objects[path] = _ensure_color_grid(_run_advection(stage, prim, source, collider, settings, scale, preview, stamp_cache), settings)
            return objects[path]
        if name not in FIELD_OPERATIONS:
            raise ValueError(f'{path}: unknown field operation {name!r}')
        count, callback, policy = FIELD_OPERATIONS[name]
        rel = prim.GetRelationship('pbvfx:inputs')
        targets = [str(target) for target in rel.GetTargets()] if rel else []
        if len(targets) != count:
            raise ValueError(f'{path}: {name} requires {count} input(s)')
        active.add(path)
        inputs = [resolve(target) for target in targets]
        active.remove(path)
        consumed.update(targets)
        field = callback(prim, inputs, scale)
        if policy == 'explicit':
            lo, hi = _bounds(prim, scale)
            field = _clip_field(field, lo, hi)
        elif policy == 'displacement':
            if inputs[0].bounds_min is None:
                lo = hi = None
            else:
                # Estimate only, for automatic grids and shadow regions. The
                # analytic field and camera rays are never clipped by this box.
                amplitude = abs(float(_custom(prim, 'amplitude', 0.25))) * scale
                if name == 'terrain_displace' or (name == 'noise_warp' and str(_custom(prim, 'noiseType', 'fspn')) == 'fstn'):
                    amplitude *= max(float(_custom(prim, 'terrainAmpPos', 1.0)), float(_custom(prim, 'terrainAmpNeg', 1.0)))
                padding = 4.0 * amplitude
                lo = tuple(x - padding for x in inputs[0].bounds_min)
                hi = tuple(x + padding for x in inputs[0].bounds_max)
        elif policy == 'inputs':
            finite = [obj for obj in inputs if obj.bounds_min is not None]
            if name == 'cutout':
                finite = inputs[:1] if inputs[0].bounds_min is not None else []
            elif name in ('union', 'add', 'subtract') and len(finite) != len(inputs):
                finite = []
            lo = tuple(min(obj.bounds_min[i] for obj in finite) for i in range(3)) if finite else None
            hi = tuple(max(obj.bounds_max[i] for obj in finite) for i in range(3)) if finite else None
        else:
            raise ValueError(f'{path}: unknown operation bounds policy {policy!r}')
        explicit_color = bool(prim.GetAttribute('primvars:displayColor') or prim.GetAttribute('pbvfx:color'))
        rgb = _display_color(prim) if explicit_color else inputs[0].rgb
        color_field = None
        uniform_color = True
        if not explicit_color:
            if len(inputs) == 1 or name in ('cutout', 'subtract'):
                color_field = inputs[0].color_field
                uniform_color = inputs[0].color_is_uniform
            else:
                input_density = [obj.field if obj.is_density else fx.negate(fx.mask(obj.field)) for obj in inputs]
                color_field = fx.make_density_weighted_color_field(input_density, [obj.color_field for obj in inputs])
                uniform_color = False
        item = SceneObject(path, name, field, fx.Color(*rgb, 0), rgb,
                           bounds_min=lo, bounds_max=hi, color_field=color_field, color_is_uniform=uniform_color)
        item = _prepare_object(prim, item, settings, stamp_cache, cache.GetLocalToWorldTransform(prim), scale, preview)
        if color_field is not None and not item.color_is_uniform and item.stamped:
            voxel = _positive(settings.color_voxel_size, 'color voxel size')
            lo_color = tuple(x - 2 * voxel for x in item.bounds_min)
            hi_color = tuple(x + 2 * voxel for x in item.bounds_max)
            bounds = fx.world_space_to_bounds(_fxvec(lo_color), _fxvec(hi_color), voxel)
            with _timed(f'Stamp color field {path}'):
                item.color_field = fx.make_grid_field(fx.stamp_color_to_grid(color_field, bounds, voxel))
        objects[path] = _ensure_color_grid(item, settings)
        return objects[path]

    for path in operations:
        resolve(path)
    roots = [objects[str(p.GetPath())] for p in prims
             if str(p.GetPath()) in objects and str(p.GetPath()) not in consumed]
    for obj in roots:
        if obj.bounds_min is None:
            raise ValueError(f'{obj.path}: unbounded root cannot be rendered; use it as a cutter or specify stamp bounds')
    return roots


@dataclass
class Scene:
    settings: object
    camera_info: CameraInfo
    lights: list
    objects: list
    sdf: object
    density: object
    color: object
    bounds_min: tuple
    bounds_max: tuple
    shadow_regions: list
    shadow_cache_specs: list
    shadow_light_paths: list

    @property
    def camera(self): return self.camera_info.native
    @property
    def eye(self): return self.camera_info.eye
    @property
    def view(self): return self.camera_info.view
    @property
    def up(self): return self.camera_info.up
    @property
    def horizontal_fov(self): return self.camera_info.horizontal_fov
    @property
    def field(self): return self.sdf
    @property
    def center(self): return self.objects[0].center if len(self.objects) == 1 else None
    @property
    def radius(self): return self.objects[0].radius if len(self.objects) == 1 else None
    @property
    def light_position(self):
        light = _one(self.lights, 'light')
        return (light.position.x, light.position.y, light.position.z)
    @property
    def light_color(self):
        light = _one(self.lights, 'light')
        return (light.color.red, light.color.green, light.color.blue)
    @property
    def light_shadow_kappa(self): return _one(self.lights, 'light').kappa

    def render(self, filename, preview_filename=None):
        with _timed(f'Render scene and write {filename}'):
            args = [self.density, self.color, self.camera, self.lights, self.settings,
                    _fxvec(self.bounds_min), _fxvec(self.bounds_max), str(filename),
                    [(_fxvec(a), _fxvec(b)) for a, b in self.shadow_regions]]
            if any(spec['load'] for spec in self.shadow_cache_specs):
                args.append(self.load_shadow_caches())
            elif preview_filename:
                args.append([])
            if preview_filename:
                args.append(str(preview_filename))
            fx.render_usd_scene(*args)

    def _shadow_cache_metadata(self, index):
        return {'format': 1, 'region': self.shadow_cache_specs[index]['path'],
                'regions': [[list(a), list(b)] for a, b in self.shadow_regions],
                'voxel_size': self.settings.shadow_voxel_size,
                'step': self.settings.shadow_step,
                'lights': [{'path': path, 'position': [light.position.x, light.position.y, light.position.z],
                            'kappa': light.kappa}
                           for path, light in zip(self.shadow_light_paths, self.lights)]}

    def _cache_manifest_path(self, index):
        spec = self.shadow_cache_specs[index]
        if not spec['directory']:
            raise ValueError(f"{spec['path']}: set a shadow cache directory")
        key = hashlib.sha256(spec['path'].encode('utf-8')).hexdigest()[:20]
        return Path(spec['directory']) / ('region_' + key + '.json')

    def save_shadow_cache(self, region_path):
        matches = [i for i, spec in enumerate(self.shadow_cache_specs) if spec['path'] == region_path]
        if len(matches) != 1:
            raise ValueError(f'{region_path}: shadow region not found')
        if not self.lights:
            raise ValueError('Cannot cache a shadow region without lights')
        index = matches[0]
        manifest_path = self._cache_manifest_path(index)
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        metadata = self._shadow_cache_metadata(index)
        generation = uuid.uuid4().hex
        region_key = manifest_path.stem
        paths = []
        regions = [(_fxvec(a), _fxvec(b)) for a, b in self.shadow_regions]
        for light_index, light in enumerate(self.lights):
            filename = f'{region_key}_{generation}_{light_index}.vdb'
            target = manifest_path.parent / filename
            with _timed(f'Create shadow cache {region_path}, light {light_index + 1}/{len(self.lights)}'):
                grid = fx.make_shadow_region_grid(self.density, self.settings.shadow_voxel_size,
                                                  regions[index], light, self.settings.shadow_step, regions)
                fx.save_to_disk(grid, str(target))
            paths.append(filename)
        metadata['files'] = paths
        fd, temp = tempfile.mkstemp(prefix=region_key + '_', suffix='.json.tmp', dir=str(manifest_path.parent))
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                json.dump(metadata, stream, sort_keys=True)
            os.replace(temp, manifest_path)
        finally:
            if os.path.exists(temp): os.unlink(temp)
        _progress(f'Saved shadow cache {region_path}: {manifest_path}')

    def load_shadow_caches(self):
        rows = []
        for i, spec in enumerate(self.shadow_cache_specs):
            if not spec['load']:
                rows.append([None] * len(self.lights))
                continue
            manifest_path = self._cache_manifest_path(i)
            try:
                with manifest_path.open(encoding='utf-8') as stream:
                    actual = json.load(stream)
            except (OSError, ValueError) as exc:
                raise ValueError(f"{spec['path']}: cannot read shadow cache {manifest_path}; use Save to Disk") from exc
            if not isinstance(actual, dict):
                raise ValueError(f"{spec['path']}: invalid shadow cache manifest")
            files = actual.pop('files', None)
            if actual != self._shadow_cache_metadata(i) or not isinstance(files, list) or len(files) != len(self.lights):
                raise ValueError(f"{spec['path']}: shadow cache settings or lights changed; save again")
            row = []
            for filename in files:
                if not isinstance(filename, str) or not re.fullmatch(r'region_[0-9a-f]{20}_[0-9a-f]{32}_[0-9]+\.vdb', filename):
                    raise ValueError(f"{spec['path']}: invalid shadow cache file name")
                with _timed(f'Load shadow cache {spec["path"]} ({filename})'):
                    row.append(fx.load_float_grid(str(manifest_path.parent / filename)))
            rows.append(row)
        return rows


def get_shadow_regions(stage, volume_meters_per_unit=1.0):
    """World-axis-aligned boxes from transformed, local-space region prims."""
    scale = _unit_scale(stage, volume_meters_per_unit)
    cache = UsdGeom.XformCache(Usd.TimeCode.Default())
    regions = []
    for prim in stage.Traverse():
        if not _custom(prim, 'shadowRegion', False):
            continue
        lo = _vec(_custom(prim, 'shadowBoundsMin', (-1, -1, -1)))
        hi = _vec(_custom(prim, 'shadowBoundsMax', (1, 1, 1)))
        if any(not math.isfinite(x) for x in (*lo, *hi)) or any(a >= b for a, b in zip(lo, hi)):
            raise ValueError(f'{prim.GetPath()}: invalid shadow region bounds')
        matrix = cache.GetLocalToWorldTransform(prim)
        corners = [_vec(matrix.Transform(Gf.Vec3d(x, y, z)), scale)
                   for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]
        world_lo = tuple(min(p[i] for p in corners) for i in range(3))
        world_hi = tuple(max(p[i] for p in corners) for i in range(3))
        if any(not math.isfinite(x) for x in (*world_lo, *world_hi)) or any(a >= b for a, b in zip(world_lo, world_hi)):
            raise ValueError(f'{prim.GetPath()}: degenerate transformed shadow region')
        regions.append((world_lo, world_hi))
    return regions


@dataclass(frozen=True)
class PreviewQuality:
    resolution_scale: float = 0.25
    step_multiplier: float = 4.0
    voxel_multiplier: float = 2.0
    dot_fraction: float = 0.25

    def __post_init__(self):
        for name, value in (('resolution scale', self.resolution_scale), ('dot fraction', self.dot_fraction)):
            if not math.isfinite(value) or not 0 < value <= 1:
                raise ValueError(f'Preview {name} must be in (0, 1]')
        for name, value in (('step multiplier', self.step_multiplier), ('voxel multiplier', self.voxel_multiplier)):
            if not math.isfinite(value) or value < 1:
                raise ValueError(f'Preview {name} must be at least 1')


def load_scene(filename, volume_meters_per_unit=1.0, cache_dir="cache", preview=None, static_cache_dir=None,
               level_set_acceleration=False, level_set_voxel_size=0.25, dilate_acceleration_density=False):
    """Return PhysVFX components and combined fields for a USD stage."""
    with _timed(f'Open USD stage {filename}'):
        stage = Usd.Stage.Open(str(filename))
    if not stage:
        raise ValueError(f'Could not open USD stage: {filename}')
    with _timed('Read camera, render settings and lights'):
        camera = get_camera_info(stage, volume_meters_per_unit)
        settings = get_render_settings(stage, volume_meters_per_unit, camera)
        settings.level_set_acceleration = bool(level_set_acceleration)
        settings.dilate_acceleration_density = bool(dilate_acceleration_density)
        settings.level_set_voxel_size = _positive(level_set_voxel_size, 'level-set voxel size') * _unit_scale(stage, volume_meters_per_unit)
        if preview:
            settings.width = max(1, round(settings.width * preview.resolution_scale))
            settings.height = max(1, round(settings.height * preview.resolution_scale))
            settings.min_step *= preview.step_multiplier
            settings.max_step *= preview.step_multiplier
            settings.shadow_step *= preview.step_multiplier
            settings.density_voxel_size *= preview.voxel_multiplier
            settings.color_voxel_size *= preview.voxel_multiplier
            settings.shadow_voxel_size *= preview.voxel_multiplier
            settings.level_set_voxel_size *= preview.voxel_multiplier
        lights = get_lights(stage, settings, volume_meters_per_unit)
    with _timed('Build scene fields and operations'):
        objects = get_scene_objects(stage, settings, volume_meters_per_unit, cache_dir, preview, static_cache_dir)
    if not objects:
        raise ValueError('No tagged ISFs or USD meshes found')
    _progress(f'Scene contains {len(objects)} root field(s) and {len(lights)} light(s)')
    sdf = objects[0].field
    for obj in objects[1:]:
        sdf = fx.union_fields(sdf, obj.field)
    densities = [obj.field if obj.is_density else fx.negate(fx.mask(obj.field)) for obj in objects]
    density = densities[0]
    for field in densities[1:]:
        density = fx.union_fields(density, field)
    if any(obj.color_field is not None for obj in objects):
        color = fx.make_density_weighted_color_field(densities,
            [obj.color_field if obj.color_field is not None else fx.make_constant(obj.color) for obj in objects])
    else:
        color = fx.make_scene_color_field([obj.field for obj in objects], [obj.color for obj in objects])
    padding = 3 * max(settings.density_voxel_size, settings.color_voxel_size, settings.shadow_voxel_size)
    bounds_min = tuple(min(obj.bounds_min[i] for obj in objects) - padding for i in range(3))
    bounds_max = tuple(max(obj.bounds_max[i] for obj in objects) + padding for i in range(3))
    specs = [{'path': str(p.GetPath()), 'load': bool(_custom(p, 'shadowCacheLoad', False)) and not preview,
              'directory': str(_custom(p, 'shadowCacheDir', ''))}
             for p in stage.Traverse() if _custom(p, 'shadowRegion', False)]
    light_paths = [str(p.GetPath()) for p in stage.Traverse() if p.IsA(UsdLux.SphereLight)]
    return Scene(settings, camera, lights, objects, sdf, density, color, bounds_min, bounds_max,
                 get_shadow_regions(stage, volume_meters_per_unit), specs, light_paths)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('scene', help='USD scene (.usd, .usda or .usdc)')
    parser.add_argument('--output', help='Output image path, e.g. sphere.exr')
    parser.add_argument('--preview-image', help='Publish ten full-size progressive passes to this image path')
    parser.add_argument('--save-shadow-cache', metavar='REGION_PRIM_PATH', help='Build and save only this region’s shadow maps')
    parser.add_argument('--volume-meters-per-unit', type=float, default=1.0)
    parser.add_argument('--cache-dir', default='cache', help='Directory for named stamp caches (default: cache)')
    parser.add_argument('--static-cache-dir', help='Persistent directory for explicitly static stamp caches')
    parser.add_argument('--level-set-acceleration', action='store_true', help='Build a level set from sampled density for ray acceleration')
    parser.add_argument('--level-set-voxel-size', type=float, default=0.25, help='Acceleration voxel size in stage units')
    parser.add_argument('--dilate-acceleration-density', action='store_true', help='Expand sampled acceleration density by one level-set voxel')
    parser.add_argument('--live-preview', action='store_true', help='Use temporary, reduced-quality interactive rendering')
    parser.add_argument('--live-resolution-scale', type=float, default=0.25)
    parser.add_argument('--live-step-multiplier', type=float, default=4.0)
    parser.add_argument('--live-voxel-multiplier', type=float, default=2.0)
    parser.add_argument('--live-dot-fraction', type=float, default=0.25)
    args = parser.parse_args(argv)
    _progress(f'Starting USD render: {args.scene}')
    start = time.perf_counter()
    if not args.output and not args.save_shadow_cache:
        parser.error('provide --output or --save-shadow-cache')
    if args.preview_image and not args.output:
        parser.error('--preview-image requires --output')
    if args.preview_image and Path(args.preview_image).resolve() == Path(args.output).resolve():
        parser.error('--preview-image and --output must be different files')
    try:
        preview = PreviewQuality(args.live_resolution_scale, args.live_step_multiplier,
                                 args.live_voxel_multiplier, args.live_dot_fraction) if args.live_preview else None
        scene = load_scene(args.scene, args.volume_meters_per_unit, args.cache_dir, preview, args.static_cache_dir,
                           args.level_set_acceleration, args.level_set_voxel_size, args.dilate_acceleration_density)
        if args.save_shadow_cache:
            scene.save_shadow_cache(args.save_shadow_cache)
        if args.output:
            output = Path(args.output)
            output.parent.mkdir(parents=True, exist_ok=True)
            if args.preview_image:
                preview = Path(args.preview_image)
                preview.parent.mkdir(parents=True, exist_ok=True)
                scene.render(output, preview_filename=preview)
            else:
                scene.render(output)
    except (ValueError, RuntimeError) as exc:
        parser.exit(1, f'error: {exc}\n')
    _progress(f'Completed in {time.perf_counter() - start:.2f}s')


if __name__ == '__main__':
    main()

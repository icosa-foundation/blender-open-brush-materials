"""Works out what each brush looks like and how it moves, from its shaders.

This module doesn't need Blender. It uses three.js's axes, like the shaders: Y up and right-handed.
"""

import functools
import json
from collections import namedtuple
from pathlib import Path

from .expr import ONE, ZERO, const, inputs, make, split_lit, symbol
from .glsl import DISCARDED, Shader, Value, matrix, scalar, vector

DATA = Path(__file__).parent / "data"

# Color channels are display values (sRGB), which is what Open Brush works in.
# `alpha` is how much of what's behind is hidden. `opacity` only scales the light a brush adds.
Surface = namedtuple('Surface', 'base specular gloss normal emission opacity alpha blend groups')
Motion = namedtuple('Motion', 'position groups')

# How long ago strokes were painted. Brushes that settle after being painted have settled.
_AGE = 100

# Stand-ins for parts that rely on lights, the camera or the graphics card
_FRAGMENT_OVERRIDES = """
float ApplyFog(float color, float coord) { return color; }
"""
_VERTEX_OVERRIDES = """
float SpreadProgress(float birthTime) { return 1.0; }
float GetParticleSizeAdjust(float birthTime) { return 1.0; }
vec3 recreateCorner(vec3 center, float corner, float rotation, float size) {
  float c = cos(rotation);
  float s = sin(rotation);
  vec3 forward = center - ob_camera_position;
  vec3 right = normalize(cross(forward, ob_camera_up));
  vec3 up = normalize(cross(right, forward));
  float fUp = float(corner == 0.0 || corner == 1.0) * 2.0 - 1.0;
  float fRight = float(corner == 0.0 || corner == 2.0) * 2.0 - 1.0;
  vec2 rotated = vec2(c * fRight + s * fUp, c * fUp - s * fRight) * size;
  return center + right * rotated.x + up * rotated.y;
}
"""
_BRUSH_FRAGMENT_OVERRIDES = {
    # Leaves the alpha to the blending, so brightness is limited before it's faded out
    'Embers': "void main() { fragColor = 2.0 * v_color * u_TintColor * texture(u_MainTex, v_texcoord0); }",
    '3D Printing Brush': """void main() {
        fragColor = vec4(Lit(normalize(cross(dFdx(v_position), dFdy(v_position))), v_color.rgb, vec3(0.0), 0.0), 1.0); }""",
    'LeakyPen': "vec3 computeSimpleLighting(vec3 normal, vec3 albedo) { return Lit(normal, albedo, vec3(0.0), 0.0); }",
}

# These expect V to be counted from the bottom in .tilt files, but it's always from the top here
_V_FROM_TOP = {'Plasma', 'Sparks'}

# Brushes drawn more than once, with different settings each time
PASSES = {'Electricity': [{'u_DisplacementMod': 1.0}, {'u_DisplacementMod': 1.333}, {'u_DisplacementMod': 1.77}]}

# Brushes that are left as they are in newer glTF files. The movement in the first line's shaders never changes,
# so it's all been applied. The others don't have everything they need to move.
_BAKED_STILL = {'DoubleTaperedFlat', 'DoubleTaperedMarker', 'MylarTube', 'Rain', 'Sparks',
                'Electricity', 'WaveformParticles'}

# Movement that newer glTF files have already applied, but the shaders apply again. Times the normal and the radius.
_UNBAKE = {
    'BubbleWand': "sin(a_texcoord0.x * 3.14159)",
    'Disco': "0.6 * pow(sin(a_texcoord0.x * 10.0 + mod(1.0 - a_texcoord0.y, 1.0) * 10.0), 2.0)",
}

# Brushes with a black surface inside a slightly bigger colored one that only shows its far side
SHELLS = {'TubeToonInverted': 0.005}


@functools.cache
def load_brushes() -> dict:
    return json.loads((DATA / "brushes.json").read_text('utf8'))


@functools.cache
def _names_by_guid() -> dict:
    return {guid: name for name, brush in load_brushes().items() for guid in brush['guids']}


def find_brush(name_or_guid):
    """The name used here for a brush, given its name, GUID or glTF material name. None if there's no such brush."""
    text = name_or_guid
    for prefix in ('ob-', 'brush_', 'material_'):
        text = text.removeprefix(prefix)
    return text if text in load_brushes() else _names_by_guid().get(text.lower())


def _read(name):
    return (DATA / 'shaders' / name).read_text('utf8')


def _symbols(name, count):
    return vector([symbol(name, i) for i in range(count)])


def _uniforms(brush, baked=False):
    seconds = symbol('time')
    values = {
        'u_time': vector([make('mul', seconds, const(scale)) for scale in (0.05, 1, 2, 3)]),
        'u_DraftingVisibility01': scalar(1),
        'u_ambient_light_color': vector([ZERO] * 4),
        'u_SceneLight_0_color': vector([ONE] * 4),
        'u_SceneLight_1_color': vector([ONE] * 4),
        'gl_Position': vector([ZERO] * 4),
        'gl_PointSize': scalar(0),
        'cameraPosition': vector([ZERO] * 3),
        'ob_camera_position': _symbols('camera_position', 3),
        'ob_camera_up': _symbols('camera_up', 3),
    }
    for name in ('modelMatrix', 'viewMatrix', 'modelViewMatrix', 'projectionMatrix', 'normalMatrix',
                 'u_SceneLight_0_matrix', 'u_SceneLight_1_matrix'):
        values[name] = matrix('identity')
    for name, value in brush['uniforms'].items():
        if isinstance(value, bool):
            values[name] = Value('bool', [const(value)])
        else:
            values[name] = vector(value if isinstance(value, list) else [value])
    # These replace the brushes' own values
    values['u_isTiltInput'] = Value('bool', [const(not baked)])
    values['u_isNewTiltExporter'] = Value('bool', [const(baked)])
    values['u_A2CEnabled'] = scalar(0)  # Softens edges with multisampling, which Blender doesn't have
    for name in brush['textures']:
        values[name] = Value('sampler2D', None, name)
    return values


def _attributes(name, baked=False):
    # The shaders count V from the top of the texture and Blender counts from the bottom
    u, v = symbol('uv', 0), make('sub', ONE, symbol('uv', 1))
    if baked or name == 'LeakyPen':
        second = vector([symbol('uv1', 0), make('sub', ONE, symbol('uv1', 1)), ZERO, ZERO])
    else:
        second = vector([*(symbol('texcoord1', i) for i in range(3)), const(-_AGE)])
    # Blender keeps colors as linear values
    color = vector([*(make('to_srgb', symbol('color', i)) for i in range(3)), symbol('color', 3)])
    return {
        'a_position': vector([*_symbols('position', 3).parts, ONE]),
        'position': _symbols('position', 3),
        'a_normal': _symbols('normal', 3),
        'a_tangent': vector([ONE, ZERO, ZERO, ONE]),
        'a_color': color,
        'color': color,
        'a_texcoord0': vector([u, v, ZERO if baked else symbol('texcoord0', 2), const(-_AGE)]),
        'a_texcoord1': second,
        'gl_VertexID': Value('int', [symbol('vertex')]),
    }


def _fit(shader, values):
    """Shortens attributes and settings to the sizes a shader declares them with."""
    sizes = {'float': 1, 'vec2': 2, 'vec3': 3, 'vec4': 4}
    for _, (_, type_, items) in shader.declarations:
        for name, _ in items:
            value = values.get(name)
            if value is not None and value.parts is not None and type_ in sizes and value.type not in ('bool', 'int'):
                parts = (value.parts + [ZERO] * 4)[:sizes[type_]]
                values[name] = Value(type_, parts)
    return values


class _Lights:
    """Replaces the shaders' lighting functions, noting the surface they were given."""

    def __init__(self):
        self.surface = None
        nothing = lambda *args: vector([ZERO] * 3)
        self.builtins = {
            'SurfaceShaderSpecularGloss': lambda n, light, eye, color, albedo, spec, gloss: self.lit(n, albedo, spec, gloss),
            'SurfaceShaderInternal': lambda n, light, eye, color, albedo, spec, rough:
                self.lit(n, albedo, spec, scalar(make('sub', ONE, rough.parts[0]))),
            'LambertShader': lambda n, light, color, albedo: self.lit(n, albedo, vector([ZERO] * 3), scalar(0)),
            'Lit': self.lit,
            'ShShaderWithSpec': nothing,
            'ShShader': nothing,
            'IndirectSpecularApprox': nothing,
            'PerturbNormal': lambda *args: _symbols('bump_normal', 3),
            'ApplyFog': lambda color, *args: color,
            'encodeHdr': lambda color: vector([*color.parts, ONE]),
            'cross': self.cross,
            'dFdx': lambda x: self.change(x, 'x'),
            'dFdy': lambda x: self.change(x, 'y'),
        }

    def lit(self, normal, albedo, specular, gloss):
        surface = (normal.parts, albedo.parts, specular.parts, gloss.parts[0])
        if self.surface not in (None, surface):
            raise ValueError("Lit more than once")
        self.surface = surface
        return _symbols('lit', 3)

    # The shaders get flat, faceted normals from how the position changes across the screen

    @staticmethod
    def change(x, axis):
        source = {part.args[0] for part in x.parts if part.op == 'input'}
        return _symbols(f'change_{axis}_of_{source.pop()}', len(x.parts)) if len(source) == 1 else vector([ZERO] * len(x.parts))

    @staticmethod
    def cross(a, b):
        names = [v.parts[0].args[0] if v.parts[0].op == 'input' else '' for v in (a, b)]
        if all(name.startswith('change_') for name in names):
            axis, source = names[0][7], names[0].partition('_of_')[2]
            face = _symbols(f'face_{source}', 3)
            return face if axis == 'x' else vector([make('mul', part, const(-1)) for part in face.parts])
        x, y = a.parts, b.parts
        return vector([make('sub', make('mul', x[i], y[j]), make('mul', x[j], y[i])) for i, j in ((1, 2), (2, 0), (0, 1))])


def is_particle(name) -> bool:
    """Whether a brush keeps the center of each particle in the place of normals."""
    return 'recreateCorner' in _read(load_brushes()[name]['vertex'])


@functools.cache
def compile_surface(name) -> Surface:
    """What a brush's material does."""
    brush = load_brushes()[name]
    vertex = Shader(_read(brush['vertex']), 'uniform vec3 ob_camera_position; uniform vec3 ob_camera_up;' + _VERTEX_OVERRIDES)
    values = _fit(vertex, {**_uniforms(brush), **_attributes(name)})
    varyings = vertex.run(values)

    fragment = Shader(_read(brush['fragment']), _BRUSH_FRAGMENT_OVERRIDES.get(name, ''))
    values = _uniforms(brush)
    if name in _V_FROM_TOP:
        values['u_isTiltInput'] = Value('bool', [ZERO])
    values.update({key: value for key, value in varyings.items() if key.startswith('v_')})
    # Take these from the surface being drawn, which has already moved
    values.update({
        'v_position': _symbols('view_position', 3),
        'v_worldPosition': _symbols('view_position', 3),
        'v_worldPos': _symbols('world_position', 3),
        'v_normal': _symbols('view_normal', 3),
        'v_worldNormal': _symbols('view_normal', 3),
        'gl_FrontFacing': Value('bool', [symbol('front')]),
        'f_fog_coord': scalar(0),
    })
    lights = _Lights()
    result = fragment.run(_fit(fragment, values), lights.builtins)
    red_green_blue, alpha = result['fragColor'].parts[:3], result['fragColor'].parts[3]
    groups = {**vertex.groups, **fragment.groups}

    base = specular = [ZERO] * 3
    gloss, normal, emission = ZERO, None, red_green_blue
    if lights.surface is not None:
        parts, albedo, spec, gloss = lights.surface
        amounts, emission = zip(*(split_lit(e, i) for i, e in enumerate(red_green_blue)))
        base = [make('mul', a, m) for a, m in zip(albedo, amounts)]
        specular = [make('mul', a, m) for a, m in zip(spec, amounts)]
        used = inputs(parts)
        normal = 'bump' if 'bump_normal' in used else 'face' if any(n.startswith('face_') for n in used) else 'smooth'

    shown = make('sub', ONE, result[DISCARDED].parts[0])
    if brush['blend'] in ('add', 'alpha'):
        shown = make('mul', shown, alpha)
    opacity = ONE
    if brush['blend'].startswith('add'):
        base = [make('mul', e, shown) for e in base]
        specular = [make('mul', e, shown) for e in specular]
        opacity, shown = shown, ONE
    return Surface(list(base), list(specular), gloss, normal, list(emission), opacity, shown, brush['blend'], groups)


@functools.cache
def compile_motion(name, baked=False) -> list:
    """Where a brush's shader moves its points to, once for each time it's drawn. Empty if it leaves them alone.

    `baked` is for shapes in glTF files from newer versions of Open Brush, which already have some movement applied.
    """
    if baked and name in _BAKED_STILL:
        return []
    brush = load_brushes()[name]
    results = []
    for changes in PASSES.get(name, [{}]):
        shader = Shader(_read(brush['vertex']), 'uniform vec3 ob_camera_position; uniform vec3 ob_camera_up;' + _VERTEX_OVERRIDES)
        values = {**_uniforms(brush, baked), **_attributes(name, baked), **{k: scalar(v) for k, v in changes.items()}}
        values = _fit(shader, values)
        if baked and name in _UNBAKE:
            undo = Shader(f"void main() {{ gl_Position = a_position - vec4(a_normal * a_texcoord1.x * {_UNBAKE[name]}, 0.0); }}", '')
            values['a_position'] = undo.run(dict(values))['gl_Position']
        position = shader.run(values)['gl_Position'].parts[:3]
        results.append(Motion(position, shader.groups))
    still = _symbols('position', 3).parts
    return [] if all(m.position == still for m in results) else results

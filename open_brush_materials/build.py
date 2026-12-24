"""Builds Blender materials and Geometry Nodes for Open Brush's brushes.

    from open_brush_materials.build import apply_brush
    apply_brush(mesh_object, "OilPaint")  # Or a brush's GUID

The mesh needs the attributes listed in the README.
"""

import bpy

from . import brushes
from .brushes import DATA, SHELLS, compile_motion, compile_surface, find_brush, load_brushes
from .expr import ONE, ZERO, const, make
from .nodes import NodeWriter

COLOR, UV = "Col", "UVMap"
_MARK = 'open_brush'
_SHELL = "open_brush_shell"
_MAX_GLOW = 10  # Open Brush goes into the thousands, but that would light up everything nearby in Cycles


def _load_image(file):
    name = f"OpenBrush {file}"
    image = bpy.data.images.get(name)
    if image is None:
        image = bpy.data.images.load(str(DATA / 'textures' / file), check_existing=False)
        image.name = name
        # Open Brush works with textures' values as they are
        image.colorspace_settings.name = 'Non-Color'
        image.alpha_mode = 'CHANNEL_PACKED'
        image.pack()
    return image


def _time_group():
    """A node group giving the current time in seconds, for materials."""
    name = "Open Brush Time"
    group = bpy.data.node_groups.get(name)
    if group is not None:
        return group
    group = bpy.data.node_groups.new(name, 'ShaderNodeTree')
    group.interface.new_socket("Seconds", in_out='OUTPUT', socket_type='NodeSocketFloat')
    value = group.nodes.new('ShaderNodeValue')
    group.links.new(value.outputs[0], group.nodes.new('NodeGroupOutput').inputs[0])
    driver = value.outputs[0].driver_add('default_value').driver
    fps = driver.variables.new()
    fps.name, fps.type = "fps", 'CONTEXT_PROP'
    fps.targets[0].context_property = 'ACTIVE_SCENE'
    fps.targets[0].data_path = "render.fps"
    driver.expression = "frame / fps"
    return group


# Where a material gets its values from. The shaders use Y as up, and Z towards the viewer.

def _split(w, socket):
    node = w.new('ShaderNodeSeparateXYZ')
    w.tree.links.new(socket, node.inputs[0])
    return node.outputs


def _negative(w, socket, factor=-1):
    node = w.new('ShaderNodeMath', operation='MULTIPLY')
    w.tree.links.new(socket, node.inputs[0])
    w.connect(factor, node.inputs[1])
    return node.outputs[0]


def _y_up(w, socket):
    x, y, z = _split(w, socket)
    return [x, z, _negative(w, y)]


def _geometry(w):
    return next((n for n in w.tree.nodes if n.bl_idname == 'ShaderNodeNewGeometry'), None) or w.new('ShaderNodeNewGeometry')


def _to_view(w, socket, kind):
    node = w.new('ShaderNodeVectorTransform', vector_type=kind, convert_from='WORLD', convert_to='CAMERA')
    w.tree.links.new(socket, node.inputs[0])
    x, y, z = _split(w, node.outputs[0])
    return [x, y, _negative(w, z)]


def _view_normal(w):
    # Blender turns normals towards the viewer, but the shaders expect to do that themselves
    geometry = _geometry(w)
    side = w.new('ShaderNodeMath', operation='MULTIPLY_ADD')
    w.tree.links.new(geometry.outputs['Backfacing'], side.inputs[0])
    side.inputs[1].default_value, side.inputs[2].default_value = -2, 1
    return [_negative(w, part, side.outputs[0]) for part in _to_view(w, geometry.outputs['Normal'], 'NORMAL')]


def _front(w):
    node = w.new('ShaderNodeMath', operation='SUBTRACT')
    node.inputs[0].default_value = 1
    w.tree.links.new(_geometry(w).outputs['Backfacing'], node.inputs[1])
    return [node.outputs[0]]


def _color(w):
    node = w.new('ShaderNodeVertexColor', layer_name=COLOR)
    split = w.new('ShaderNodeSeparateColor')
    w.tree.links.new(node.outputs['Color'], split.inputs[0])
    return [*split.outputs, node.outputs['Alpha']]


def _shader_attribute(name):
    return lambda w: w.new('ShaderNodeAttribute', attribute_name=name).outputs['Vector']


def _time(w):
    node = w.new('ShaderNodeGroup')
    node.node_tree = _time_group()
    return [node.outputs[0]]


_MATERIAL_SOURCES = {
    'color': _color,
    'uv': lambda w: _split(w, w.new('ShaderNodeUVMap', uv_map=UV).outputs[0]),
    'uv1': lambda w: _split(w, _shader_attribute("texcoord1")(w)),
    'texcoord0': lambda w: _split(w, _shader_attribute("texcoord0")(w)),
    'texcoord1': lambda w: _y_up(w, _shader_attribute("texcoord1")(w)),
    'time': _time,
    'front': _front,
    'position': lambda w: _y_up(w, _geometry(w).outputs['Position']),
    'world_position': lambda w: _y_up(w, _geometry(w).outputs['Position']),
    'view_position': lambda w: _to_view(w, _geometry(w).outputs['Position'], 'POINT'),
    'view_normal': _view_normal,
    'face_view_position': lambda w: _to_view(w, _geometry(w).outputs['True Normal'], 'NORMAL'),
    'face_world_position': lambda w: _y_up(w, _geometry(w).outputs['True Normal']),
}


def _linear(channels, opacity=ONE):
    """Turns display colors into the linear light Blender uses."""
    return [make('to_linear', make('mul', make('min', make('max', x, ZERO), ONE), opacity)) for x in channels]


def _glowing(channels, opacity):
    """The same, but keeping anything over 1 as extra brightness for the glow."""
    brightest = make('max', make('max', make('max', *channels[:2]), channels[2]), ONE)
    # Dim all the channels together, or bright colors would glow white
    scale = make('div', make('min', brightest, const(_MAX_GLOW)), brightest)
    result = []
    for x, shown in zip(channels, _linear(channels, opacity)):
        extra = make('sub', make('max', make('mul', x, scale), ONE), ONE)
        result.append(make('mul', shown, make('add', make('mul', extra, make('min', opacity, ONE)), ONE)))
    return result


def _surface_shader(w, surface):
    """A Principled BSDF, or just emission for brushes that ignore lights."""
    emission = _glowing(surface.emission, surface.opacity)
    if surface.normal is None:
        node = w.new('ShaderNodeEmission', 30)
        w.connect(w.combine(*emission, 'ShaderNodeCombineColor'), node.inputs['Color'])
        return node
    node = w.new('ShaderNodeBsdfPrincipled', 30)
    w.connect(w.combine(*_linear(surface.base), 'ShaderNodeCombineColor'), node.inputs['Base Color'])
    if emission != [ZERO] * 3:
        w.connect(w.combine(*emission, 'ShaderNodeCombineColor'), node.inputs['Emission Color'])
        node.inputs['Emission Strength'].default_value = 1
    w.connect(make('sub', ONE, surface.gloss), node.inputs['Roughness'])
    specular = _linear(surface.specular)
    strongest = make('min', make('max', make('max', specular[0], specular[1]), specular[2]), const(0.9))
    if strongest is ZERO:
        node.inputs['Specular IOR Level'].default_value = 0
    else:
        # The index of refraction that reflects this much light head on
        root = make('sqrt', strongest)
        w.connect(make('div', make('add', ONE, root), make('sub', ONE, root)), node.inputs['IOR'])
        tint = [make('div', part, strongest) for part in specular]
        w.connect(w.combine(*tint, 'ShaderNodeCombineColor'), node.inputs['Specular Tint'])
    if surface.normal == 'bump' and 'u_BumpMap' in w.textures:
        image, wrap, _ = w.textures['u_BumpMap']
        texture = w.new('ShaderNodeTexImage', 28, image=image, extension='EXTEND' if wrap == 'clamp' else 'REPEAT')
        w.tree.links.new(w.new('ShaderNodeUVMap', 27, uv_map=UV).outputs[0], texture.inputs[0])
        bump = w.new('ShaderNodeNormalMap', 29, uv_map=UV)
        w.tree.links.new(texture.outputs['Color'], bump.inputs['Color'])
        w.tree.links.new(bump.outputs[0], node.inputs['Normal'])
    elif surface.normal == 'face':
        w.tree.links.new(_geometry(w).outputs['True Normal'], node.inputs['Normal'])
    return node


def get_material(name_or_guid):
    """Creates a brush's material, or finds it if this file has it already. None if the brush is unknown."""
    name = find_brush(name_or_guid)
    if name is None:
        return None
    for material in bpy.data.materials:
        if material.get(_MARK) == name and material.library is None:
            return material
    brush, surface = load_brushes()[name], compile_surface(name)
    material = bpy.data.materials.new(f"OpenBrush_{name}")
    material[_MARK] = name
    material.use_nodes = True
    tree = material.node_tree
    tree.nodes.clear()
    textures = {key: (_load_image(t['file']), t['wrap'], t['filter'] == 'point') for key, t in brush['textures'].items()}
    w = NodeWriter(tree, _MATERIAL_SOURCES, surface.groups, textures)
    shader = _surface_shader(w, surface).outputs[0]
    additive = surface.blend.startswith('add')
    if additive:
        node = w.new('ShaderNodeAddShader', 32)
        tree.links.new(w.new('ShaderNodeBsdfTransparent', 31).outputs[0], node.inputs[0])
        tree.links.new(shader, node.inputs[1])
        shader = node.outputs[0]
    elif name in SHELLS or surface.alpha is not ONE:
        node = w.new('ShaderNodeMixShader', 32)
        tree.links.new(w.new('ShaderNodeBsdfTransparent', 31).outputs[0], node.inputs[1])
        if name in SHELLS:
            shader = _shell_shader(w, shader, node)
        else:
            w.connect(surface.alpha, node.inputs[0])
        tree.links.new(shader, node.inputs[2])
        shader = node.outputs[0]
    tree.links.new(shader, w.new('ShaderNodeOutputMaterial', 33).inputs['Surface'])
    material.surface_render_method = 'BLENDED' if additive else 'DITHERED'
    material.use_backface_culling = not brush['double_sided'] and name not in SHELLS
    material.diffuse_color = (0.8, 0.8, 0.8, 1)
    return material


def _shell_shader(w, colored, visible):
    """Black inside, with a colored shell that only shows its far side."""
    shell = w.new('ShaderNodeAttribute', attribute_name=_SHELL).outputs['Fac']
    black = w.new('ShaderNodeEmission', 30)
    black.inputs['Color'].default_value = (0, 0, 0, 1)
    choice = w.new('ShaderNodeMixShader', 31)
    w.tree.links.new(shell, choice.inputs[0])
    w.tree.links.new(black.outputs[0], choice.inputs[1])
    w.tree.links.new(colored, choice.inputs[2])
    # Hidden where it's the shell and we're looking at its front
    hidden = w.new('ShaderNodeMath', 31, operation='MULTIPLY')
    w.tree.links.new(shell, hidden.inputs[0])
    w.tree.links.new(_front(w)[0], hidden.inputs[1])
    shown = w.new('ShaderNodeMath', 31, operation='SUBTRACT')
    shown.inputs[0].default_value = 1
    w.tree.links.new(hidden.outputs[0], shown.inputs[1])
    w.tree.links.new(shown.outputs[0], visible.inputs[0])
    return choice.outputs[0]


# Where Geometry Nodes get their values from

def _attribute(w, name, type_='FLOAT_VECTOR'):
    node = w.new('GeometryNodeInputNamedAttribute', data_type=type_)
    node.inputs['Name'].default_value = name
    return node


def _normal(w):
    """Particles keep their center in the place of the normal, which the importer stores as normal_data."""
    data = _attribute(w, "normal_data")
    switch = w.new('GeometryNodeSwitch', input_type='VECTOR')
    w.tree.links.new(data.outputs['Exists'], switch.inputs['Switch'])
    w.tree.links.new(w.new('GeometryNodeInputNormal').outputs[0], switch.inputs['False'])
    w.tree.links.new(data.outputs['Attribute'], switch.inputs['True'])
    return _y_up(w, switch.outputs[0])


def _geometry_color(w):
    node = w.new('FunctionNodeSeparateColor')
    w.tree.links.new(_attribute(w, COLOR, 'FLOAT_COLOR').outputs['Attribute'], node.inputs[0])
    return node.outputs


def _camera(w):
    info = next((n for n in w.tree.nodes if n.bl_idname == 'GeometryNodeObjectInfo'), None)
    if info is None:
        info = w.new('GeometryNodeObjectInfo', transform_space='RELATIVE')
        w.tree.links.new(w.new('GeometryNodeInputActiveCamera').outputs[0], info.inputs['Object'])
    return info


def _camera_up(w):
    node = w.new('FunctionNodeRotateVector')
    node.inputs['Vector'].default_value = (0, 1, 0)
    w.tree.links.new(_camera(w).outputs['Rotation'], node.inputs['Rotation'])
    return _y_up(w, node.outputs[0])


_MOTION_SOURCES = {
    'color': _geometry_color,
    'uv': lambda w: _split(w, _attribute(w, UV).outputs['Attribute']),
    'uv1': lambda w: _split(w, _attribute(w, "texcoord1").outputs['Attribute']),
    'texcoord0': lambda w: _split(w, _attribute(w, "texcoord0").outputs['Attribute']),
    'texcoord1': lambda w: _y_up(w, _attribute(w, "texcoord1").outputs['Attribute']),
    'time': lambda w: [w.new('GeometryNodeInputSceneTime').outputs['Seconds']],
    'position': lambda w: _y_up(w, w.new('GeometryNodeInputPosition').outputs[0]),
    'normal': _normal,
    'vertex': lambda w: [w.new('GeometryNodeInputIndex').outputs[0]],
    'camera_position': lambda w: _y_up(w, _camera(w).outputs['Location']),
    'camera_up': _camera_up,
}


def get_motion(name_or_guid, baked=False):
    """Creates the Geometry Nodes that move a brush's points. None if the brush doesn't need any."""
    name = find_brush(name_or_guid)
    if name is None or not (name in SHELLS or compile_motion(name, baked)):
        return None
    label = f"{name} (baked)" if baked and name not in SHELLS else name
    for group in bpy.data.node_groups:
        if group.bl_idname == 'GeometryNodeTree' and group.get('open_brush_motion') == label and group.library is None:
            return group
    group = bpy.data.node_groups.new(f"OpenBrush_{label}", 'GeometryNodeTree')
    group['open_brush_motion'] = label
    group.is_modifier = True
    group.interface.new_socket("Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
    group.interface.new_socket("Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
    start, end = group.nodes.new('NodeGroupInput'), group.nodes.new('NodeGroupOutput')
    start.location, end.location = (0, 300), (7200, 300)
    if name in SHELLS:
        results = [start.outputs[0], _add_shell(group, start.outputs[0], SHELLS[name])]
    else:
        results = []
        motions = compile_motion(name, baked)
        w = NodeWriter(group, _MOTION_SOURCES, motions[0].groups)
        for motion in motions:
            x, y, z = motion.position
            move = w.new('GeometryNodeSetPosition', 35)
            group.links.new(start.outputs[0], move.inputs['Geometry'])
            w.connect(w.combine(x, make('mul', z, const(-1)), y), move.inputs['Position'])
            results.append(move.outputs[0])
    if len(results) > 1:
        join = group.nodes.new('GeometryNodeJoinGeometry')
        join.location = (6800, 300)
        for result in reversed(results):
            group.links.new(result, join.inputs[0])
        results = join.outputs
    group.links.new(results[0], end.inputs[0])
    return group


def _add_shell(group, geometry, size):
    mark = group.nodes.new('GeometryNodeStoreNamedAttribute')
    mark.inputs['Name'].default_value = _SHELL
    mark.inputs['Value'].default_value = 1
    scale = group.nodes.new('ShaderNodeVectorMath')
    scale.operation = 'SCALE'
    scale.inputs['Scale'].default_value = size
    move = group.nodes.new('GeometryNodeSetPosition')
    group.links.new(group.nodes.new('GeometryNodeInputNormal').outputs[0], scale.inputs[0])
    group.links.new(geometry, mark.inputs['Geometry'])
    group.links.new(mark.outputs[0], move.inputs['Geometry'])
    group.links.new(scale.outputs[0], move.inputs['Offset'])
    return move.outputs[0]


def apply_brush(ob, name_or_guid, baked=False) -> bool:
    """Gives a mesh object a brush's material, and its movement if it has any. False if the brush is unknown.

    `baked` is for shapes in glTF files from newer versions of Open Brush, which already have some movement applied.
    """
    material = get_material(name_or_guid)
    if material is None:
        return False
    ob.data.materials.clear()
    ob.data.materials.append(material)
    motion = get_motion(name_or_guid, baked)
    for modifier in [m for m in ob.modifiers if m.type == 'NODES' and m.node_group and m.node_group.get('open_brush_motion')]:
        ob.modifiers.remove(modifier)
    if motion is not None:
        ob.modifiers.new("Open Brush", 'NODES').node_group = motion
    return True

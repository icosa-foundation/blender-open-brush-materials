"""Writes expressions as Blender nodes. The same nodes work in materials and Geometry Nodes."""

import bpy

from .expr import ONE, const, make, symbol, walk

_MATH = {
    'add': 'ADD', 'sub': 'SUBTRACT', 'mul': 'MULTIPLY', 'div': 'DIVIDE', 'pow': 'POWER', 'min': 'MINIMUM', 'max': 'MAXIMUM',
    'mod': 'FLOORED_MODULO', 'lt': 'LESS_THAN', 'gt': 'GREATER_THAN', 'eq': 'COMPARE', 'floor': 'FLOOR', 'ceil': 'CEIL',
    'trunc': 'TRUNC', 'fract': 'FRACT', 'sqrt': 'SQRT', 'sin': 'SINE', 'cos': 'COSINE', 'exp': 'EXPONENT',
    'log2': 'LOGARITHM', 'abs': 'ABSOLUTE', 'sign': 'SIGN',
}


def _color_curve(name):
    x = symbol('arg', 0)
    if name == 'to_linear':
        curve = make('pow', make('div', make('add', x, const(0.055)), const(1.055)), const(2.4))
        return make('select', make('gt', x, const(0.04045)), curve, make('div', x, const(12.92)))
    curve = make('sub', make('mul', make('pow', x, const(1 / 2.4)), const(1.055)), const(0.055))
    return make('select', make('gt', x, const(0.0031308)), curve, make('mul', x, const(12.92)))


class NodeWriter:
    """Adds nodes to a tree. `sources` maps input names to functions that return a list of sockets."""

    def __init__(self, tree, sources, groups=None, textures=None, label=""):
        self.tree, self.sources = tree, sources
        self.groups, self.textures, self.label = groups or {}, textures or {}, label
        self._known, self._inputs, self._images, self._depth = {}, {}, {}, {}
        self._rows = {}

    def new(self, type_, depth=0, **settings):
        node = self.tree.nodes.new(type_)
        for name, value in settings.items():
            setattr(node, name, value)
        row = self._rows.get(depth, 0)
        self._rows[depth] = row + 1
        node.location = (depth * 180, -row * 170)
        node.hide = type_ in ('ShaderNodeMath', 'ShaderNodeMix')
        return node

    def connect(self, value, socket):
        """Links or sets an input. The value can be an expression, an output socket or a plain value."""
        if hasattr(value, 'op'):
            value = self.write(value)
        if isinstance(value, bpy.types.NodeSocket):
            self.tree.links.new(value, socket)
        else:
            socket.default_value = value

    def combine(self, x, y, z, type_='ShaderNodeCombineXYZ'):
        parts = [self.write(part) for part in (x, y, z)]
        if not any(isinstance(part, bpy.types.NodeSocket) for part in parts):
            return (*parts, 1.0) if type_ == 'ShaderNodeCombineColor' else tuple(parts)
        node = self.new(type_, self._after(x, y, z))
        for part, socket in zip(parts, node.inputs):
            self.connect(part, socket)
        return node.outputs[0]

    def _after(self, *exprs):
        return max((self._depth.get(e, 0) for e in exprs), default=0) + 1

    def write(self, root):
        """Returns the socket that carries an expression's value, or a number if it's constant."""
        for e in walk([root]):
            if e not in self._known:
                self._depth[e] = 0 if e.op in ('const', 'input') else self._after(*e.children())
                self._known[e] = self._write_one(e)
        return self._known[root]

    def _write_one(self, e):
        if e.op == 'const':
            return max(-3.4e38, min(3.4e38, e.value))
        if e.op == 'input':
            name, index = e.args
            if name not in self._inputs:
                self._inputs[name] = self.sources[name](self)
            return self._inputs[name][index]
        depth = self._depth[e]
        if e.op == 'texture':
            return self._texture(e, depth)
        if e.op in ('call', 'to_linear', 'to_srgb'):
            name, args = (e.args[0], e.args[1:]) if e.op == 'call' else (e.op, e.args)
            node = self.new(f"{self.tree.bl_idname.removesuffix('Tree')}Group", depth)
            node.node_tree = self._group(name, len(args))
            node.hide = True
        elif e.op == 'select':
            node = self.new('ShaderNodeMix', depth, data_type='FLOAT')
            for arg, index in zip(e.args, (0, 3, 2)):
                self.connect(arg, node.inputs[index])
            return node.outputs[0]
        else:
            args = e.args
            node = self.new('ShaderNodeMath', depth, operation=_MATH[e.op])
            if e.op == 'eq':
                node.inputs[2].default_value = 1e-5
            elif e.op == 'log2':
                node.inputs[1].default_value = 2
        for arg, socket in zip(args, node.inputs):
            self.connect(arg, socket)
        return node.outputs[0]

    def _texture(self, e, depth):
        name, channel, u, v = e.args
        if name not in self.textures:
            return 1.0  # Like the plain white texture the shaders fall back on
        key = (name, u, v)
        if key not in self._images:
            image, wrap, closest = self.textures[name]
            node = self.new('ShaderNodeTexImage', depth, image=image, extension='EXTEND' if wrap == 'clamp' else 'REPEAT',
                            interpolation='Closest' if closest else 'Linear', label=name.removeprefix('u_'))
            self.connect(self.combine(u, make('sub', ONE, v), const(0)), node.inputs['Vector'])
            split = self.new('ShaderNodeSeparateColor', depth)
            self.tree.links.new(node.outputs['Color'], split.inputs[0])
            self._images[key] = [*split.outputs[:3], node.outputs['Alpha']]
        return self._images[key][channel]

    def _group(self, name, count):
        kind = self.tree.bl_idname
        full_name = f"Open Brush {name}"
        for group in bpy.data.node_groups:
            if group.name.startswith(full_name) and group.bl_idname == kind and group.get('open_brush') == name:
                return group
        group = bpy.data.node_groups.new(full_name, kind)
        group['open_brush'] = name
        for i in range(count):
            group.interface.new_socket(f"Value {i + 1}" if count > 1 else "Value", in_out='INPUT', socket_type='NodeSocketFloat')
        group.interface.new_socket("Result", in_out='OUTPUT', socket_type='NodeSocketFloat')
        result = self.groups[name][1] if name in self.groups else _color_curve(name)
        writer = NodeWriter(group, {'arg': lambda w: list(w.new('NodeGroupInput').outputs)}, self.groups)
        value = writer.write(result)
        writer.connect(value, writer.new('NodeGroupOutput', max(writer._depth.values()) + 1).inputs[0])
        return group

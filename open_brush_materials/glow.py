"""Makes glowing brushes spread their light, like the bloom effect Open Brush draws over everything."""

import bpy

_MARK = 'open_brush_glow'

# Chosen by comparing glowing brushes with Open Brush's bloom
_SETTINGS = {'Highlights Threshold': 1, 'Strength': 0.14, 'Size': 0.2}


def _compositor(scene):
    """The scene's compositing nodes, which are created if there aren't any, and the socket for the final image."""
    if not hasattr(scene, 'compositing_node_group'):  # Before Blender 5.0
        scene.use_nodes = True
        tree, kind = scene.node_tree, 'CompositorNodeComposite'
    else:
        tree, kind = scene.compositing_node_group, 'NodeGroupOutput'
        if tree is None:
            tree = scene.compositing_node_group = bpy.data.node_groups.new("Compositing", 'CompositorNodeTree')
        if not any(i.item_type == 'SOCKET' and i.in_out == 'OUTPUT' for i in tree.interface.items_tree):
            tree.interface.new_socket("Image", in_out='OUTPUT', socket_type='NodeSocketColor')
    outputs = [n for n in tree.nodes if n.bl_idname == kind]
    output = next((n for n in outputs if n.is_active_output), None) if kind == 'NodeGroupOutput' else next(iter(outputs), None)
    if output is None:
        output = tree.nodes.new(kind)
        output.location = (600, 0)
    return tree, output.inputs[0]


def add_glow(scene) -> bool:
    """Adds a Glare node to the end of a scene's compositing. False if it's already there."""
    tree, final = _compositor(scene)
    scene.render.use_compositing = True
    if any(node.get(_MARK) for node in tree.nodes):
        return False
    if final.is_linked:
        source = final.links[0].from_socket
    else:
        layers = next((n for n in tree.nodes if n.bl_idname == 'CompositorNodeRLayers'), None)
        if layers is None:
            layers = tree.nodes.new('CompositorNodeRLayers')
            layers.scene = scene
        source = layers.outputs['Image']
    glare = tree.nodes.new('CompositorNodeGlare')
    glare[_MARK] = True
    glare.label = "Open Brush Glow"
    glare.location = (final.node.location.x - 220, final.node.location.y)
    if hasattr(glare, 'glare_type'):  # Before Blender 5.0
        glare.glare_type, glare.quality = 'BLOOM', 'HIGH'
    else:
        glare.inputs['Type'].default_value, glare.inputs['Quality'].default_value = 'Bloom', 'High'
    for socket in glare.inputs:
        if socket.identifier in _SETTINGS:
            socket.default_value = _SETTINGS[socket.identifier]
    tree.links.new(source, glare.inputs['Image'])
    tree.links.new(glare.outputs['Image'], final)
    return True

"""Run with: blender -b --factory-startup --python-exit-code 1 -P tests/test_build.py"""

import sys
import tempfile
import unittest
from pathlib import Path

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.dont_write_bytecode = True

from open_brush_materials import brushes, build
from open_brush_materials.expr import srgb_to_linear


def square(color=(1, 1, 1, 1)):
    """A 2 m square facing up, with the attributes brushes use."""
    mesh = bpy.data.meshes.new("Square")
    corners = [(-1, -1, 0), (1, -1, 0), (-1, 1, 0), (1, 1, 0)]
    mesh.from_pydata(corners, [], [(0, 1, 3, 2)])
    colors = mesh.color_attributes.new(name="Col", type='FLOAT_COLOR', domain='POINT')
    uvs = mesh.uv_layers.new(name="UVMap")
    for i in range(4):
        colors.data[i].color = color
    for loop in mesh.loops:
        x, y, _ = corners[loop.vertex_index]
        uvs.data[loop.index].uv = ((x + 1) / 2, (y + 1) / 2)
    for name in ("texcoord0", "texcoord1", "normal_data"):
        mesh.attributes.new(name, 'FLOAT_VECTOR', 'POINT')
    ob = bpy.data.objects.new("Square", mesh)
    bpy.context.collection.objects.link(ob)
    return ob


class BuildTest(unittest.TestCase):
    def setUp(self):
        for ob in list(bpy.data.objects):
            bpy.data.objects.remove(ob)
        camera = bpy.data.objects.new("Camera", bpy.data.cameras.new("Camera"))
        camera.location.z = 5
        bpy.context.collection.objects.link(camera)
        bpy.context.scene.camera = camera

    def test_every_brush(self):
        for name in brushes.load_brushes():
            with self.subTest(name):
                material = build.get_material(name)
                self.assertIs(build.get_material(name), material)
                trees = [material.node_tree]
                if motion := build.get_motion(name):
                    self.assertIs(build.get_motion(name), motion)
                    trees.append(motion)
                for tree in trees:
                    self.assertTrue(all(link.is_valid for link in tree.links))

    def test_apply(self):
        ob = square()
        for _ in range(2):
            self.assertTrue(build.apply_brush(ob, "Electricity"))
            self.assertEqual((len(ob.data.materials), len(ob.modifiers)), (1, 1))
        # It's drawn three times
        self.assertEqual(len(ob.evaluated_get(bpy.context.evaluated_depsgraph_get()).data.vertices), 12)
        self.assertTrue(build.apply_brush(ob, "OilPaint"))
        self.assertEqual((ob.data.materials[0].name, len(ob.modifiers)), ("OpenBrush_OilPaint", 0))
        self.assertFalse(build.apply_brush(ob, "Nonsense"))

    def test_color(self):
        """An unlit brush shows exactly the color that was painted."""
        painted = (0.2, 0.5, 0.8)
        self.assertTrue(build.apply_brush(square((*map(srgb_to_linear, painted), 1)), "UnlitHull"))
        scene = bpy.context.scene
        scene.render.engine = 'CYCLES'
        scene.cycles.samples = 1
        scene.cycles.use_denoising = False
        scene.render.resolution_x = scene.render.resolution_y = 8
        scene.view_settings.view_transform = 'Standard'
        with tempfile.TemporaryDirectory() as folder:
            scene.render.filepath = str(Path(folder) / "color.png")
            bpy.ops.render.render(write_still=True)
            image = bpy.data.images.load(scene.render.filepath)
            pixel = image.pixels[4 * 36:4 * 36 + 3]
            bpy.data.images.remove(image)
        for actual, expected in zip(pixel, painted):
            self.assertAlmostEqual(actual, expected, delta=0.01)


if __name__ == "__main__":
    result = unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.loadTestsFromTestCase(BuildTest))
    if not result.wasSuccessful():
        raise SystemExit(1)

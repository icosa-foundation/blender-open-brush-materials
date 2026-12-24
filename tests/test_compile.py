"""Compiles every brush's shaders. Doesn't need Blender: python tests/test_compile.py"""

import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.dont_write_bytecode = True

from open_brush_materials import brushes, expr
from open_brush_materials.glsl import Shader, scalar


def number(op, args):
    """Stand-ins for a stroke's values and textures."""
    if op == 'input':
        return {'time': 2.0, 'vertex': 5.0}.get(args[0], 0.3 + 0.1 * args[1])
    return 0.5


class CompileTest(unittest.TestCase):
    def test_every_brush(self):
        self.assertGreater(len(brushes.load_brushes()), 100)
        for name in brushes.load_brushes():
            with self.subTest(name):
                s = brushes.compile_surface(name)
                roots = [*s.base, *s.specular, s.gloss, *s.emission, s.opacity, s.alpha]
                for motion in brushes.compile_motion(name) + brushes.compile_motion(name, baked=True):
                    roots += motion.position
                for value in expr.evaluate(roots, number):
                    self.assertTrue(math.isfinite(value))

    def test_textures_exist(self):
        for name, brush in brushes.load_brushes().items():
            for texture in brush['textures'].values():
                self.assertTrue((brushes.DATA / 'textures' / texture['file']).exists(), (name, texture['file']))

    def test_find_brush(self):
        for name in ("OilPaint", "brush_OilPaint", "ob-OilPaint", "f72ec0e7-a844-4e38-82e3-140c44772699",
                     "material_F72EC0E7-A844-4E38-82E3-140C44772699"):
            self.assertEqual(brushes.find_brush(name), "OilPaint")
        self.assertIsNone(brushes.find_brush("Nonsense"))

    def test_moving_brushes(self):
        self.assertEqual(brushes.compile_motion("OilPaint"), [])
        self.assertEqual(len(brushes.compile_motion("Electricity")), 3)
        for name in ("Embers", "Snow", "Bubbles", "WaveformParticles"):
            self.assertEqual(len(brushes.compile_motion(name)), 1)

    def test_baked_shapes_are_not_moved_twice(self):
        """At the time newer glTF files are baked, brushes should stay where they are."""
        self.assertEqual(brushes.compile_motion("Sparks", baked=True), [])
        for name, seconds in (("Disco", 0), ("KeijiroTube", 1)):
            motion, = brushes.compile_motion(name, baked=True)
            def values(op, args):
                # Halfway across, as Open Brush counts V from the other side when baking
                return {'time': seconds, 'uv': 0.5}.get(args[0], number(op, args))
            for i, value in enumerate(expr.evaluate(motion.position, values)):
                self.assertAlmostEqual(value, 0.3 + 0.1 * i, places=5)

    def test_glsl(self):
        shader = Shader("""
            out vec4 fragColor;
            uniform float x;
            float twice(float v) { if (v < 0.0) return 0.0; return v * 2.0; }
            void main() {
                vec3 total = vec3(0.0);
                for (int i = 0; i < 3; i++) { total.xy += vec2(x, 1.0); }
                total.z = mod(-x, 1.0);
                fragColor = vec4(total.yxz, twice(x) + twice(-x));
            }""", "")
        result = shader.run({'x': scalar(expr.symbol('x'))})['fragColor'].parts
        for value, expected in zip(expr.evaluate(result, lambda op, args: 0.25), (3, 0.75, 0.75, 0.5)):
            self.assertAlmostEqual(value, expected)


if __name__ == "__main__":
    unittest.main()

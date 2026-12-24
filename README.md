# Open Brush Materials for Blender

[Open Brush](https://openbrush.app/)'s brushes as Blender materials, for Eevee and Cycles.

Brushes in Open Brush are shaders: some change how a stroke is colored and lit, and some also move its points
around. This turns those shaders into ordinary Blender nodes. What happens to each pixel becomes a material, and
what happens to each point becomes a Geometry Nodes modifier. Both can be edited like any others.

The shaders come from [three-icosa](https://github.com/icosa-foundation/three-icosa), which has them as GLSL.
There are 105 brushes.

This is a Python package for other add-ons to include, not an add-on.
[blender-tilt-importer](https://github.com/icosa-foundation/blender-tilt-importer) uses it for `.tilt` and glTF files.

## Use

Needs Blender 4.5 or later.

```python
from open_brush_materials.build import apply_brush

apply_brush(mesh_object, "OilPaint")  # Or the brush's GUID
```

It returns `False` if it doesn't know the brush. `get_material` and `get_motion` give you the material and the
node group without applying them.

Newer versions of Open Brush apply some of the brushes' movement to the shapes in glTF files. Use `baked=True` for
those, with `TEXCOORD_1` in `texcoord1`.

Meshes need these attributes. Anything that isn't there counts as zero.

| Attribute | Contents |
|---|---|
| `Col` | Stroke color and opacity, as a linear color attribute |
| `UVMap` | Texture coordinates |
| `texcoord0`, `texcoord1` | Other values the brush gives its shader in Open Brush |
| `normal_data` | The same, for brushes that keep something else in place of normals, like particles' centers |

Positions, distances and directions in them are in meters, with Blender's axes. This is how
blender-tilt-importer makes its meshes.

## What to expect

- **Set the view transform to Standard** (Render Properties > Color Management). Open Brush's colors look
  washed out in Blender's default, AgX.
- Blender doesn't spread light from bright things by itself. `open_brush_materials.glow.add_glow(scene)` adds a
  Glare node to the scene's compositing that looks like Open Brush's bloom. To see it in the viewport, turn on
  Compositor in the viewport's shading options.
- Particles turn to face the scene's camera. They look wrong from other angles, including in the viewport
  unless you look through the camera.
- Animated brushes follow the timeline. Ones that react to sound move as they do when it's quiet.
- In Cycles, raise Light Paths > Transparent if see-through strokes turn black where many overlap.

These differ from Open Brush:

- Overlapping see-through strokes blend in linear light, so they add up a little differently.
- Brightness is limited to 10 times white, so the brightest brushes glow less than in Open Brush.
- Toon has no outline.
- Strokes don't play back how they were painted, and particles have already spread out.
- Lacewing and Marbled Rainbow are missing a texture that three-icosa doesn't have.

## Development

| File | What it does |
|---|---|
| `glsl.py` | Reads a shader and works out what it calculates |
| `expr.py` | Holds those calculations, and simplifies them |
| `brushes.py` | Runs each brush's shaders, with stand-ins for lighting and the camera |
| `nodes.py`, `build.py` | Make the nodes in Blender |
| `glow.py` | Sets up the compositor |
| `data/` | Shaders, textures and settings copied from three-icosa |

To update `data/`, with a copy of three-icosa next to this repo:

```
node tools/update_from_three_icosa.mjs
```

Run the tests with:

```
python tests/test_compile.py
blender -b --factory-startup --python-exit-code 1 -P tests/test_build.py
```

## License

Apache 2.0, like three-icosa.

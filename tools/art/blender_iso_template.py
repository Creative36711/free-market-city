"""
FreeMarket City · Blender 5.3 Isometric 2:1 Template Setup (Phase 0 Tooling).

Run headless or from Blender Scripting workspace:
  blender --background --python tools/art/blender_iso_template.py -- --tiles 4

Configures:
- Strict 2:1 dimetric Orthographic camera (Rotation X=60deg, Y=0deg, Z=45deg)
- Exact pixel scale matching 128x64 px per 1.0x1.0 Blender grid tile
- NW warm key sunlight + soft cool fill + Film -> Transparent RGBA PNG output
- Cycles CUDA device setup (GTX 1050 Ti) with CPU OpenImageDenoise
"""

from __future__ import annotations

import argparse
import math
import sys


def parse_args() -> argparse.Namespace:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    parser = argparse.ArgumentParser(description="Setup FMC 2:1 isometric Blender scene")
    parser.add_argument("--tiles", type=int, default=4, help="Base square footprint in tiles (e.g. 4 for 4x4 building)")
    parser.add_argument("--tile-px-width", type=int, default=128, help="Isometric tile pixel width (default 128 -> 128x64)")
    parser.add_argument("--margin-tiles", type=float, default=1.5, help="Padding around footprint for roof height")
    parser.add_argument("--samples", type=int, default=64, help="Cycles samples (64 fast preview, 128 final)")
    parser.add_argument("--save-blend", type=str, default="", help="Optional output .blend path")
    return parser.parse_args(argv)


def setup_scene(args: argparse.Namespace) -> None:
    import bpy  # type: ignore

    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene

    # Render engine & transparency (no baked floor/sidewalk tiles!)
    scene.render.engine = "CYCLES"
    scene.cycles.device = "GPU"
    scene.cycles.samples = args.samples
    scene.cycles.use_denoising = True
    scene.cycles.denoiser = "OPENIMAGEDENOISE"
    scene.render.film_transparent = True
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"

    # Pixel-perfect 2:1 dimetric framing:
    # Under Z=45deg and X=60deg, horizontal diagonal of NxN tile footprint is N * sqrt(2) Blender units.
    span_tiles = args.tiles + args.margin_tiles * 2.0
    ortho_scale = span_tiles * math.sqrt(2.0)
    res_x = int(round(span_tiles * args.tile_px_width))
    res_y = int(round(res_x * 1.0))  # Square frame allows tall 3-story roofs without clipping
    scene.render.resolution_x = res_x
    scene.render.resolution_y = res_y
    scene.render.resolution_percentage = 100

    # Orthographic camera (60 / 0 / 45 deg)
    cam_data = bpy.data.cameras.new("FMC_IsoCam")
    cam_data.type = "ORTHO"
    cam_data.ortho_scale = ortho_scale
    cam_obj = bpy.data.objects.new("FMC_IsoCam", cam_data)
    scene.collection.objects.link(cam_obj)
    cam_obj.location = (12.0, -12.0, 14.0)
    cam_obj.rotation_euler = (math.radians(60.0), 0.0, math.radians(45.0))
    scene.camera = cam_obj

    # NW key sun + soft cool fill
    sun_data = bpy.data.lights.new("FMC_Sun_NW", type="SUN")
    sun_data.energy = 3.2
    sun_data.angle = math.radians(2.5)
    sun_data.color = (1.0, 0.96, 0.90)
    sun_obj = bpy.data.objects.new("FMC_Sun_NW", sun_data)
    scene.collection.objects.link(sun_obj)
    sun_obj.rotation_euler = (math.radians(52.0), math.radians(10.0), math.radians(-35.0))

    world = bpy.data.worlds.new("FMC_World")
    scene.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg:
        bg.inputs[0].default_value = (0.76, 0.84, 0.96, 1.0)
        bg.inputs[1].default_value = 0.45

    # Reference footprint guide (disabled from final render!)
    bpy.ops.mesh.primitive_plane_add(size=float(args.tiles), location=(0.0, 0.0, 0.0))
    guide = bpy.context.active_object
    guide.name = f"Guide_{args.tiles}x{args.tiles}_HideForRender"
    guide.hide_render = True

    if args.save_blend:
        bpy.ops.wm.save_as_mainfile(filepath=args.save_blend)


if __name__ == "__main__":
    parsed = parse_args()
    try:
        import bpy  # type: ignore  # noqa: F401
        setup_scene(parsed)
        print(f"FMC Blender 2:1 template configured ({parsed.tiles}x{parsed.tiles} tiles).")
    except ImportError:
        print(
            "NOTE: Run this script inside Blender 5.3:\n"
            "  blender --background --python tools/art/blender_iso_template.py -- --tiles 4 --save-blend scene.blend"
        )

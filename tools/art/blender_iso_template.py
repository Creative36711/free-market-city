"""
FreeMarket City · Blender 5.3 Isometric 2:1 Template Setup (Phase 0 Tooling).

Run headless or from Blender Scripting workspace:
  blender --background --python tools/art/blender_iso_template.py -- --tiles-x 5 --tiles-y 4 --height 2.5 --save-blend scene.blend

Verify camera & projection math outside Blender:
  python3 tools/art/blender_iso_template.py --self-test

Configures:
- Strict 2:1 dimetric Orthographic camera (Rotation X=60deg, Y=0deg, Z=45deg)
  aimed accurately along the view vector at (0, 0, height / 2)
- Exact pixel scale matching 128x64 px per 1.0x1.0 Blender grid tile for any
  rectangular footprint (--tiles-x, --tiles-y, --height)
- NW warm key sunlight + soft cool fill + Film -> Transparent RGBA PNG output
- Cycles CUDA device setup (GTX 1050 Ti) with CPU OpenImageDenoise
"""

from __future__ import annotations

import argparse
import json
import math
import pathlib
import sys


def parse_args() -> argparse.Namespace:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else sys.argv[1:]
    parser = argparse.ArgumentParser(description="Setup FMC 2:1 isometric Blender scene")
    parser.add_argument("--tiles", type=float, default=None, help="Square footprint shortcut (sets both X and Y)")
    parser.add_argument("--tiles-x", type=float, default=4.0, help="Footprint width in grid tiles (default 4)")
    parser.add_argument("--tiles-y", type=float, default=4.0, help="Footprint depth in grid tiles (default 4)")
    parser.add_argument("--height", type=float, default=3.0, help="Max building height in grid units (default 3.0)")
    parser.add_argument("--tile-px-width", type=int, default=128, help="Isometric tile pixel width (default 128 -> 128x64)")
    parser.add_argument("--margin-tiles", type=float, default=0.5, help="Padding in tiles around footprint (default 0.5)")
    parser.add_argument("--samples", type=int, default=64, help="Cycles samples (64 fast preview, 128 final)")
    parser.add_argument("--save-blend", type=str, default="", help="Optional output .blend path")
    parser.add_argument("--render-preview", type=str, default="", help="Optional PNG render output path (also writes .pivot.json)")
    parser.add_argument("--write-pivot", type=str, default="", help="Optional explicit .pivot.json output path")
    parser.add_argument("--self-test", action="store_true", help="Verify camera aim & framing math without Blender")
    return parser.parse_args(argv)


def compute_camera_params(
    tiles_x: float,
    tiles_y: float,
    height: float,
    tile_px_width: int = 128,
    margin_tiles: float = 0.5,
    distance: float = 24.0,
) -> dict[str, object]:
    """Compute exact centered camera position, ortho_scale, and even pixel resolution."""
    rx = math.radians(60.0)
    rz = math.radians(45.0)

    # Blender Euler XYZ (60, 0, 45) camera basis vectors
    right = (math.cos(rz), math.sin(rz), 0.0)
    up = (-math.cos(rx) * math.sin(rz), math.cos(rx) * math.cos(rz), math.sin(rx))
    forward = (-math.sin(rx) * math.sin(rz), math.sin(rx) * math.cos(rz), -math.cos(rx))

    # Horizontal span in camera-space u = (tx + ty) / sqrt(2) + padding
    ortho_scale = (tiles_x + tiles_y) / math.sqrt(2.0) + (2.0 * margin_tiles) / math.sqrt(2.0)
    res_x = int(round((ortho_scale / math.sqrt(2.0)) * tile_px_width))
    if res_x % 2:
        res_x += 1

    # Vertical span in camera-space v = (tx + ty) / (2*sqrt(2)) + height*sin(60) + padding
    v_span = (tiles_x + tiles_y) / (2.0 * math.sqrt(2.0)) + height * math.sin(rx) + margin_tiles / math.sqrt(2.0)
    res_y = int(math.ceil(v_span * res_x / ortho_scale))
    if res_y % 2:
        res_y += 1

    # Aim exactly at center of 3D bounding box (0, 0, height / 2)
    target = (0.0, 0.0, height / 2.0)
    cam_pos = tuple(target[i] - distance * forward[i] for i in range(3))

    # Ground-center pivot (0, 0, 0) in top-left image pixel coordinates for PixiJS anchor
    px_per_unit = res_x / ortho_scale
    ground_dv = -(height / 2.0) * math.sin(rx)
    pivot_x = res_x / 2.0
    pivot_y = (res_y / 2.0) - ground_dv * px_per_unit

    return {
        "cam_pos": cam_pos,
        "target": target,
        "forward": forward,
        "right": right,
        "up": up,
        "ortho_scale": ortho_scale,
        "res_x": res_x,
        "res_y": res_y,
        "rotation_rad": (rx, 0.0, rz),
        "pivot": {
            "pivot_x": round(pivot_x, 2),
            "pivot_y": round(pivot_y, 2),
            "anchor_x": round(pivot_x / res_x, 6),
            "anchor_y": round(pivot_y / res_y, 6),
            "res_x": res_x,
            "res_y": res_y,
            "tiles_x": tiles_x,
            "tiles_y": tiles_y,
            "height": height,
            "tile_px_width": tile_px_width,
        },
    }


def write_pivot_json(out_path: pathlib.Path, params: dict[str, object]) -> pathlib.Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(params["pivot"], indent=2) + "\n", encoding="utf-8")
    return out_path


def run_self_test() -> int:
    def dot(a: tuple[float, ...], b: tuple[float, ...]) -> float:
        return sum(x * y for x, y in zip(a, b))

    for tx, ty, h in [(4, 4, 3.0), (5, 4, 2.5), (6, 5, 3.5), (4, 3, 2.0), (1, 1, 0.0)]:
        p = compute_camera_params(tx, ty, h)
        cam = p["cam_pos"]  # type: ignore[assignment]
        target = p["target"]  # type: ignore[assignment]
        u = p["right"]  # type: ignore[assignment]
        v = p["up"]  # type: ignore[assignment]
        ortho = float(p["ortho_scale"])  # type: ignore[arg-type]
        rx_px = int(p["res_x"])  # type: ignore[arg-type]
        ry_px = int(p["res_y"])  # type: ignore[arg-type]
        piv = p["pivot"]  # type: ignore[assignment]

        # Target must project onto optical center (0, 0)
        rel_target = tuple(target[i] - cam[i] for i in range(3))  # type: ignore[index]
        assert abs(dot(rel_target, u)) < 1e-9  # type: ignore[arg-type]
        assert abs(dot(rel_target, v)) < 1e-9  # type: ignore[arg-type]

        # Ground-center pivot must lie within image bounds and below vertical center when h > 0
        assert abs(piv["pivot_x"] - rx_px / 2.0) < 0.05  # type: ignore[index]
        if h == 0.0:
            assert abs(piv["pivot_y"] - ry_px / 2.0) < 0.05  # type: ignore[index]
        else:
            assert ry_px / 2.0 < piv["pivot_y"] < ry_px  # type: ignore[index]

        # All 8 bounding box corners must lie strictly inside frame
        u_half = ortho / 2.0
        v_half = (ortho * ry_px / rx_px) / 2.0
        for sx in (-1, 1):
            for sy in (-1, 1):
                for z in (0.0, h):
                    rel = (sx * tx / 2.0 - cam[0], sy * ty / 2.0 - cam[1], z - cam[2])  # type: ignore[index]
                    assert abs(dot(rel, u)) <= u_half + 1e-6  # type: ignore[arg-type]
                    assert abs(dot(rel, v)) <= v_half + 1e-6  # type: ignore[arg-type]

    print("blender_iso_template self-test: PASS (aim vector + pivot + 8-corner framing across 5 footprints)")
    return 0


def setup_scene(args: argparse.Namespace) -> None:
    import bpy  # type: ignore

    tx = args.tiles if args.tiles is not None else args.tiles_x
    ty = args.tiles if args.tiles is not None else args.tiles_y
    params = compute_camera_params(tx, ty, args.height, args.tile_px_width, args.margin_tiles)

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
    scene.render.resolution_x = int(params["res_x"])  # type: ignore[arg-type]
    scene.render.resolution_y = int(params["res_y"])  # type: ignore[arg-type]
    scene.render.resolution_percentage = 100

    # Orthographic camera (60 / 0 / 45 deg), aimed accurately at (0, 0, height/2)
    cam_data = bpy.data.cameras.new("FMC_IsoCam")
    cam_data.type = "ORTHO"
    cam_data.ortho_scale = float(params["ortho_scale"])  # type: ignore[arg-type]
    cam_obj = bpy.data.objects.new("FMC_IsoCam", cam_data)
    scene.collection.objects.link(cam_obj)
    cam_obj.location = params["cam_pos"]  # type: ignore[assignment]
    cam_obj.rotation_euler = params["rotation_rad"]  # type: ignore[assignment]
    scene.camera = cam_obj

    # Canonical NW key sun + soft cool fill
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
    bpy.ops.mesh.primitive_plane_add(size=1.0, location=(0.0, 0.0, 0.0))
    guide = bpy.context.active_object
    guide.scale = (tx, ty, 1.0)
    guide.name = f"Guide_{tx:g}x{ty:g}_HideForRender"
    guide.hide_render = True

    if args.save_blend:
        bpy.ops.wm.save_as_mainfile(filepath=args.save_blend)

    if args.render_preview:
        scene.render.filepath = args.render_preview
        bpy.ops.render.render(write_still=True)
        write_pivot_json(pathlib.Path(args.render_preview).with_suffix(".pivot.json"), params)

    if args.write_pivot:
        write_pivot_json(pathlib.Path(args.write_pivot), params)


if __name__ == "__main__":
    parsed = parse_args()
    if parsed.self_test:
        raise SystemExit(run_self_test())
    try:
        import bpy  # type: ignore  # noqa: F401
        setup_scene(parsed)
        tx = parsed.tiles if parsed.tiles is not None else parsed.tiles_x
        ty = parsed.tiles if parsed.tiles is not None else parsed.tiles_y
        print(f"FMC Blender 2:1 template configured ({tx:g}x{ty:g}, height={parsed.height:g}).")
    except ImportError:
        print(
            "NOTE: Run this script inside Blender 5.3:\n"
            "  blender --background --python tools/art/blender_iso_template.py -- --tiles-x 5 --tiles-y 4 --height 2.5 --save-blend scene.blend\n"
            "Or run math verification directly:\n"
            "  python3 tools/art/blender_iso_template.py --self-test"
        )

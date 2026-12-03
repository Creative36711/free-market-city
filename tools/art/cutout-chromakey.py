#!/usr/bin/env python3
"""
cutout-chromakey.py

Утилита удаления хромакея (ярко-зелёного фона #00FF00) для спрайтов, эмблем и боевых фигурок,
плюс «лечилка» иконок, уже изуродованных старыми вырезками.

ВАЖНО ПРО БИРЮЗУ И ИЗУМРУД:
Старые версии принимали бирюзовые детали (Diner #28A8A0) и изумрудный неон (Crypto Vault
#1FB87A) за зелёный фон и делали их прозрачными/полупрозрачными. Теперь ключ строгий:
пиксель считается фоном, только если КАНАЛ ЯРЧАЙШЕ ЗЕЛЁНЫЙ (green > 140), зелёный доминирует
над остальными больше порога, И синий канал существенно ниже зелёного (blue < 55% от green).
Изумрудные (#1FB87A, b/g ≈ 0.66) и бирюзовые оттенки не вырезаются и не деспиллятся
(отключается флагом --allow-cyan для съёмки на бирюзовом фоне).

Использование:
  python3 cutout-chromakey.py input.png output.png [опции]
  python3 cutout-chromakey.py --heal сломанная.png починенная.png
  python3 cutout-chromakey.py --self-test
"""

import sys
import os
import argparse
import subprocess


def green_key(r, g, b, tol, allow_cyan=False):
    """Строгий зелёный ключ: бирюза и изумруд (#1FB87A, b/g≈0.66) не пройдут."""
    if g <= 140:
        return False
    if (g - max(r, b)) <= tol:
        return False
    if not allow_cyan and b >= g * 0.55:
        return False
    return True


def semi_green(r, g, b, tol, allow_cyan=False):
    """Полупрозрачный зелёный ореол с кромки — защищает бирюзу и изумруд."""
    if g <= 100:
        return False
    if (g - max(r, b)) <= max(12, tol // 4):
        return False
    if not allow_cyan and b >= g * 0.55:
        return False
    return True


def run_imagemagick(input_path, output_path, mode, tol, points_list, crop=True, max_size=None):
    """Fallback через ImageMagick convert, если PIL/Pillow не установлен (без --heal)."""
    fuzz = f"{int(min(tol, 40) * 100 / 255)}%"
    cmd = ["convert", input_path, "-fuzz", fuzz]
    if mode == "color" or mode == "auto":
        cmd += ["-transparent", "#00FF00"]
    elif mode == "flood":
        cmd += ["-fill", "none", "-draw", "matte 0,0 floodfill"]
    elif mode == "points" and points_list:
        cmd += ["-fill", "none"]
        for x, y in points_list:
            cmd += ["-draw", f"matte {x},{y} floodfill"]

    if crop:
        cmd += ["-trim", "+repage"]
    if max_size and max_size > 0:
        cmd += ["-resize", f"{max_size}x{max_size}>"]

    cmd.append(output_path)
    return subprocess.run(cmd, check=True)


def process_with_pillow(input_path, output_path, mode="auto", tol=70, despill=True,
                        points_list=None, crop=True, max_size=None, allow_cyan=False):
    from PIL import Image
    from collections import deque

    img = Image.open(input_path).convert("RGBA")
    w, h = img.size
    px = img.load()

    def key(r, g, b):
        return green_key(r, g, b, tol, allow_cyan)

    def semi(r, g, b):
        return semi_green(r, g, b, tol, allow_cyan)

    def apply_despill_pass():
        if not despill:
            return
        for y in range(h):
            for x in range(w):
                r, g, b, a = px[x, y]
                if a > 0 and semi(r, g, b):
                    diff = g - max(r, b)
                    k = min(1.0, (diff - 12) / max(1, tol - 12))
                    new_a = int(a * max(0.0, 1.0 - k * 0.7))
                    if new_a == 0:
                        px[x, y] = (r, g, b, 0)
                    else:
                        new_g = min(g, max(r, b) + 3)
                        px[x, y] = (r, new_g, b, new_a)

    if mode == "color":
        for y in range(h):
            for x in range(w):
                r, g, b, a = px[x, y]
                if a == 0:
                    continue
                if key(r, g, b):
                    # Сохраняем исходный RGB под alpha=0, чтобы --heal не путал ключевые дыры
                    px[x, y] = (r, g, b, 0)
                elif despill and semi(r, g, b):
                    diff = g - max(r, b)
                    k = min(1.0, (diff - 15) / max(1, tol - 15))
                    new_a = int(a * max(0.0, 1.0 - k))
                    if new_a == 0:
                        px[x, y] = (r, g, b, 0)
                    else:
                        new_g = min(g, max(r, b) + 4)
                        px[x, y] = (r, new_g, b, new_a)

    elif mode in {"auto", "flood"}:
        visited = set()
        queue = deque()

        for x in range(w):
            for y in (0, h - 1):
                r, g, b, a = px[x, y]
                if key(r, g, b) or a == 0:
                    queue.append((x, y))
                    visited.add((x, y))
        for y in range(h):
            for x in (0, w - 1):
                if (x, y) not in visited:
                    r, g, b, a = px[x, y]
                    if key(r, g, b) or a == 0:
                        queue.append((x, y))
                        visited.add((x, y))

        while queue:
            cx, cy = queue.popleft()
            r, g, b, a = px[cx, cy]
            px[cx, cy] = (r, g, b, 0)

            for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                nx, ny = cx + dx, cy + dy
                if 0 <= nx < w and 0 <= ny < h and (nx, ny) not in visited:
                    nr, ng, nb, na = px[nx, ny]
                    if key(nr, ng, nb):
                        visited.add((nx, ny))
                        queue.append((nx, ny))

        if mode == "auto":
            # внутренние замкнутые полости чистого ключа (острова, не связанные с краем)
            for y in range(h):
                for x in range(w):
                    if (x, y) not in visited:
                        r, g, b, a = px[x, y]
                        if a > 0 and key(r, g, b):
                            island_q = deque([(x, y)])
                            visited.add((x, y))
                            while island_q:
                                ix, iy = island_q.popleft()
                                ir, ig, ib, ia = px[ix, iy]
                                px[ix, iy] = (ir, ig, ib, 0)
                                for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                                    nx, ny = ix + dx, iy + dy
                                    if 0 <= nx < w and 0 <= ny < h and (nx, ny) not in visited:
                                        nr, ng, nb, na = px[nx, ny]
                                        if key(nr, ng, nb):
                                            visited.add((nx, ny))
                                            island_q.append((nx, ny))

        apply_despill_pass()

    elif mode == "points" and points_list:
        visited = set()
        queue = deque(points_list)
        for pt in points_list:
            visited.add(pt)

        while queue:
            cx, cy = queue.popleft()
            r, g, b, a = px[cx, cy]
            px[cx, cy] = (r, g, b, 0)
            for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                nx, ny = cx + dx, cy + dy
                if 0 <= nx < w and 0 <= ny < h and (nx, ny) not in visited:
                    nr, ng, nb, na = px[nx, ny]
                    if key(nr, ng, nb):
                        visited.add((nx, ny))
                        queue.append((nx, ny))

    if crop:
        bbox = img.getbbox()
        if bbox:
            pad = 2
            box = (max(0, bbox[0] - pad), max(0, bbox[1] - pad), min(w, bbox[2] + pad), min(h, bbox[3] + pad))
            img = img.crop(box)

    if max_size and max_size > 0:
        resample_filter = getattr(Image, 'Resampling', Image).LANCZOS
        img.thumbnail((max_size, max_size), resample_filter)

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    img.save(output_path, "PNG", optimize=True)


def heal_with_pillow(input_path, output_path, tol=70, allow_cyan=False):
    """Лечит прозрачные «дыры» внутри фигуры: alpha 0/низкая, не связана с внешним фоном,
    цвет не чистый ключевой зелёный → alpha = 255. Чисто зелёные внутренние полости
    (легальные окна/отверстия) остаются прозрачными."""
    from PIL import Image
    from collections import deque

    img = Image.open(input_path).convert("RGBA")
    w, h = img.size
    px = img.load()

    outside = set()
    queue = deque()
    for x in range(w):
        for y in (0, h - 1):
            if px[x, y][3] < 20:
                outside.add((x, y))
                queue.append((x, y))
    for y in range(h):
        for x in (0, w - 1):
            if (x, y) not in outside and px[x, y][3] < 20:
                outside.add((x, y))
                queue.append((x, y))
    while queue:
        cx, cy = queue.popleft()
        for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            nx, ny = cx + dx, cy + dy
            if 0 <= nx < w and 0 <= ny < h and (nx, ny) not in outside and px[nx, ny][3] < 20:
                outside.add((nx, ny))
                queue.append((nx, ny))

    def near_outside(x, y):
        for dx in (-2, -1, 0, 1, 2):
            for dy in (-2, -1, 0, 1, 2):
                if (x + dx, y + dy) in outside:
                    return True
        return False

    fixed = 0
    left_key = 0
    for y in range(h):
        for x in range(w):
            r, g, b, a = px[x, y]
            if a >= 250 or (x, y) in outside or near_outside(x, y):
                continue
            if green_key(r, g, b, tol, allow_cyan):
                left_key += 1
                continue
            px[x, y] = (r, g, b, 255)
            fixed += 1

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    img.save(output_path, "PNG", optimize=True)
    print(f"✓ heal: {output_path} — восстановлено пикселей: {fixed}; "
          f"внутренних чисто зелёных полостей оставлено: {left_key}")


def run_self_test():
    # 1. Pure chroma green must key
    assert green_key(0, 255, 0, 70) is True
    assert green_key(20, 220, 20, 70) is True
    # 2. Crypto Vault emerald (#1FB87A -> 31, 184, 122) MUST NOT key or semi-despill
    assert green_key(31, 184, 122, 70) is False
    assert semi_green(31, 184, 122, 70) is False
    # 3. Diner teal (#28A8A0 -> 40, 168, 160) MUST NOT key or semi-despill
    assert green_key(40, 168, 160, 70) is False
    assert semi_green(40, 168, 160, 70) is False

    try:
        from PIL import Image
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "src.png")
            out = os.path.join(tmp, "out.png")
            healed = os.path.join(tmp, "healed.png")
            img = Image.new("RGBA", (12, 12), (0, 255, 0, 255))
            # Solid emerald sprite body (x=2..9, y=2..9) with a legitimate green key hole at (6,6)
            for y in range(2, 10):
                for x in range(2, 10):
                    img.putpixel((x, y), (31, 184, 122, 255))
            img.putpixel((6, 6), (0, 255, 0, 255))
            img.save(src)

            process_with_pillow(src, out, mode="auto", tol=70, crop=False)
            res = Image.open(out)
            # Emerald intact (alpha 255, exact RGB preserved)
            assert res.getpixel((4, 4)) == (31, 184, 122, 255), res.getpixel((4, 4))
            # Hole cut to alpha=0 while keeping green RGB so --heal leaves it transparent
            hr, hg, hb, ha = res.getpixel((6, 6))
            assert ha == 0 and green_key(hr, hg, hb, 70), res.getpixel((6, 6))

            # Simulate accidental transparent hole in emerald at (5,5)
            res.putpixel((5, 5), (31, 184, 122, 0))
            res.save(out)
            heal_with_pillow(out, healed, tol=70)
            res_healed = Image.open(healed)
            assert res_healed.getpixel((5, 5)) == (31, 184, 122, 255)
            assert res_healed.getpixel((6, 6))[3] == 0
    except ImportError:
        pass

    print("cutout-chromakey self-test: PASS (emerald #1FB87A & teal protected, RGB preserved for --heal)")
    return 0


def main():
    parser = argparse.ArgumentParser(description="Вырезка хромакея (#00FF00) строгим ключом + лечилка дыр")
    parser.add_argument("input", nargs="?", help="Путь к исходному файлу (.png/.jpg)")
    parser.add_argument("output", nargs="?", help="Путь к результирующему PNG")
    parser.add_argument("--mode", choices=["auto", "color", "flood", "points"], default="auto",
                        help="Режим вырезки (по умолчанию auto)")
    parser.add_argument("--tol", type=int, default=70,
                        help="Порог доминирования зелёного (по умолчанию 70 — строго; тусклый фон: 40-50)")
    parser.add_argument("--allow-cyan", action="store_true", default=False,
                        help="Разрешить вырезать бирюзу/циан (только для фона в бирюзе)")
    parser.add_argument("--despill", action="store_true", default=True, help="Подавление зелёного ореола")
    parser.add_argument("--points", type=str, default="", help="Координаты полостей 'X1,Y1 X2,Y2'")
    parser.add_argument("--heal", action="store_true", default=False,
                        help="Лечилка: вернуть непрозрачность пикселям внутри фигуры (ничего не вырезает)")
    parser.add_argument("--crop", dest="crop", action="store_true", default=True,
                        help="Обрезать пустые поля (по умолчанию включено; в heal всегда выключено)")
    parser.add_argument("--no-crop", dest="crop", action="store_false")
    parser.add_argument("--max-size", type=int, default=None, help="Максимальная длина большей стороны (downscale)")
    parser.add_argument("--self-test", action="store_true", help="Проверить защиту изумруда/бирюзы и логику вырезки")

    args = parser.parse_args()
    if args.self_test:
        raise SystemExit(run_self_test())
    if not args.input or not args.output:
        parser.error("требуются позиционные аргументы: input output (или --self-test)")

    pts = []
    if args.points:
        raw_pts = args.points.replace(";", " ").replace(",", " ").split()
        for i in range(0, len(raw_pts), 2):
            if i + 1 < len(raw_pts):
                pts.append((int(raw_pts[i]), int(raw_pts[i + 1])))

    try:
        import PIL  # noqa: F401
        if args.heal:
            heal_with_pillow(args.input, args.output, tol=args.tol, allow_cyan=args.allow_cyan)
        else:
            process_with_pillow(args.input, args.output, mode=args.mode, tol=args.tol,
                                despill=args.despill, points_list=pts, crop=args.crop,
                                max_size=args.max_size, allow_cyan=args.allow_cyan)
            print(f"✓ Успешно обработано через Pillow: {args.output} (режим {args.mode}, crop={args.crop})")
    except ImportError:
        if args.heal:
            print("✗ --heal требует Pillow (ImageMagick-fallback лечилки не умеет).", file=sys.stderr)
            sys.exit(2)
        print("Pillow не найден, используется ImageMagick fallback...")
        run_imagemagick(args.input, args.output, mode=args.mode, tol=args.tol,
                        points_list=pts, crop=args.crop, max_size=args.max_size)
        print(f"✓ Успешно обработано через ImageMagick: {args.output} (режим {args.mode}, crop={args.crop})")


if __name__ == "__main__":
    main()

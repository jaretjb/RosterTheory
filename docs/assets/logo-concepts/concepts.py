"""Terminal identity studies, independent of the product CLI.

Standard-library preview: python concepts.py --show 1
PNG/SVG export (requires Pillow): python concepts.py --export
The previews and terminal output use the same fixed-width character cells.
"""
from __future__ import annotations

import argparse
import html
import math
import os
from pathlib import Path
import sys
from dataclasses import dataclass

WIDTH, HEIGHT = 132, 38
BG = (9, 12, 16)
GOLD = (255, 211, 69)
CREAM = (255, 242, 196)
BRONZE = (132, 102, 50)
DIM = (78, 67, 45)
MUTED = (159, 155, 138)
RGB = tuple[int, int, int]


def mix(a: RGB, b: RGB, t: float) -> RGB:
    t = max(0.0, min(1.0, t))
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b))


@dataclass
class Cell:
    char: str = " "
    fg: RGB = GOLD
    bg: RGB = BG


class Canvas:
    def __init__(self):
        self.cells = [[Cell() for _ in range(WIDTH)] for _ in range(HEIGHT)]
        self.dots: dict[tuple[int, int], RGB] = {}

    def put(self, x, y, char, fg=GOLD, bg=BG):
        if 0 <= x < WIDTH and 0 <= y < HEIGHT:
            self.cells[y][x] = Cell(char, fg, bg)

    def text(self, x, y, value, color=GOLD):
        for offset, char in enumerate(value):
            self.put(x + offset, y, char, color)

    def center(self, y, value, color=GOLD):
        self.text((WIDTH - len(value)) // 2, y, value, color)

    def hline(self, x, y, length, color=BRONZE, char="─"):
        self.text(x, y, char * length, color)

    def dot(self, x, y, color=GOLD):
        ix, iy = round(x), round(y)
        if 0 <= ix < WIDTH * 2 and 0 <= iy < HEIGHT * 4:
            self.dots[(ix, iy)] = color

    def line(self, a, b, color=GOLD, dash=0):
        x0, y0 = a
        x1, y1 = b
        count = max(1, math.ceil(max(abs(x1 - x0), abs(y1 - y0)) * 1.7))
        for n in range(count + 1):
            if not dash or (n // dash) % 2 == 0:
                self.dot(x0 + (x1 - x0) * n / count, y0 + (y1 - y0) * n / count, color)

    def path(self, points, color=GOLD, closed=False, dash=0):
        for a, b in zip(points, points[1:]):
            self.line(a, b, color, dash)
        if closed:
            self.line(points[-1], points[0], color, dash)

    def ellipse(self, cx, cy, rx, ry, color=GOLD, angle=0.0, start=0.0, end=math.tau, dash=0):
        n = max(40, math.ceil((rx + ry) * (end - start)))
        ca, sa = math.cos(angle), math.sin(angle)
        points = []
        for i in range(n + 1):
            t = start + (end - start) * i / n
            x, y = rx * math.cos(t), ry * math.sin(t)
            points.append((cx + x * ca - y * sa, cy + x * sa + y * ca))
        self.path(points, color, dash=dash)

    def arrow(self, a, b, color=GOLD, length=5):
        self.line(a, b, color)
        angle = math.atan2(b[1] - a[1], b[0] - a[0])
        for offset in (-0.55, 0.55):
            self.line(b, (b[0] - length * math.cos(angle + offset), b[1] - length * math.sin(angle + offset)), color)

    def flush(self):
        mapping = {(0, 0): 0, (0, 1): 1, (0, 2): 2, (1, 0): 3,
                   (1, 1): 4, (1, 2): 5, (0, 3): 6, (1, 3): 7}
        for cy in range(HEIGHT):
            for cx in range(WIDTH):
                bits, colors = 0, []
                for (dx, dy), bit in mapping.items():
                    color = self.dots.get((cx * 2 + dx, cy * 4 + dy))
                    if color is not None:
                        bits |= 1 << bit
                        colors.append(color)
                if bits:
                    colors.sort(key=lambda c: sum(c), reverse=True)
                    top = colors[:max(1, len(colors) // 2)]
                    fg = tuple(round(sum(c[i] for c in top) / len(top)) for i in range(3))
                    self.put(cx, cy, chr(0x2800 + bits), fg)
        self.dots.clear()

    def plain(self):
        def monochrome(cell):
            if cell.char != "▀":
                return cell.char
            top, bottom = cell.fg != BG, cell.bg != BG
            return "█" if top and bottom else "▀" if top else "▄" if bottom else " "
        return "\n".join("".join(monochrome(c) for c in row).rstrip() for row in self.cells) + "\n"

    def ansi(self):
        rows = []
        for row in self.cells:
            parts, current = [], None
            for cell in row:
                state = (cell.fg, cell.bg)
                if state != current:
                    parts.append("\x1b[38;2;{};{};{};48;2;{};{};{}m".format(*cell.fg, *cell.bg))
                    current = state
                parts.append(cell.char)
            rows.append("".join(parts) + "\x1b[0m")
        return "\n".join(rows) + "\n"


# Cut-corner, open-counter glyphs. Two vertical pixels become one half-block.
GLYPHS = {
    "R": ([(0, 0), (7, 0), (9, 2), (9, 5), (7, 7), (9, 12), (6, 12), (4, 7), (3, 7), (3, 12), (0, 12)],
          [[(3, 2), (6, 2), (7, 3), (7, 4), (6, 5), (3, 5)]]),
    "O": ([(3, 0), (6, 0), (9, 3), (9, 9), (6, 12), (3, 12), (0, 9), (0, 3)],
          [[(3, 2), (6, 2), (7, 3), (7, 9), (6, 10), (3, 10), (2, 9), (2, 3)]]),
    "S": ([(2, 0), (9, 0), (9, 2), (3, 2), (2, 3), (2, 4), (7, 4), (9, 6), (9, 10), (7, 12), (0, 12), (0, 10), (6, 10), (7, 9), (7, 8), (2, 7), (0, 5), (0, 2)], []),
    "T": ([(0, 0), (9, 0), (9, 3), (6, 3), (6, 12), (3, 12), (3, 3), (0, 3)], []),
    "E": ([(0, 0), (9, 0), (9, 2), (3, 2), (3, 5), (8, 5), (8, 7), (3, 7), (3, 10), (9, 10), (9, 12), (0, 12)], []),
    "H": ([(0, 0), (3, 0), (3, 5), (6, 5), (6, 0), (9, 0), (9, 12), (6, 12), (6, 7), (3, 7), (3, 12), (0, 12)], []),
    "Y": ([(0, 0), (3, 0), (3, 4), (4.5, 6), (6, 4), (6, 0), (9, 0), (9, 5), (6, 8), (6, 12), (3, 12), (3, 8), (0, 5)], []),
}


def inside(x, y, polygon):
    result = False
    j = len(polygon) - 1
    for i, (xi, yi) in enumerate(polygon):
        xj, yj = polygon[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            result = not result
        j = i
    return result


def word(canvas, value, x, y, style="metal", narrow=False):
    glyph_w, gap = (7, 2) if narrow else (9, 3)
    width = len(value) * (glyph_w + gap) - gap
    face = set()
    for index, letter in enumerate(value):
        outer, counters = GLYPHS[letter]
        for py in range(12):
            for px in range(glyph_w):
                sx, sy = (px + 0.5) * 9 / glyph_w, py + 0.5
                if inside(sx, sy, outer) and not any(inside(sx, sy, p) for p in counters):
                    face.add((index * (glyph_w + gap) + px, py))
    pixels = {}
    if style == "metal":
        for dx, dy in ((2, 2), (1, 1)):
            for px, py in face:
                pixels[(px + dx, py + dy)] = mix((49, 37, 23), BRONZE, 0.66)
    for px, py in face:
        if style == "metal":
            color = mix(CREAM, GOLD, 0.3 + py / 14)
            if (px, py - 1) not in face:
                color = CREAM
            elif (px - 1, py) not in face:
                color = mix(GOLD, BRONZE, 0.26)
        elif style == "flat":
            color = GOLD if py > 1 else CREAM
        else:
            color = mix(CREAM, GOLD, py / 14)
        pixels[(px, py)] = color
    for row in range(7 if style == "metal" else 6):
        for col in range(width + (2 if style == "metal" else 0)):
            top, bottom = pixels.get((col, row * 2), BG), pixels.get((col, row * 2 + 1), BG)
            if top != BG or bottom != BG:
                canvas.put(x + col, y + row, "▀", top, bottom)
    return width


def chrome(canvas, label, number):
    canvas.hline(3, 1, WIDTH - 6, DIM)
    canvas.text(3, 1, "╭─", GOLD)
    canvas.text(WIDTH - 5, 1, "─╮", GOLD)
    canvas.text(7, 1, f" ROSTER THEORY  /  {label} ", CREAM)
    canvas.text(WIDTH - 25, 1, f" IDENTITY STUDY {number:02d} ", MUTED)
    canvas.hline(3, HEIGHT - 2, WIDTH - 6, DIM)
    canvas.text(3, HEIGHT - 2, "╰─", GOLD)
    canvas.text(WIDTH - 5, HEIGHT - 2, "─╯", GOLD)


def modes(canvas, x, y, width):
    descriptor = "F A N T A S Y  F O O T B A L L  A S S I S T A N T"
    canvas.text(x + (width - len(descriptor)) // 2, y, descriptor, MUTED)
    line = "D R A F T    ◆    T R A D E    ◆    W A I V E R"
    canvas.text(x + (width - len(line)) // 2, y + 2, line, GOLD)


def sculpted():
    c = Canvas()
    chrome(c, "THE GOLDEN SPIRAL", 1)
    cx, cy = 49, 70
    c.ellipse(cx, cy, 43, 53, DIM, start=-0.9, end=3.8)
    c.ellipse(cx, cy, 43, 57, BRONZE, start=0.5, end=1.5)
    c.ellipse(cx, cy, 43, 56, BRONZE, start=3.3, end=4.6)
    c.ellipse(cx, cy, 46, 20, BRONZE, angle=-0.48, start=0.1, end=2.9)
    for a in range(0, 360, 12):
        t = math.radians(a)
        if a % 36 == 0:
            c.line((cx + 40 * math.cos(t), cy + 57 * math.sin(t)),
                   (cx + 43 * math.cos(t), cy + 60 * math.sin(t)), BRONZE)
    angle, a, b = -1.02, 47, 25
    ca, sa = math.cos(angle), math.sin(angle)

    def world(u, v):
        return cx + u * ca - v * sa, cy + u * sa + v * ca

    def radius(u):
        return b * max(0, 1 - (abs(u) / a) ** 1.65) ** 0.7

    for iy in range(cy - 49, cy + 50):
        for ix in range(cx - 38, cx + 39):
            dx, dy = ix - cx, iy - cy
            u, v = dx * ca + dy * sa, -dx * sa + dy * ca
            r = radius(u) if abs(u) < a else 0
            if r and abs(v) < r:
                z = math.sqrt(max(0, 1 - (v / r) ** 2))
                light = max(0, 0.7 * z - 0.45 * v / r + 0.12 * u / a)
                grain = ((ix * 73856093) ^ (iy * 19349663)) % 997 / 997
                lace_groove = abs(u) < 22 and -13 < v < 3
                stripe = 28 < abs(u) < 35
                if not lace_groove and not stripe and grain < 0.28 + light * 0.58:
                    c.dot(ix, iy, mix((67, 45, 23), GOLD, light * 0.88))
    for side in (-1, 1):
        c.path([world(u, side * radius(u)) for u in range(-47, 48)],
               mix(GOLD, CREAM, 0.25) if side < 0 else BRONZE)
        c.path([world(u, side * radius(u) * 0.76) for u in range(-44, 45)], BRONZE)
    for u in (-31, 31):
        r = radius(u)
        for shift in (-2, -1, 0, 1, 2):
            c.path([world(u + shift - 2.5 * math.cos(t), r * math.sin(t))
                    for t in [(-math.pi / 2 + i * math.pi / 60) for i in range(61)]],
                   mix(GOLD, CREAM, 0.65))
    c.line(world(-21, -6), world(21, -6), GOLD)
    c.line(world(-21, -4), world(21, -4), GOLD)
    for u in range(-18, 20, 6):
        for shift in (0, 1):
            c.line(world(u + shift, -11), world(u + shift, 0), CREAM)
    c.ellipse(cx, cy, 46, 20, GOLD, angle=-0.48, start=3.3, end=6.35)
    for px, py in ((12, 90), (93, 41)):
        c.ellipse(px, py, 2.2, 2.2, CREAM)
        c.line((px - 5, py), (px + 5, py), BRONZE)
    c.flush()
    for y in range(5, 30):
        c.put(51, y, "│", DIM)
    c.text(57, 5, "01  /  FOOTBALL × THEORY", BRONZE)
    word(c, "ROSTER", 57, 8)
    c.hline(58, 16, 65, DIM)
    c.text(86, 16, "  ◆  ", GOLD)
    word(c, "THEORY", 57, 18)
    modes(c, 55, 27, 74)
    return c


def colosseum():
    c = Canvas()
    chrome(c, "THE COLOSSEUM", 2)
    cx, cy = 132, 58
    rx, ry = 87, 24
    for i in range(6):
        c.ellipse(cx, cy + i * 1.65, rx - i * 0.6, ry - i * 0.2,
                  BRONZE if i else GOLD, start=0, end=math.pi)
    c.ellipse(cx, cy, rx, ry, GOLD)
    c.ellipse(cx, cy - 2, rx - 6, ry - 3, BRONZE)
    c.ellipse(cx, cy - 2, rx - 18, ry - 8, GOLD)
    c.ellipse(cx, cy - 2, rx - 22, ry - 10, BRONZE)
    for ring in range(5):
        c.ellipse(cx, cy + ring * 0.65, rx - 24 - ring * 2.4, ry - 10 - ring * 0.65,
                  mix(BRONZE, GOLD, 0.28))
    for n in range(64):
        t = n * math.tau / 64
        outside = (cx + (rx - 3) * math.cos(t), cy - 1 + (ry - 1) * math.sin(t))
        inside_pt = (cx + (rx - 20) * math.cos(t), cy - 2 + (ry - 9) * math.sin(t))
        c.line(inside_pt, outside, CREAM if n % 8 == 0 else BRONZE)
        if math.sin(t) > 0:
            c.line(outside, (outside[0], outside[1] + 9), DIM)
    for n in range(44):
        t = (n + 0.5) * math.pi / 44
        c.line((cx + rx * math.cos(t), cy + ry * math.sin(t)),
               (cx + (rx - 1) * math.cos(t), cy + ry * math.sin(t) + 9), BRONZE)

    def field(u, v):
        return cx + u * 45 + v * 13, cy + 5 + v * 7 - u * 4

    c.path([field(-1, -1), field(1, -1), field(1, 1), field(-1, 1)], CREAM, closed=True)
    for n in range(11):
        u = -1 + n / 5
        c.line(field(u, -1), field(u, 1), GOLD if n in (0, 5, 10) else BRONZE)
        for v in (-0.35, 0.35):
            c.line(field(u - 0.024, v), field(u + 0.024, v), CREAM)
    c.ellipse(cx, cy + 5, 6, 2, CREAM)
    for tx, ty, sign in ((49, 42, -1), (215, 42, 1), (64, 68, -1), (200, 68, 1)):
        c.line((tx, ty), (tx, ty - 23), BRONZE)
        c.line((tx - sign * 2, ty), (tx - sign * 2, ty - 22), DIM)
        c.path([(tx - 5, ty - 23), (tx + 5, ty - 23), (tx + 5, ty - 27), (tx - 5, ty - 27)], GOLD, closed=True)
        for offset in (-3, 0, 3):
            c.dot(tx + offset, ty - 25, CREAM)
        c.line((tx, ty - 22), (tx - sign * 16, ty - 5), DIM, dash=5)
    c.ellipse(cx, cy + 13, 95, 27, DIM, start=0.12, end=3.02)
    c.line((34, 96), (96, 96), DIM)
    c.line((168, 96), (230, 96), DIM)
    c.ellipse(cx, 98, 6, 1.6, BRONZE)
    c.flush()
    c.center(4, "R O S T E R   T H E O R Y", MUTED)
    word(c, "ROSTER", 11, 26, style="flat", narrow=True)
    word(c, "THEORY", 70, 26, style="flat", narrow=True)
    c.text(64, 28, "╱", BRONZE)
    c.center(33, "F A N T A S Y  F O O T B A L L  A S S I S T A N T", MUTED)
    c.center(35, "D R A F T    ◆    T R A D E    ◆    W A I V E R", GOLD)
    return c


def playmaker():
    c = Canvas()
    chrome(c, "THE PLAYMAKER", 3)
    x0, x1, y0, y1 = 12, 99, 20, 117
    c.path([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], BRONZE, closed=True)
    for y in range(y0 + 10, y1, 10):
        c.line((x0, y), (x1, y), DIM)
        for x in (42, 68):
            c.line((x - 2, y), (x + 2, y), BRONZE)
    c.line((x0 + 7, y0), (x0 + 7, y1), DIM)
    c.line((x1 - 7, y0), (x1 - 7, y1), DIM)
    c.line((x0, 87), (x1, 87), GOLD, dash=3)
    routes = [([(23, 95), (23, 64), (43, 43), (43, 29)], CREAM),
              ([(37, 95), (37, 78), (22, 69), (22, 41)], GOLD),
              ([(79, 95), (79, 67), (60, 48)], CREAM),
              ([(92, 95), (92, 50), (72, 31)], GOLD),
              ([(54, 109), (54, 99), (64, 81), (80, 81)], GOLD)]
    for points, color in routes:
        c.path(points, color)
        c.arrow(points[-2], points[-1], color, length=5)
        c.ellipse(*points[0], 2.3, 2.3, CREAM)
    for points in ([(43, 43), (61, 32), (77, 32)], [(79, 67), (94, 61)], [(37, 78), (52, 62)]):
        c.path(points, BRONZE, dash=3)
        c.ellipse(*points[-1], 1.7, 1.7, BRONZE)
    for x in (44, 50, 56, 62, 68):
        c.line((x - 2, 90), (x + 2, 94), CREAM)
        c.line((x - 2, 94), (x + 2, 90), CREAM)
    c.path([(103, 74), (110, 74), (116, 68), (130, 68)], BRONZE)
    c.ellipse(104, 74, 2, 2, GOLD)
    c.flush()
    c.text(7, 4, "┌─  THE PLAYBOOK  ─┐", GOLD)
    c.text(7, 30, "└─  EVERY MOVE MATTERS  ─┘", BRONZE)
    c.text(58, 5, "◆   ROSTER THEORY   ◆", BRONZE)
    word(c, "ROSTER", 57, 8, style="clean")
    word(c, "THEORY", 57, 17, style="clean")
    c.hline(58, 25, 67, BRONZE)
    modes(c, 55, 27, 74)
    c.text(58, 32, "○──────────────○──────────────○──────────────○", DIM)
    return c


CONCEPTS = [("01-golden-spiral", sculpted), ("02-colosseum", colosseum), ("03-playmaker", playmaker)]


def svg(canvas, path):
    cw, ch, pad = 12, 24, 30
    lines = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH*cw+pad*2}" height="{HEIGHT*ch+pad*2}" viewBox="0 0 {WIDTH*cw+pad*2} {HEIGHT*ch+pad*2}">',
             '<title>Roster Theory terminal identity concept</title>',
             f'<rect width="100%" height="100%" fill="rgb{BG}"/>',
             '<g font-family="Cascadia Mono, Consolas, monospace" font-size="20">']
    for y, row in enumerate(canvas.cells):
        for x, cell in enumerate(row):
            sx, sy = x * cw + pad, y * ch + pad
            if cell.char == "▀":
                for dy, color in ((0, cell.fg), (ch / 2, cell.bg)):
                    if color != BG:
                        lines.append(f'<rect x="{sx}" y="{sy+dy}" width="{cw}" height="{ch/2}" fill="rgb{color}"/>')
            elif cell.char != " ":
                lines.append(f'<text x="{sx}" y="{sy+18}" fill="rgb{cell.fg}">{html.escape(cell.char)}</text>')
    lines.extend(['</g>', '</svg>'])
    path.write_text("\n".join(lines), encoding="utf-8")


def png(canvas, path):
    from PIL import Image, ImageDraw, ImageFont
    cw, ch, pad, scale = 12, 24, 30, 2
    im = Image.new("RGB", ((WIDTH*cw+pad*2)*scale, (HEIGHT*ch+pad*2)*scale), BG)
    draw = ImageDraw.Draw(im)
    font_path = os.environ.get("ROSTER_CONCEPT_FONT", "C:/Windows/Fonts/CascadiaMono.ttf")
    font = ImageFont.truetype(font_path, 20 * scale)
    for y, row in enumerate(canvas.cells):
        for x, cell in enumerate(row):
            sx, sy = (x*cw+pad)*scale, (y*ch+pad)*scale
            if cell.char == "▀":
                draw.rectangle((sx, sy, sx+cw*scale-1, sy+ch*scale//2-1), fill=cell.fg)
                draw.rectangle((sx, sy+ch*scale//2, sx+cw*scale-1, sy+ch*scale-1), fill=cell.bg)
            elif cell.char != " ":
                draw.text((sx, sy - scale), cell.char, font=font, fill=cell.fg)
    im = im.resize((WIDTH*cw+pad*2, HEIGHT*ch+pad*2), Image.Resampling.LANCZOS)
    im.save(path)
    return im


def export():
    from PIL import Image, ImageDraw, ImageFont
    out = Path(__file__).resolve().parent
    images = []
    for name, build in CONCEPTS:
        canvas = build()
        (out / (name + ".ansi")).write_text(canvas.ansi(), encoding="utf-8")
        (out / (name + ".txt")).write_text(canvas.plain(), encoding="utf-8")
        svg(canvas, out / (name + ".svg"))
        images.append(png(canvas, out / (name + ".png")))
    card_w, card_h = 1100, 700
    board = Image.new("RGB", (card_w + 80, card_h * 3 + 156), (16, 19, 23))
    draw = ImageDraw.Draw(board)
    font = ImageFont.truetype("C:/Windows/Fonts/CascadiaMono.ttf", 24)
    draw.text((42, 25), "ROSTER THEORY / THREE TERMINAL IDENTITIES", font=font, fill=CREAM)
    labels = ["01  THE GOLDEN SPIRAL", "02  THE COLOSSEUM", "03  THE PLAYMAKER"]
    for i, im in enumerate(images):
        top = 90 + i * card_h
        draw.text((42, top), labels[i], font=font, fill=GOLD)
        resized = im.resize((card_w, round(im.height * card_w / im.width)), Image.Resampling.LANCZOS)
        board.paste(resized, (40, top + 40))
    board.save(out / "comparison.png")
    print(f"Exported three PNG, SVG, ANSI and text specimens to {out}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--show", type=int, choices=(1, 2, 3))
    parser.add_argument("--mono", action="store_true")
    parser.add_argument("--export", action="store_true")
    args = parser.parse_args()
    if args.export:
        export()
    if args.show:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
        canvas = CONCEPTS[args.show - 1][1]()
        sys.stdout.write(canvas.plain() if args.mono else canvas.ansi())
    if not args.export and not args.show:
        parser.print_help()


if __name__ == "__main__":
    main()

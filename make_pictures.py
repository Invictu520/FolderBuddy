#!/usr/bin/env python3
"""
Draws FolderBuddy's pictures: cyanotypes, the blue sun prints from the early
days of photography. Things laid on light-sensitive paper stay white, everything
around them turns Prussian blue.

    pip install numpy pillow pycairo
    python make_pictures.py          # writes to pictures/

Only needed to change the pictures; the finished files are in the repo.
"""

import math
from pathlib import Path

import cairo
import numpy as np
from PIL import Image, ImageDraw, ImageFilter

OUT = Path(__file__).resolve().parent / "pictures"
SCALE = 3

# exposure -> colour, from white paper to fully exposed Prussian blue
TONES = [(0.00, (255, 255, 255)), (0.10, (226, 236, 243)), (0.28, (158, 192, 215)),
         (0.50, (74, 132, 176)), (0.72, (32, 88, 136)), (0.90, (18, 60, 101)),
         (1.00, (13, 48, 84))]


def noise(rng, h, w, cell_y, cell_x):
    """Smooth random field between -1 and 1 with blobs of the given size."""
    small = rng.normal(size=(max(2, int(h / cell_y) + 3), max(2, int(w / cell_x) + 3)))
    image = Image.fromarray(small.astype(np.float32), "F").resize((w, h), Image.BICUBIC)
    field = np.asarray(image)
    return np.clip(field / (2.2 * field.std()), -1, 1)


def brushed(rng, w, h, margin):
    """Where the paper was coated: strokes of a wide, slightly dry brush."""
    k = SCALE / 3
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    ends = (noise(rng, h, w, 46 * k, 500 * k) * 9 + noise(rng, h, w, 13 * k, 420 * k) * 6
            + noise(rng, h, w, 4.5 * k, 240 * k) * 4) * k
    sides = (noise(rng, h, w, 300 * k, 170 * k) * 5 + noise(rng, h, w, 90 * k, 46 * k) * 2
             + noise(rng, h, w, 3 * k, 60 * k) * 1.2) * k
    across = np.minimum(x - margin, w - margin - x) + ends
    down = np.minimum(y - margin, h - margin - y) + sides
    edge = np.minimum(across / (9 * k), down / (3 * k))
    streaks = 0.5 + 0.5 * noise(rng, h, w, 2.6 * k, 330 * k)
    dry = np.clip(edge + 0.15, 0, 1)            # solid colour starts here
    return np.clip(dry * 1.5 - (1 - dry) * streaks * 1.2, 0, 1)


def print_(w, h, draw, seed, margin=7, blur=0.45):
    """One cyanotype. draw(ctx) paints the objects in white, alpha = opacity;
    the canvas is w x h points."""
    W, H = w * SCALE, h * SCALE
    rng = np.random.default_rng(seed)
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, W, H)
    ctx = cairo.Context(surface)
    ctx.scale(SCALE, SCALE)
    draw(ctx)
    alpha = np.ndarray((H, W, 4), np.uint8, surface.get_data())[:, :, 3]
    objects = Image.fromarray(alpha.copy(), "L")
    sharp = np.asarray(objects.filter(ImageFilter.GaussianBlur(blur * SCALE)),
                       np.float32) / 255
    glow = np.asarray(objects.filter(ImageFilter.GaussianBlur(5 * SCALE)),
                      np.float32) / 255
    covered = np.clip(sharp + glow * 0.10 * (1 - sharp), 0, 1)

    paper = (0.93 + noise(rng, H, W, 170 * SCALE / 3, 260 * SCALE / 3) * 0.05
             + noise(rng, H, W, 3, 300) * 0.018 + rng.normal(size=(H, W)) * 0.012)
    exposure = np.clip(brushed(rng, W, H, margin * SCALE) * paper * (1 - covered), 0, 1)
    levels = [t for t, _ in TONES]
    rgb = np.stack([np.interp(exposure, levels, [c[i] for _, c in TONES])
                    for i in range(3)], axis=-1)
    return Image.fromarray(rgb.round().astype(np.uint8), "RGB")


# ------------------------------------------------------------------- shapes

def rounded(ctx, x, y, w, h, r):
    ctx.new_sub_path()
    ctx.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    ctx.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    ctx.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    ctx.arc(x + r, y + r, r, math.pi, 1.5 * math.pi)
    ctx.close_path()


def paint(ctx, alpha):
    """Fill, replacing what's underneath: glass lets more light through."""
    ctx.save()
    ctx.set_operator(cairo.OPERATOR_SOURCE)
    ctx.set_source_rgba(1, 1, 1, alpha)
    ctx.fill()
    ctx.restore()


def landscape(ctx, x, y, w, h, light=0.62):
    """A photo on a screen: sun over hills."""
    ctx.save()
    rounded(ctx, x, y, w, h, 1.5)
    ctx.clip()
    ctx.rectangle(x, y, w, h)
    paint(ctx, light)
    ctx.arc(x + w * 0.70, y + h * 0.30, h * 0.13, 0, 2 * math.pi)
    paint(ctx, 0.95)
    ctx.move_to(x, y + h * 0.72)
    ctx.curve_to(x + w * .2, y + h * .35, x + w * .32, y + h * .38, x + w * .5, y + h * .68)
    ctx.curve_to(x + w * .62, y + h * .5, x + w * .8, y + h * .48, x + w, y + h * .7)
    ctx.line_to(x + w, y + h)
    ctx.line_to(x, y + h)
    paint(ctx, light - 0.24)
    ctx.move_to(x, y + h * .88)
    ctx.curve_to(x + w * .35, y + h * .66, x + w * .6, y + h * .98, x + w, y + h * .8)
    ctx.line_to(x + w, y + h)
    ctx.line_to(x, y + h)
    paint(ctx, light - 0.42)
    ctx.restore()


def phone(ctx, cx, cy, height, angle, android=False):
    """A phone from the front, showing its photo grid."""
    h, w = height, height * (0.47 if android else 0.485)
    ctx.save()
    ctx.translate(cx, cy)
    ctx.rotate(math.radians(angle))
    ctx.translate(-w / 2, -h / 2)
    rounded(ctx, 0, 0, w, h, w * (0.12 if android else 0.17))
    paint(ctx, 0.98)
    pad = w * 0.055
    rounded(ctx, pad, pad, w - 2 * pad, h - 2 * pad, w * (0.08 if android else 0.125))
    paint(ctx, 0.52)
    cell = (w - 2 * pad) / 3
    tones = [.70, .34, .60, .28, .74, .42, .64, .36, .70, .30, .58, .44, .72, .38, .62]
    for i, tone in enumerate(tones):
        col, row = i % 3, i // 3
        ctx.rectangle(pad + col * cell + .7, h * 0.17 + row * cell + .7,
                      cell - 1.4, cell - 1.4)
        paint(ctx, tone)
    if android:
        ctx.arc(w / 2, h * .064, w * .038, 0, 2 * math.pi)
        paint(ctx, 0.98)
        rounded(ctx, w * .34, h * .948, w * .32, h * .008, h * .004)
    else:
        rounded(ctx, w * .35, h * .042, w * .30, h * .034, h * .017)
    paint(ctx, 0.98)
    ctx.restore()
    bottom = (cx - math.sin(math.radians(angle)) * h / 2,
              cy + math.cos(math.radians(angle)) * h / 2)
    return bottom


def cable(ctx, start, angle, points, gap=0.0, size=1.0):
    """USB-C plug at `start` pointing along `angle`, then a curved cable."""
    a = math.radians(angle)
    dx, dy = -math.sin(a), math.cos(a)
    x, y = start[0] + dx * gap, start[1] + dy * gap
    ctx.save()
    ctx.translate(x, y)
    ctx.rotate(a)
    s = size
    rounded(ctx, -4.6 * s, -1 * s, 9.2 * s, 7 * s, 1.6 * s)      # metal tip
    paint(ctx, 0.90)
    rounded(ctx, -6.4 * s, 5.4 * s, 12.8 * s, 20 * s, 3.4 * s)   # plug
    paint(ctx, 0.98)
    ctx.restore()
    x, y = x + dx * 24 * s, y + dy * 24 * s
    ctx.save()
    ctx.set_line_width(5.2 * s)
    ctx.set_line_cap(cairo.LINE_CAP_ROUND)
    ctx.set_source_rgba(1, 1, 1, 0.96)
    ctx.move_to(x, y)
    (x1, y1), (x2, y2), (x3, y3) = points
    ctx.curve_to(x + dx * 46 * s, y + dy * 46 * s, x1, y1, x2, y2)
    ctx.curve_to(2 * x2 - x1, 2 * y2 - y1, x3, y3 - 30 * s, x3, y3)
    ctx.stroke()
    ctx.restore()


def camera(ctx, cx, cy, width, angle=0):
    """A camera with interchangeable lenses, from the front."""
    k = width / 160
    ctx.save()
    ctx.translate(cx, cy)
    ctx.rotate(math.radians(angle))
    ctx.scale(k, k)
    # Shutter button, dial and the bump of the viewfinder
    rounded(ctx, -66, -51, 19, 8, 3)
    paint(ctx, .90)
    rounded(ctx, 40, -50, 24, 8, 2)
    paint(ctx, .80)
    ctx.move_to(-27, -42)
    ctx.curve_to(-23, -57, -19, -62, -11, -62)
    ctx.line_to(15, -62)
    ctx.curve_to(23, -62, 27, -57, 31, -42)
    ctx.close_path()
    paint(ctx, .97)
    # Body, with the grip on the left
    rounded(ctx, -80, -44, 160, 92, 11)
    paint(ctx, .98)
    rounded(ctx, -76, -36, 27, 80, 9)
    paint(ctx, .74)
    rounded(ctx, 58, -34, 12, 5, 2)
    paint(ctx, .55)
    # Lens
    for radius, light in ((42, .60), (38.5, .97), (32, .52), (28.5, .82), (23, .30),
                          (17, .14), (10.5, .04)):
        ctx.arc(8, 3, radius, 0, 2 * math.pi)
        paint(ctx, light)
    ctx.set_line_width(3.2)
    ctx.set_source_rgba(1, 1, 1, .62)
    ctx.set_line_cap(cairo.LINE_CAP_ROUND)
    ctx.arc(8, 3, 16.5, math.radians(200), math.radians(262))
    ctx.stroke()
    ctx.restore()


def memory_card(ctx, cx, cy, height, angle):
    """An SD card. Its contacts let some light through."""
    k = height / 64
    ctx.save()
    ctx.translate(cx, cy)
    ctx.rotate(math.radians(angle))
    ctx.scale(k, k)
    ctx.move_to(-21, -32)
    ctx.line_to(13, -32)
    ctx.line_to(24, -21)
    ctx.line_to(24, 29)
    ctx.curve_to(24, 31, 23, 32, 21, 32)
    ctx.line_to(-21, 32)
    ctx.curve_to(-23, 32, -24, 31, -24, 29)
    ctx.line_to(-24, -29)
    ctx.curve_to(-24, -31, -23, -32, -21, -32)
    ctx.close_path()
    paint(ctx, .97)
    for i in range(7):
        rounded(ctx, -19.5 + i * 4.9, -27, 3, 11, .8)
        paint(ctx, .38)
    rounded(ctx, -18, -8, 36, 33, 2)
    paint(ctx, .60)
    ctx.restore()


def laptop(ctx, cx, top, width):
    w, h = width, width * 0.625
    x = cx - w / 2
    rounded(ctx, x, top, w, h, w * 0.035)
    paint(ctx, 0.98)
    pad = w * 0.028
    landscape(ctx, x + pad, top + pad, w - 2 * pad, h - 2.1 * pad)
    base = w * 1.20
    y = top + h + 1.2
    ctx.move_to(cx - base / 2, y)
    ctx.line_to(cx + base / 2, y)
    ctx.curve_to(cx + base / 2, y + 7, cx + base / 2 - 6, y + 9, cx + base / 2 - 14, y + 9)
    ctx.line_to(cx - base / 2 + 14, y + 9)
    ctx.curve_to(cx - base / 2 + 6, y + 9, cx - base / 2, y + 7, cx - base / 2, y)
    ctx.close_path()
    paint(ctx, 0.97)
    rounded(ctx, cx - w * .085, y - .4, w * .17, 3.2, 1.5)
    paint(ctx, 0.62)


def fern(ctx, x, y, length, angle, bend=0.0, opacity=0.9, pairs=19):
    """A fern leaf growing from (x, y); angle 0 points up."""
    ctx.save()
    ctx.translate(x, y)
    ctx.rotate(math.radians(angle))
    ctx.set_line_cap(cairo.LINE_CAP_ROUND)

    def stem(t):
        lean = math.radians(bend) * t
        return (length * t * math.sin(lean * .62), -length * t * math.cos(lean * .62), lean)

    ctx.set_source_rgba(1, 1, 1, opacity)
    for i in range(60):
        (x0, y0, _), (x1, y1, _) = stem(i / 60), stem((i + 1) / 60)
        ctx.set_line_width(max(.5, length * .011 * (1 - i / 66)))
        ctx.move_to(x0, y0)
        ctx.line_to(x1, y1)
        ctx.stroke()
    for i in range(pairs):
        t = 0.13 + 0.86 * (i / (pairs - 1)) ** 0.92
        sx, sy, lean = stem(t)
        size = length * (.30 * math.sin(math.pi * min(1, .19 + .81 * t)) ** .9 + .012)
        room = length * .86 / pairs      # distance to the next pair
        for side in (-1, 1):
            ctx.save()
            ctx.translate(sx, sy)
            ctx.rotate(lean + side * math.radians(74 - 30 * t))
            ctx.set_source_rgba(1, 1, 1, opacity * (1 if side > 0 else .86))
            leaflets = max(3, int(size / (room * .36)))
            step = size / leaflets
            for k in range(leaflets):
                u = (k + .4) / leaflets
                r = room * .43 * (1 - u ** 1.6) + room * .05
                for s in (-1, 1):
                    ctx.save()
                    ctx.rotate(s * math.radians(64 - 20 * u))
                    ctx.scale(step * .37, r / 2)
                    ctx.arc(0, -1, 1, 0, 2 * math.pi)
                    ctx.restore()
                    ctx.fill()
                ctx.set_line_width(max(.3, room * .07 * (1 - u) + .25))
                ctx.move_to(0, 0)
                ctx.line_to(0, -step)
                ctx.stroke()
                ctx.translate(0, -step)
                ctx.rotate(-side * math.radians(26) / leaflets)  # tips curve up
            ctx.restore()
    ctx.restore()


def umbel(ctx, x, y, height, angle, spread=1.0, opacity=0.9, seed=1):
    """Cow parsley, the classic subject of old cyanotypes."""
    rng = np.random.default_rng(seed)
    ctx.save()
    ctx.translate(x, y)
    ctx.rotate(math.radians(angle))
    ctx.set_source_rgba(1, 1, 1, opacity)
    ctx.set_line_cap(cairo.LINE_CAP_ROUND)
    ctx.set_line_width(height * .014)
    ctx.move_to(0, 0)
    ctx.curve_to(height * .03, -height * .25, -height * .02, -height * .4, 0, -height * .62)
    ctx.stroke()
    ctx.translate(0, -height * .62)
    rays = 15
    for i in range(rays):
        f = i / (rays - 1) * 2 - 1
        a = f * math.radians(66) * spread
        r = height * (.36 - .055 * f * f + rng.uniform(-.012, .012))
        ex, ey = r * math.sin(a), -r * math.cos(a)
        ctx.set_line_width(height * .0055)
        ctx.move_to(0, 0)
        ctx.curve_to(ex * .25, ey * .5, ex * .8, ey * .75, ex, ey)
        ctx.stroke()
        for _ in range(16):
            b = a * .7 + rng.uniform(-1.25, 1.25)
            q = height * rng.uniform(.018, .062)
            px, py = ex + q * math.sin(b), ey - q * math.cos(b)
            ctx.set_line_width(height * .0028)
            ctx.move_to(ex, ey)
            ctx.line_to(px, py)
            ctx.stroke()
            ctx.arc(px, py, height * rng.uniform(.006, .0105), 0, 2 * math.pi)
            ctx.fill()
    ctx.restore()


# ----------------------------------------------------------------- pictures

def start_phone(ctx):
    fern(ctx, 74, 250, 244, -20, bend=34, opacity=.62, pairs=20)
    fern(ctx, 338, 256, 188, 14, bend=-34, opacity=.50, pairs=17)
    end = phone(ctx, 186, 98, 158, -9)
    cable(ctx, end, -9, [(214, 226), (262, 196), (318, 260)])


def start_mac(ctx):
    umbel(ctx, 40, 250, 214, 5, opacity=.50, seed=4)
    umbel(ctx, 334, 252, 196, -5, opacity=.46, seed=9)
    laptop(ctx, 186, 46, 192)


def start_android(ctx):
    fern(ctx, 36, 252, 232, -14, bend=32, opacity=.60, pairs=20)
    fern(ctx, 226, 256, 170, 14, bend=-34, opacity=.48, pairs=16)
    end = phone(ctx, 126, 98, 154, -9, android=True)
    cable(ctx, end, -9, [(150, 222), (180, 200), (206, 260)])


def start_camera(ctx):
    umbel(ctx, 44, 252, 226, 4, opacity=.44, seed=4)
    fern(ctx, 214, 256, 214, 15, bend=-36, opacity=.50, pairs=18)
    camera(ctx, 120, 106, 158, -4)
    memory_card(ctx, 142, 192, 52, 11)


def start_pc(ctx):
    umbel(ctx, 30, 250, 206, 5, opacity=.48, seed=9)
    umbel(ctx, 214, 252, 188, -5, opacity=.44, seed=5)
    laptop(ctx, 120, 62, 142)


def camera_and_card(ctx):
    fern(ctx, 40, 382, 306, -9, bend=30, opacity=.58, pairs=22)
    umbel(ctx, 262, 378, 232, 3, opacity=.42, seed=3)
    camera(ctx, 150, 128, 206, -3)
    memory_card(ctx, 156, 276, 92, 9)


def plug_in(connected, android=False):
    def draw(ctx):
        fern(ctx, 44, 380, 300, -10, bend=30, opacity=.58, pairs=22)
        umbel(ctx, 262, 376, 224, 3, opacity=.42, seed=3)
        end = phone(ctx, 150, 134, 206, 0, android)
        cable(ctx, end, 0, [(150, 336), (188, 330), (232, 388)],
              gap=0 if connected else 34, size=1.15)
    return draw


def leaf(ctx):
    fern(ctx, 96, 262, 250, -16, bend=36, opacity=.96, pairs=21)
    umbel(ctx, 216, 262, 206, 6, opacity=.66, seed=6)


def movie(ctx):
    """Stands in for videos and photos we have no preview of."""
    rounded(ctx, 34, 44, 112, 92, 5)
    paint(ctx, .97)
    for i in range(5):
        for y in (50, 121):
            rounded(ctx, 42 + i * 20.4, y, 11, 9, 1.6)
            paint(ctx, .25)
    ctx.rectangle(40, 66, 100, 48)
    paint(ctx, .62)
    ctx.move_to(81, 76)
    ctx.line_to(81, 104)
    ctx.line_to(104, 90)
    ctx.close_path()
    paint(ctx, .97)


def icon():
    """A blue print on sunny yellow, in the shape macOS wants for icons."""
    size, inner = 1024, 824
    big = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    k = 4
    mask = Image.new("L", (size * k, size * k), 0)
    off = (size - inner) / 2
    n = 5.0  # a superellipse comes close to Apple's corner shape
    pts = []
    for i in range(1440):
        a = 2 * math.pi * i / 1440
        c, s = math.cos(a), math.sin(a)
        pts.append(((size / 2 + inner / 2 * math.copysign(abs(c) ** (2 / n), c)) * k,
                    (size / 2 + inner / 2 * math.copysign(abs(s) ** (2 / n), s)) * k))
    ImageDraw.Draw(mask).polygon(pts, fill=255)
    mask = mask.resize((size, size), Image.LANCZOS)

    y = np.linspace(0, 1, size)[:, None, None]
    yellow = np.array([255, 205, 84]) * (1 - y) + np.array([255, 189, 46]) * y
    face = Image.fromarray(np.broadcast_to(yellow, (size, size, 3))
                           .round().astype(np.uint8).copy(), "RGB").convert("RGBA")

    def picture(ctx):
        fern(ctx, 84, 200, 198, -19, bend=50, opacity=.99, pairs=13)
    art = print_(180, 196, picture, seed=21, margin=2, blur=.35).resize((494, 538), Image.LANCZOS)
    sheet = Image.new("RGBA", (534, 632), (255, 255, 255, 255))
    sheet.paste(art, (20, 20))
    layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    layer.paste(sheet, ((size - 534) // 2, (size - 632) // 2 + 4))
    layer = layer.rotate(7, Image.BICUBIC)
    shadow = Image.new("RGBA", (size, size), (120, 72, 0, 0))
    shadow.putalpha(layer.getchannel("A").filter(ImageFilter.GaussianBlur(16))
                    .point(lambda v: int(v * .42)))
    face.alpha_composite(shadow, (0, 14))
    face.alpha_composite(layer)
    big.paste(face, (0, 0), mask)
    big.save(OUT / "icon.png")
    big.save(OUT / "icon.icns", sizes=[(s, s) for s in (16, 32, 64, 128, 256, 512, 1024)])
    # Windows doesn't expect a margin.
    edge = (size - inner) // 2 - 12
    big.crop((edge, edge, size - edge, size - edge)).resize((256, 256), Image.LANCZOS) \
        .save(OUT / "icon.ico", sizes=[(s, s) for s in (16, 20, 24, 32, 40, 48, 64, 128, 256)])


def main():
    OUT.mkdir(exist_ok=True)
    for name, w, h, draw, seed in (
            ("start_phone", 368, 236, start_phone, 11),
            ("start_mac", 368, 236, start_mac, 12),
            ("start_android", 240, 236, start_android, 11),
            ("start_camera", 240, 236, start_camera, 16),
            ("start_pc", 240, 236, start_pc, 12),
            ("plug_in", 300, 372, plug_in(False), 13),
            ("plugged_in", 300, 372, plug_in(True), 13),
            ("plug_in_android", 300, 372, plug_in(False, android=True), 13),
            ("plugged_in_android", 300, 372, plug_in(True, android=True), 13),
            ("camera", 300, 372, camera_and_card, 17),
            ("leaf", 300, 250, leaf, 14),
            ("movie", 180, 180, movie, 15)):
        print_(w, h, draw, seed).save(OUT / f"{name}.jpg", quality=90, subsampling=0)
        print(name)
    icon()
    # Marks for the settings screen
    for name, size, line in (("arrow", (42, 27), [(5, 5), (21, 21), (37, 5)]),
                             ("check", (60, 60), [(12, 31), (25, 44), (48, 17)])):
        big = Image.new("RGBA", (size[0] * 4, size[1] * 4))
        pen = ImageDraw.Draw(big)
        points = [(x * 4, y * 4) for x, y in line]
        width = 26 if name == "arrow" else 34
        pen.line(points, fill=(16, 38, 59, 255), width=width, joint="curve")
        for x, y in points:
            r = width / 2
            pen.ellipse((x - r, y - r, x + r, y + r), fill=(16, 38, 59, 255))
        big.resize(size, Image.LANCZOS).save(OUT / f"{name}.png")


if __name__ == "__main__":
    main()

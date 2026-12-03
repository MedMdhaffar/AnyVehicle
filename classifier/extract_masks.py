"""Lift the Arabic lettering off the flattened reference photos as clean masks."""
import math

import cairo
from PIL import Image, ImageFilter, ImageOps

from rectify import PX_PER_MM, ROOT

# class: (box in mm, colour channel, threshold 0-255, is the lettering light?)
WORDS = {
    1: ((172, 16, 290, 92), 0, 132, True),
    2: ((172, 20, 293, 91), 1, 112, True),
    3: ((356, 27, 463, 88), 1, 165, True),
    4: ((241, 29, 434, 83), 1, 145, False),
}
UP = 4

# The police photo is too small to lift, so شرطة is traced over it with a
# slanted pen. Each stroke: (pen width in mm, cubic Bezier points in plate mm).
POLICE_BOX = (50, 26, 146, 86)
POLICE_STROKES = [
    # sheen without teeth, running into the reh tail
    (7.4, [(139, 61), (137, 65.5), (128, 64), (120, 64.5), (112, 65), (106, 67),
           (101, 67.5), (101, 73), (95, 79), (85, 77.5)]),
    # tah: loop, then the base line running left into the teh marbuta
    (6.0, [(83, 62), (86, 54), (92, 48), (96.5, 50), (101, 53), (96, 64),
           (84, 65.5), (79, 66), (75, 66.5), (71, 64.5)]),
    (6.4, [(77.5, 32), (78.5, 42), (80, 52), (82, 63)]),
    # teh marbuta loop
    (6.0, [(71, 64.5), (63, 63), (55, 57), (64, 46), (72, 49), (74, 58),
           (71, 64.5)]),
]
POLICE_DOTS = [(130.8, 42), (138.2, 42), (134.5, 35.8), (56.5, 34), (64.3, 33)]


def police_word():
    x0, y0, x1, y1 = POLICE_BOX
    k = PX_PER_MM
    surf = cairo.ImageSurface(cairo.FORMAT_A8, (x1 - x0) * k, (y1 - y0) * k)
    ctx = cairo.Context(surf)
    ctx.scale(k, k)
    ctx.translate(-x0, -y0)

    def nib(x, y, rx, ry):
        ctx.save()
        ctx.translate(x, y)
        ctx.rotate(math.radians(-50))
        ctx.scale(rx, ry)
        ctx.arc(0, 0, 1, 0, 2 * math.pi)
        ctx.restore()
        ctx.fill()

    for width, pts in POLICE_STROKES:
        for i in range(0, len(pts) - 1, 3):
            for step in range(161):
                t = step / 160
                c = ((1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t * t * (1 - t), t ** 3)
                x, y = (sum(a * p[j] for a, p in zip(c, pts[i:i + 4])) for j in (0, 1))
                nib(x, y, width / 2, width / 3)
    for x, y in POLICE_DOTS:
        ctx.move_to(x, y - 3.5)
        for dx, dy in ((3.5, 0), (0, 3.5), (-3.5, 0)):
            ctx.line_to(x + dx, y + dy)
        ctx.close_path()
        ctx.fill()
    surf.flush()
    size = surf.get_width(), surf.get_height()
    return Image.frombuffer("L", size, bytes(surf.get_data()), "raw", "L",
                            surf.get_stride(), 1)


def extract(cls):
    box, channel, threshold, light = WORDS[cls]
    img = Image.open(ROOT / f"references/rectified/class_{cls}.png")
    img = img.crop([v * PX_PER_MM for v in box]).split()[channel]
    if not light:
        img, threshold = ImageOps.invert(img), 255 - threshold
    size = img.size
    img = img.resize((size[0] * UP, size[1] * UP), Image.BICUBIC)
    img = img.filter(ImageFilter.GaussianBlur(5))
    img = img.point(lambda v: 255 if v > threshold else 0)
    # Blurring and re-thresholding the edge removes the photo's pixel steps.
    img = img.filter(ImageFilter.GaussianBlur(6)).point(lambda v: 255 if v > 127 else 0)
    return img.resize(size, Image.LANCZOS)


if __name__ == "__main__":
    for c in WORDS:
        extract(c).save(ROOT / f"assets/masks/word_class_{c}.png")
    police_word().save(ROOT / "assets/masks/word_class_5.png")

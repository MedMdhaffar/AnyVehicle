"""Render one clean, embossed plate image per class."""
import argparse
import json
import math
import random
import re

import cairo
from PIL import Image, ImageChops, ImageDraw, ImageFilter

from extract_masks import POLICE_BOX, WORDS
from glyphs import digit_width, draw_digit
from rectify import PX_PER_MM as K, ROOT, SIZE

WHITE, SILVER, RED = (236, 234, 228), (190, 192, 192), (206, 48, 40)
BLACK_INK, FLAG_RED = (34, 35, 40), (208, 32, 44)

# Positions are in mm, measured on the flattened reference photos. Bolt holes on
# classes 1, 4 and 6 are shifted sideways so they never cover a wide digit.
# groups: (capture group, "fixed" cells or "prop" spacing, anchor x, step)
#   fixed: first cell starts at x, next cell starts `step` further on
#   prop:  x is the left edge, or the right edge if the group is right-aligned
CLASSES = {
    1: dict(name="rental", pattern=r"([12]\d\d|300) ([1-9]\d{3})", sample="187 4563",
            bg=(0, 74, 142), ink=WHITE, border=(SILVER, 3.5, 5), y=20, h=69, w=40, s=10.2,
            groups=[("prop-right", 158, 8.5), ("prop", 302, 8)],
            holes=[(12, 43.5), (499, 42.5)], text="{0} تونس {1}"),
    2: dict(name="normal", pattern=r"([12]\d\d|300) ([1-9]\d{3})", sample="245 7936",
            bg=(26, 25, 26), ink=WHITE, border=(SILVER, 4.5, 9), y=23, h=64, w=38, s=8.6,
            groups=[("fixed", 29, 46), ("fixed", 310, 45.6)],
            holes=[(14, 48), (503, 49)], text="{0} تونس {1}"),
    3: dict(name="rs_fcr", pattern=r"(\d{6})", sample="186392",
            bg=(38, 39, 43), ink=(245, 245, 243), border=(SILVER, 3.8, 5),
            y=18, h=77, w=33.5, s=11.2, groups=[("fixed", 58, 41)],
            holes=[(20, 50), (499, 43)], text="{0} ن ت"),
    4: dict(name="garde_nationale", pattern=r"(\d{5})", sample="20846",
            bg=(238, 238, 236), ink=BLACK_INK, border=(BLACK_INK, 3.6, 11),
            y=24, h=64, w=36.5, s=6.8, tick=6, groups=[("fixed", 15, 46)],
            holes=[(102.3, 52), (443, 51)], flag=True, text="{0} الحرس الوطني"),
    5: dict(name="police", pattern=r"(\d{5})", sample="17259",
            bg=(226, 229, 229), ink=(28, 28, 30), border=None,
            y=21, h=71, w=37.5, s=8.2, groups=[("fixed", 240, 49.5)],
            holes=[(498, 54)], text="شرطة {0}"),
    6: dict(name="official", pattern=r"(\d\d)-(\d{6})", sample="15-203947",
            bg=(243, 242, 238), ink=RED, border=(RED, 2.8, 9),
            y=22, h=64.5, w=42, s=8.8, tick=7,
            groups=[("prop-right", 113, 10), ("fixed", 187, 51)], dash=(135.8, 48.5, 28.5, 10),
            holes=[(12, 51), (498, 45)], text="{0}-{1}"),
}


def canvas(draw):
    """Rasterise a cairo drawing (in mm) to a mask at full plate size."""
    surf = cairo.ImageSurface(cairo.FORMAT_A8, *SIZE)
    ctx = cairo.Context(surf)
    ctx.scale(K, K)
    draw(ctx)
    surf.flush()
    return Image.frombuffer("L", SIZE, bytes(surf.get_data()), "raw", "L",
                            surf.get_stride(), 1)


def soften(mask, mm=0.7):
    """Round corners slightly, the way pressed metal does."""
    mask = mask.filter(ImageFilter.GaussianBlur(mm * K))
    return mask.point(lambda v: max(0, min(255, int((v - 127.5) * 6 + 127.5))))


def rounded(ctx, inset, radius):
    x0, y0, x1, y1 = inset, inset, 520 - inset, 110 - inset
    r = max(radius - inset, 1.5)
    ctx.new_sub_path()
    for cx, cy, a in ((x1 - r, y0 + r, -90), (x1 - r, y1 - r, 0),
                      (x0 + r, y1 - r, 90), (x0 + r, y0 + r, 180)):
        ctx.arc(cx, cy, r, math.radians(a), math.radians(a + 90))
    ctx.close_path()


def parse(cls, value):
    match = re.fullmatch(CLASSES[cls]["pattern"], value)
    if not match:
        raise ValueError(f"{value!r} is not a valid class {cls} number")
    return match.groups()


def digit_boxes(cls, value):
    """Return (digit, x, y, width, height) in mm for every digit."""
    spec, boxes = CLASSES[cls], []
    w, s = spec["w"], spec["s"]
    for digits, (mode, x, step) in zip(parse(cls, value), spec["groups"]):
        widths = [digit_width(d, w, s) for d in digits]
        if mode == "prop-right":
            x -= sum(widths) + step * (len(digits) - 1)
        for d, dw in zip(digits, widths):
            offset = (w - dw) / 2 if mode == "fixed" else 0
            boxes.append((d, x + offset, spec["y"], dw, spec["h"]))
            x += step if mode == "fixed" else dw + step
    return boxes


def word_mask(cls):
    layer = Image.new("L", SIZE, 0)
    if cls != 6:
        box = POLICE_BOX if cls == 5 else WORDS[cls][0]
        layer.paste(Image.open(ROOT / f"assets/masks/word_class_{cls}.png"),
                    (box[0] * K, box[1] * K))
    return layer


def ink_mask(cls, value):
    spec = CLASSES[cls]

    def draw(ctx):
        for d, x, y, _, h in digit_boxes(cls, value):
            draw_digit(ctx, d, x, y, spec["w"], h, spec["s"], spec.get("tick", 0))
        if "dash" in spec:
            ctx.rectangle(*spec["dash"])
            ctx.fill()

    return ImageChops.lighter(soften(canvas(draw)), word_mask(cls))


def emboss(img, mask, depth, strength):
    """Light the edges of a raised mask from the top left."""
    soft = mask.filter(ImageFilter.GaussianBlur(depth * K))
    d = max(1, round(depth * K))
    a, b = ImageChops.offset(soft, d, d), ImageChops.offset(soft, -d, -d)
    for edge, colour in ((ImageChops.subtract(b, a), 255), (ImageChops.subtract(a, b), 0)):
        edge = edge.point(lambda v: int(v * strength))
        img.paste((colour,) * 3, (0, 0), edge)


def draw_flag(img):
    """Red band with the Tunisian disc, crescent and star (National Guard)."""
    def band(ctx):
        ctx.rectangle(437.5, 0, 83, 110)
        ctx.clip()
        rounded(ctx, 0, 11)
        ctx.fill()

    def field(ctx):
        ctx.rectangle(437.5, 5, 64, 100)
        ctx.fill()
        rounded(ctx, 5, 13)
        ctx.clip()
        ctx.rectangle(480, 5, 34, 100)
        ctx.fill()

    def disc(ctx):
        ctx.arc(474, 55.5, 27, 0, 2 * math.pi)
        ctx.fill()

    def crescent(ctx):
        ctx.arc(474, 55.5, 22, 0, 2 * math.pi)
        ctx.fill()
        ctx.set_operator(cairo.OPERATOR_CLEAR)
        ctx.arc(484.1, 55.5, 21.1, 0, 2 * math.pi)
        ctx.fill()

    def star(ctx):
        for i in range(10):
            r, a = (11, 4.6)[i % 2], math.radians(-90 + 36 * i)
            ctx.line_to(484.5 + r * math.cos(a), 54.5 + r * math.sin(a))
        ctx.fill()

    raised = Image.new("L", SIZE, 0)
    for shape, colour in ((band, (238, 238, 236)), (field, FLAG_RED), (disc, (240, 240, 238)),
                          (crescent, FLAG_RED), (star, FLAG_RED)):
        mask = canvas(shape)
        img.paste(colour, (0, 0), mask)
        if shape is disc:
            raised = mask
    emboss(img, raised, 0.4, 0.35)


def draw_holes(img, holes):
    draw = ImageDraw.Draw(img)
    for x, y in holes:
        for r, c in ((3.1, (120, 122, 124)), (2.6, (206, 207, 206)), (1.2, (70, 70, 72))):
            draw.ellipse([(x - r) * K, (y - r) * K, (x + r) * K, (y + r) * K], fill=c)


def render(cls, value, seed=0):
    """Return (RGBA plate, ink mask). Outside the rounded corners is transparent."""
    spec = CLASSES[cls]
    radius = spec["border"][2] if spec["border"] else 4
    img = Image.new("RGB", SIZE, spec["bg"])
    # Very gentle light falloff plus fine paint grain, repeatable by seed.
    light = Image.linear_gradient("L").rotate(90).resize(SIZE).point(lambda v: v // 24)
    img = ImageChops.subtract(img, Image.merge("RGB", [light] * 3))
    rng = random.Random(seed)
    grain = Image.frombytes("L", (SIZE[0] // 2, SIZE[1] // 2),
                            rng.randbytes(SIZE[0] * SIZE[1] // 4))
    grain = grain.resize(SIZE, Image.BICUBIC).point(lambda v: v // 36)
    img = ImageChops.add(img, Image.merge("RGB", [grain] * 3), offset=-3)

    if spec["border"]:
        colour, thick, _ = spec["border"]

        def rim(ctx):
            ctx.set_fill_rule(cairo.FILL_RULE_EVEN_ODD)
            rounded(ctx, 0, radius)
            rounded(ctx, thick, radius)
            ctx.fill()

        mask = canvas(rim)
        img.paste(colour, (0, 0), mask)
        emboss(img, mask, 0.5, 0.45)
    if spec.get("flag"):
        draw_flag(img)

    ink = ink_mask(cls, value)
    img.paste(spec["ink"], (0, 0), ink)
    emboss(img, ink, 0.5, 0.5)
    draw_holes(img, spec["holes"])

    img.putalpha(canvas(lambda ctx: (rounded(ctx, 0, radius), ctx.fill())))
    return img, ink


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(ROOT / "samples"))
    out = parser.parse_args().out
    records = []
    for cls, spec in CLASSES.items():
        img, ink = render(cls, spec["sample"], seed=cls)
        stem = f"class_{cls}_{spec['name']}"
        size = (SIZE[0] // 2, SIZE[1] // 2)
        img.resize(size, Image.LANCZOS).save(f"{out}/{stem}.png")
        ink.resize(size, Image.LANCZOS).save(f"{out}/{stem}_mask.png")
        records.append(dict(file=f"{stem}.png", mask=f"{stem}_mask.png", class_id=cls,
                            class_name=spec["name"],
                            text=spec["text"].format(*parse(cls, spec["sample"]))))
    with open(f"{out}/labels.json", "w", encoding="utf-8") as f:
        json.dump(records, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()

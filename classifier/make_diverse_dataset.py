"""Render varied category training crops using Pillow and the existing Arabic masks.

Run from classifier/: python make_diverse_dataset.py --out dataset-diverse
Does not overwrite the original dataset. Designs remain synthetic approximations.
"""
from __future__ import annotations

import argparse
from functools import lru_cache
import io
import json
import math
from pathlib import Path
import random

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent
CLASSES = ("rental", "normal", "rs_fcr", "garde_nationale", "police", "official")
FONT_FILES = [Path("/usr/share/fonts/truetype") / name for name in (
    "dejavu/DejaVuSans.ttf", "dejavu/DejaVuSans-Bold.ttf",
    "dejavu/DejaVuSansCondensed.ttf", "dejavu/DejaVuSansMono.ttf",
    "liberation2/LiberationSans-Regular.ttf", "liberation2/LiberationSans-Bold.ttf",
    "liberation2/LiberationMono-Regular.ttf",
)]
FONT_FILES = [p for p in FONT_FILES if p.is_file()]


@lru_cache(maxsize=64)
def font(path):
    return ImageFont.truetype(str(path), 160)


@lru_cache(maxsize=5)
def word_mask(class_id):
    with Image.open(ROOT / "dataset/assets/masks" / f"word_class_{class_id}.png") as image:
        return image.convert("L").copy()


def paste_mask(image, mask, box, colour):
    x, y, w, h = map(round, box)
    image.paste(colour, (x, y), mask.resize((max(1, w), max(1, h)), Image.Resampling.LANCZOS))


def draw_digits(image, text, box, colour, face, rng):
    # Fonts vary independently of class, preventing a font-to-category shortcut.
    bounds = face.getbbox(text)
    mask = Image.new("L", (bounds[2] - bounds[0] + 8, bounds[3] - bounds[1] + 8))
    ImageDraw.Draw(mask).text((4 - bounds[0], 4 - bounds[1]), text, font=face, fill=255,
                             stroke_width=rng.choice((0, 0, 1)))
    paste_mask(image, mask, box, colour)


def render(class_id, rng):
    if not FONT_FILES:
        raise RuntimeError("Install DejaVu or Liberation TrueType fonts before rendering")
    w, h = 1040, 220
    dark = tuple(rng.randint(0, 48) for _ in range(3))
    light = tuple(rng.randint(190, 255) for _ in range(3))
    if class_id == 1:
        background, ink = (rng.randint(0, 30), rng.randint(35, 100), rng.randint(110, 210)), light
    elif class_id in (2, 3):
        background, ink = dark, light
    else:
        base = rng.randint(190, 250)
        background = (base, base, base)
        ink = (rng.randint(110, 220), rng.randint(0, 65), rng.randint(0, 65)) if class_id == 6 else dark
    image = Image.new("RGB", (w, h), background)
    draw = ImageDraw.Draw(image)
    if rng.random() < 0.7:
        draw.rectangle((4, 4, w - 5, h - 5), outline=ink if class_id >= 4 else light,
                       width=rng.randint(2, 9))
    face = font(rng.choice(FONT_FILES))
    y, height = rng.randint(28, 60), rng.randint(112, 150)
    if class_id in (1, 2):
        # Include 1/2-digit registrations and series missing from the original data.
        series = str(rng.randint(1, 300))
        digits = str(rng.randint(1, 9999))
        left_w = min(285, 80 * len(series)) * rng.uniform(0.8, 1.0)
        right_w = min(330, 82 * len(digits)) * rng.uniform(0.85, 1.0)
        marker_x = rng.randint(340, 400)
        draw_digits(image, series, (marker_x - left_w - 25, y, left_w, height), ink, face, rng)
        paste_mask(image, word_mask(class_id), (marker_x, rng.randint(35, 65), rng.randint(210, 260),
                                               rng.randint(95, 145)), ink)
        draw_digits(image, digits, (690, y, right_w, height), ink, face, rng)
        text = f"{series} تونس {digits}"
    elif class_id == 3:
        text = str(rng.randint(100000, 999999))
        draw_digits(image, text, (rng.randint(30, 90), y, rng.randint(510, 640), height), ink, face, rng)
        paste_mask(image, word_mask(3), (rng.randint(755, 805), rng.randint(45, 70),
                                        rng.randint(145, 200), rng.randint(80, 125)), ink)
        text += " ن ت"
    elif class_id == 4:
        text = str(rng.randint(10000, 99999))
        draw_digits(image, text, (20, y, rng.randint(360, 430), height), ink, face, rng)
        paste_mask(image, word_mask(4), (480, rng.randint(50, 75), rng.randint(320, 370),
                                        rng.randint(75, 115)), ink)
        draw.rectangle((900, 4, 1035, 215), fill=(195, 25, 30))
        draw.ellipse((920, 65, 1018, 163), fill="white")
        draw.ellipse((937, 82, 997, 146), fill=(195, 25, 30))
        draw.ellipse((950, 77, 1009, 143), fill="white")
        points = [(984 + (23 if i % 2 == 0 else 10) * math.cos(-math.pi / 2 + i * math.pi / 5),
                   114 + (23 if i % 2 == 0 else 10) * math.sin(-math.pi / 2 + i * math.pi / 5)) for i in range(10)]
        draw.polygon(points, fill=(195, 25, 30))
        text += " الحرس الوطني"
    elif class_id == 5:
        text = str(rng.randint(10000, 99999))
        paste_mask(image, word_mask(5), (rng.randint(45, 100), rng.randint(35, 60),
                                        rng.randint(200, 300), rng.randint(105, 150)), ink)
        draw_digits(image, text, (470, y, rng.randint(440, 530), height), ink, face, rng)
        text = "شرطة " + text
    else:
        text = f"{rng.randint(1, 23):02d}-{rng.randint(100000, 999999)}"
        draw_digits(image, text, (25, y, rng.randint(925, 990), height), ink, face, rng)
    # Exposure gradients and mild dirt apply to every category.
    shadow = rng.uniform(0.1, 0.25)
    gradient = Image.linear_gradient("L").resize(image.size).point(lambda v: int(v * shadow))
    image.paste((rng.randint(0, 40),) * 3, (0, 0), gradient)
    # Background hue is independent of the label, including blue, red and yellow.
    margin_x, margin_y = rng.randint(0, 140), rng.randint(0, 65)
    canvas = Image.new("RGB", (w + 2 * margin_x, h + 2 * margin_y), tuple(rng.randint(0, 255) for _ in range(3)))
    canvas.paste(image, (margin_x, margin_y))
    canvas = canvas.rotate(rng.uniform(-6, 6), resample=Image.Resampling.BICUBIC,
                           expand=True, fillcolor=canvas.getpixel((0, 0)))
    # Independent scales preserve resolution variation; do not erase the marker.
    width = rng.randint(140, 460)
    ratio = rng.uniform(3.0, 5.2)
    canvas = canvas.resize((width, round(width / ratio)), Image.Resampling.LANCZOS)
    canvas = ImageEnhance.Brightness(canvas).enhance(rng.uniform(0.55, 1.25))
    canvas = ImageEnhance.Contrast(canvas).enhance(rng.uniform(0.65, 1.4))
    if rng.random() < 0.4:
        canvas = canvas.filter(ImageFilter.GaussianBlur(rng.uniform(0.2, 0.8)))
    buffer = io.BytesIO()
    canvas.save(buffer, format="JPEG", quality=rng.randint(35, 95))
    buffer.seek(0)
    with Image.open(buffer) as decoded:
        return decoded.convert("RGB"), text


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "dataset-diverse")
    parser.add_argument("--per-class", type=int, default=2000)
    parser.add_argument("--seed", type=int, default=20261202)
    args = parser.parse_args()
    if args.per_class < 1:
        parser.error("--per-class must be positive")
    if args.out.exists() and any(args.out.iterdir()):
        parser.error("output folder must be empty; preserve existing datasets")
    args.out.mkdir(parents=True, exist_ok=True)
    rows = []
    for class_id, name in enumerate(CLASSES, 1):
        folder = args.out / "images" / name
        folder.mkdir(parents=True)
        for index in range(args.per_class):
            seed = args.seed + class_id * 1_000_000 + index
            image, text = render(class_id, random.Random(seed))
            path = folder / f"{index:05d}.png"
            image.save(path, compress_level=1)
            rows.append({"image": str(path.relative_to(args.out)), "class_id": class_id,
                         "class_name": name, "text_ar": text, "group": f"diverse:{class_id}:{index}",
                         "render_seed": seed})
        print(f"rendered {name}: {args.per_class}", flush=True)
    (args.out / "labels.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2))
    (args.out / "generation.json").write_text(json.dumps({"seed": args.seed,
        "per_class": args.per_class, "fonts": [str(p) for p in FONT_FILES],
        "limitations": "Arabic masks remain fixed; fonts and layouts are synthetic approximations. Real validation is required."}, indent=2))


if __name__ == "__main__":
    main()

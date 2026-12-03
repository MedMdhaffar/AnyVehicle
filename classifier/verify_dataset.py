"""Double-check a generated dataset: labels, balance, files and pixels.

The label rules below are written out again on purpose rather than imported
from the generator, so a mistake there cannot hide here. Every image is then
read back digit by digit: each digit position is compared with all ten digit
shapes (seen through the same camera) and the labelled digit must match best.

    python3 src/verify_dataset.py dataset
"""
import argparse
import json
import math
import re
import sys
from collections import Counter
from multiprocessing import Pool
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageStat

import camera
import render
from glyphs import digit_width, draw_digit

NAMES = {1: "rental", 2: "normal", 3: "rs_fcr", 4: "garde_nationale", 5: "police",
         6: "official"}
TEXT_AR = {1: r"(\d{3}) تونس (\d{4})", 2: r"(\d{3}) تونس (\d{4})", 3: r"(\d{6}) ن ت",
           4: r"(\d{5}) الحرس الوطني", 5: r"شرطة (\d{5})", 6: r"(\d{2})-(\d{6})"}
TEXT_FR = {1: r"(\d{3}) TU (\d{4})", 2: r"(\d{3}) TU (\d{4})", 3: r"(\d{6}) RS",
           4: r"(\d{5}) Garde Nationale", 5: r"Police (\d{5})", 6: r"(\d{2})-(\d{6})"}
LIMITS = {1: [(100, 300), (1000, 9999)], 2: [(100, 300), (1000, 9999)],
          3: [(100000, 999999)], 4: [(10000, 99999)], 5: [(10000, 99999)],
          6: [(1, 23), (100000, 999999)]}
KEYS = {"image", "class_id", "class_name", "text_ar", "text_fr", "description"}
ORIGIN = (camera.PLATE_AT[0] / 16, camera.PLATE_AT[1] / 16)   # plate corner, px
SCALE = camera.PX_PER_MM

_TEMPLATES = {}


def template(cls, digit, x_mm):
    """One digit alone on its plate colour, seen through the camera (no noise)."""
    key = (cls, digit, round(x_mm, 3))
    if key not in _TEMPLATES:
        spec = render.CLASSES[cls]
        ink = render.soften(render.canvas(lambda ctx: draw_digit(
            ctx, digit, x_mm, spec["y"], spec["w"], spec["h"], spec["s"], spec.get("tick", 0))))
        plate = Image.new("RGB", ink.size, spec["bg"])
        plate.paste(spec["ink"], (0, 0), ink)
        plate.putalpha(255)
        _TEMPLATES[key] = camera.expose(camera.compose(plate)).convert("L")
    return _TEMPLATES[key]


def slots(cls, parts):
    """(label digit, its x in mm, its width, layout mode, region in px) per digit."""
    spec = render.CLASSES[cls]
    modes = [mode for part, (mode, _, _) in zip(parts, spec["groups"]) for _ in part]
    out = []
    for (d, x, y, dw, h), mode in zip(render.digit_boxes(cls, " ".join(parts) if cls in (1, 2)
                                                         else "-".join(parts)), modes):
        box = (math.floor(ORIGIN[0] + (x - 2) * SCALE), math.floor(ORIGIN[1] + (y - 2) * SCALE),
               math.ceil(ORIGIN[0] + (x + dw + 2) * SCALE), math.ceil(ORIGIN[1] + (y + h + 2) * SCALE))
        out.append((d, x, dw, mode, box))
    return out


def read_digits(cls, parts, image):
    """Best-matching digit and its lead over the runner-up, for every position."""
    spec = render.CLASSES[cls]
    gray = image.convert("L")
    result = []
    for d, x, dw, mode, box in slots(cls, parts):
        crop = gray.crop(box)
        errors = {}
        for alt in "0123456789":
            aw = digit_width(alt, spec["w"], spec["s"])
            ax = {"fixed": x + (dw - aw) / 2, "prop": x, "prop-right": x + dw - aw}[mode]
            diff = ImageChops.difference(crop, template(cls, alt, ax).crop(box))
            errors[alt] = ImageStat.Stat(diff).mean[0]
        ranked = sorted(errors, key=errors.get)
        lead = errors[ranked[1]] - errors[ranked[0]]
        result.append((d, ranked[0], lead if ranked[0] == d else errors[ranked[0]] - errors[d]))
    return result


def check_record(args):
    """All checks for one record that need its image. Returns a list of problems."""
    root, rec, parts = args
    path = root / rec["image"]
    try:
        image = Image.open(path)
        image.load()
    except (OSError, ValueError) as e:
        return [f"{rec['image']}: cannot open ({e})"], []
    problems = []
    if image.size != camera.SIZE or image.mode != "RGB":
        problems.append(f"{rec['image']}: size {image.size} mode {image.mode}")
        return problems, []
    reads = read_digits(rec["class_id"], parts, image)
    for pos, (want, got, lead) in enumerate(reads):
        if got != want:
            problems.append(f"{rec['image']}: digit {pos + 1} reads {got}, label says {want}")
    return problems, [lead for _, _, lead in reads]


def check_labels(records, per_class):
    """Checks on the JSON alone. Returns (problems, parsed digit groups per record)."""
    problems, parsed, seen = [], [], set()
    for i, r in enumerate(records):
        where = f"record {i} ({r.get('image')})"
        if set(r) != KEYS:
            problems.append(f"{where}: keys {sorted(r)}")
            parsed.append(None)
            continue
        cls = r["class_id"]
        if cls not in NAMES or r["class_name"] != NAMES[cls]:
            problems.append(f"{where}: class {cls} / {r['class_name']}")
            parsed.append(None)
            continue
        ar = re.fullmatch(TEXT_AR[cls], r["text_ar"])
        fr = re.fullmatch(TEXT_FR[cls], r["text_fr"])
        if not ar or not fr or ar.groups() != fr.groups():
            problems.append(f"{where}: text_ar {r['text_ar']!r} / text_fr {r['text_fr']!r}")
            parsed.append(None)
            continue
        parts = ar.groups()
        for value, (lo, hi), part in zip(map(int, parts), LIMITS[cls], parts):
            if not lo <= value <= hi or (part[0] == "0" and lo >= 10 ** (len(part) - 1)):
                problems.append(f"{where}: {part} outside {lo}-{hi}")
        if any(p not in r["description"] for p in parts):
            problems.append(f"{where}: description does not contain {parts}")
        if not r["image"].startswith(f"images/class_{cls}_{NAMES[cls]}/"):
            problems.append(f"{where}: image is not in its class folder")
        key = (cls, parts)
        if key in seen:
            problems.append(f"{where}: duplicate number {parts}")
        seen.add(key)
        parsed.append(parts)
    counts = Counter(r.get("class_id") for r in records)
    for cls in NAMES:
        if counts[cls] != per_class:
            problems.append(f"class {cls}: {counts[cls]} images, expected {per_class}")
    paths = [r.get("image") for r in records]
    if len(set(paths)) != len(paths):
        problems.append("duplicate image paths in labels.json")
    return problems, parsed


def randomness(records, parsed):
    """Per class: share of rising neighbours, consecutive runs, digit spread."""
    lines = []
    for cls in NAMES:
        values = [int("".join(p)) for r, p in zip(records, parsed) if p and r["class_id"] == cls]
        if len(values) < 2:
            continue
        rising = sum(b > a for a, b in zip(values, values[1:])) / (len(values) - 1)
        steps = sum(b == a + 1 for a, b in zip(values, values[1:]))
        last = Counter(v % 10 for v in values)
        spread = max(abs(last[d] / len(values) - 0.1) for d in range(10))
        lines.append(f"  class {cls}: rising neighbours {rising:.1%} (random is about 50%), "
                     f"+1 steps {steps}, last-digit share off by at most {spread:.1%}")
    return lines


def sheet(root, records, path, per_class=8):
    """A visual spot-check: random images per class at 3x with their French text."""
    import random
    rng = random.Random(1)
    rows = [rng.sample([r for r in records if r["class_id"] == c], per_class) for c in NAMES]
    w, h = camera.SIZE[0] * 3, camera.SIZE[1] * 3
    out = Image.new("RGB", (per_class * (w + 8), len(rows) * (h + 22)), "white")
    draw = ImageDraw.Draw(out)
    for i, row in enumerate(rows):
        for j, rec in enumerate(row):
            img = Image.open(root / rec["image"]).resize((w, h), Image.NEAREST)
            out.paste(img, (j * (w + 8), i * (h + 22)))
            draw.text((j * (w + 8) + 2, i * (h + 22) + h + 4), rec["text_fr"], fill="black")
    out.save(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("dataset", nargs="?", default=str(render.ROOT / "dataset"))
    parser.add_argument("--per-class", type=int, default=10000)
    parser.add_argument("--workers", type=int, default=None)
    parser.add_argument("--sheet", help="also save a spot-check image here")
    args = parser.parse_args()
    root = Path(args.dataset)

    records = json.loads((root / "labels.json").read_text(encoding="utf-8"))
    problems, parsed = check_labels(records, args.per_class)
    on_disk = {p.relative_to(root).as_posix() for p in (root / "images").rglob("*") if p.is_file()}
    listed = {r.get("image") for r in records}
    problems += [f"{p}: listed in labels.json but missing" for p in sorted(listed - on_disk)]
    problems += [f"{p}: on disk but not in labels.json" for p in sorted(on_disk - listed)]

    jobs = [(root, r, p) for r, p in zip(records, parsed) if p and r["image"] in on_disk]
    leads = []
    with Pool(args.workers) as pool:
        for found, lead in pool.imap(check_record, jobs, chunksize=64):
            problems += found
            leads += lead

    print(f"records: {len(records)}  images on disk: {len(on_disk)}  images read: {len(jobs)}")
    print("per class:", dict(sorted(Counter(r.get("class_id") for r in records).items())))
    if leads:
        leads.sort()
        print(f"digits read: {len(leads)}  smallest lead of the labelled digit: {leads[0]:.2f}  "
              f"1st percentile: {leads[len(leads) // 100]:.2f}  median: {leads[len(leads) // 2]:.2f}")
    print("number order and spread:")
    print("\n".join(randomness(records, parsed)))
    if args.sheet:
        sheet(root, records, args.sheet)
        print(f"spot-check sheet: {args.sheet}")
    if problems:
        print(f"\nFAILED: {len(problems)} problem(s)")
        print("\n".join(problems[:50]))
        sys.exit(1)
    print("\nALL CHECKS PASSED")


if __name__ == "__main__":
    main()

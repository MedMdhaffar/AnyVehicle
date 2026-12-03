"""Generate the Tunisian plate dataset: the same number of images per class.

Only the numbers change. Every plate keeps its class design and goes through
the same simulated roadside camera (see camera.py), as if seen from about 10 m.

    python3 src/make_dataset.py                          # 10,000 per class
    python3 src/make_dataset.py --per-class 64 --out /tmp/trial

Output: <out>/images/class_<id>_<name>/<name>_<n>.png and <out>/labels.json
(a JSON array, one plate per line).
"""
import argparse
import json
import os
import random
import sys
import time
from multiprocessing import Pool
from pathlib import Path

import camera
import render
from labels import make_labels
from plate_numbers import unique_numbers

SEED = 2026


def plan(per_class, seed=SEED):
    """Pick the numbers and build every label, class by class."""
    rng = random.Random(seed)
    records = []
    for cls in sorted(render.CLASSES):
        name = render.CLASSES[cls]["name"]
        for k, number in enumerate(unique_numbers(cls, per_class, rng), 1):
            text_ar, text_fr, description = make_labels(cls, number)
            records.append({"image": f"images/class_{cls}_{name}/{name}_{k:05d}.png",
                            "class_id": cls, "class_name": name, "text_ar": text_ar,
                            "text_fr": text_fr, "description": description,
                            "_number": number})
    return records


def make_frame(job):
    """Render one H.264 frame worth of plates, photograph them and save the PNGs."""
    index, out, items = job
    plates = (render.render(cls, number, seed=cls)[0] for cls, number, _ in items)
    for (_, _, path), image in zip(items, camera.capture(plates, seed=SEED + index)):
        image.save(out / path)
    return len(items)


def write_labels(records, path):
    lines = (json.dumps({k: v for k, v in r.items() if not k.startswith("_")},
                        ensure_ascii=False) for r in records)
    path.write_text("[\n" + ",\n".join(lines) + "\n]\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--per-class", type=int, default=10000)
    parser.add_argument("--out", default=str(render.ROOT / "dataset"))
    parser.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 2))
    args = parser.parse_args()
    if args.per_class < 1:
        sys.exit("--per-class must be at least 1")
    out = Path(args.out)
    if out.exists() and any(out.iterdir()):
        sys.exit(f"{out} is not empty; remove it or choose another --out")

    records = plan(args.per_class)
    for cls, spec in render.CLASSES.items():
        (out / "images" / f"class_{cls}_{spec['name']}").mkdir(parents=True, exist_ok=True)
    items = [(r["class_id"], r["_number"], r["image"]) for r in records]
    jobs = [(i, out, items[s:s + camera.PER_FRAME])
            for i, s in enumerate(range(0, len(items), camera.PER_FRAME))]

    start, done, step = time.time(), 0, max(1, len(jobs) // 20)
    with Pool(args.workers) as pool:
        for k, count in enumerate(pool.imap_unordered(make_frame, jobs), 1):
            done += count
            if k % step == 0 or k == len(jobs):
                print(f"{done}/{len(items)} images  {time.time() - start:.0f}s", flush=True)
    write_labels(records, out / "labels.json")
    print(f"wrote {len(records)} labels to {out / 'labels.json'}")


if __name__ == "__main__":
    main()

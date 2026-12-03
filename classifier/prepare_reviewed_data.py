"""Recover existing human reviews, keeping a different recording out of training."""
import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import json
from pathlib import Path
import sqlite3
from urllib.parse import urlparse

from PIL import Image

from plate_classifier.deploy.labels import to_model_class


def record(image, label, run, track, previous):
    with Image.open(image) as im:
        im = im.convert("RGB")
        digest = hashlib.sha256(str(im.size).encode() + im.tobytes()).hexdigest()
    return {"image": str(image.resolve()), "class_name": to_model_class(label),
            "group": f"{run}:{track}", "human_verified": True,
            "label_source": "existing_manual_review", "previous_prediction": previous,
            "pixel_sha256": digest}


def prepare(csv_path, historical_run, holdout_run, out):
    historical, skipped = [], Counter()
    with csv_path.open(encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            if row["domain"] != "plate_category" or row["run_id"] != historical_run.name:
                continue
            predicted, correction, verdict = row["predicted_label"], row["correct_label"], row["review_verdict"]
            if verdict == "TRUE":
                truth = predicted
            elif verdict == "FALSE" and correction and correction != predicted:
                truth = correction
            else:
                skipped["contradictory_or_unreviewed"] += 1
                continue
            filename = Path(urlparse(row["crop_reference"]).path.rstrip("/")).name
            image = historical_run / "evaluation-images" / filename
            if not image.is_file():
                skipped["missing_historical_crop"] += 1
                continue
            historical.append(record(image, truth, row["run_id"], row["track_id"], predicted))

    holdout = []
    database = holdout_run / "evaluation.sqlite3"
    with sqlite3.connect(database.resolve().as_uri() + "?mode=ro&immutable=1", uri=True) as connection:
        for payload, verdict, correction in connection.execute(
            "SELECT e.payload,r.verdict,r.correct_label FROM evidence e JOIN reviews r ON r.id=e.id"
        ):
            row = json.loads(payload)
            if row.get("domain") != "plate_category":
                continue
            predicted = row.get("predicted_label")
            truth = predicted if verdict == "TRUE" else correction if verdict == "FALSE" and correction != predicted else None
            image = holdout_run / "evaluation-images" / (row.get("image") or "")
            if truth and image.is_file():
                holdout.append(record(image, truth, holdout_run.name, row["track_id"], predicted))
    # Reject contradictory labels and collapse exact duplicate pixels before splitting.
    seen = {}
    clean = []
    for row in historical:
        digest = row["pixel_sha256"]
        if digest in seen:
            if seen[digest]["class_name"] != row["class_name"]:
                raise ValueError("historical reviews contradict each other for identical pixels")
            skipped["duplicate_historical_pixels"] += 1
            continue
        seen[digest] = row
        clean.append(row)
    if any(r["pixel_sha256"] in seen for r in holdout):
        raise ValueError("test recording contains duplicate historical pixels; choose another recording")
    groups = defaultdict(list)
    for row in clean:
        groups[row["group"]].append(row)
    by_class = defaultdict(list)
    for group, rows in groups.items():
        if len({r["class_name"] for r in rows}) != 1:
            raise ValueError(f"contradictory categories within vehicle group {group}")
        by_class[rows[0]["class_name"]].append(group)
    parts = {"train": [], "val": [], "test": holdout}
    for label, units in by_class.items():
        units.sort(key=lambda group: hashlib.sha256(group.encode()).hexdigest())
        n_val = max(1, round(len(units) * 0.25)) if len(units) > 1 else 0
        for index, group in enumerate(units):
            parts["val" if index < n_val else "train"].extend(groups[group])
    out.mkdir(parents=True, exist_ok=True)
    for name, rows in parts.items():
        (out / f"{name}.json").write_text(json.dumps(rows, indent=2))
    summary = {"counts": {name: dict(Counter(r["class_name"] for r in rows)) for name, rows in parts.items()},
               "skipped": dict(skipped), "historical_run": str(historical_run.resolve()),
               "holdout_run": str(holdout_run.resolve()),
               "limitations": "Tiny rare-class support. Test recording contains only observed categories; "
                               "no claim about rental or National Guard. Same-camera/vehicle independence beyond run IDs is unverified."}
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evaluation-csv", type=Path, required=True)
    parser.add_argument("--historical-run", type=Path, required=True)
    parser.add_argument("--holdout-run", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    prepare(args.evaluation_csv, args.historical_run, args.holdout_run, args.out)

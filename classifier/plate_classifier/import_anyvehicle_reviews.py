"""Turn AnyVehicle's human-reviewed plate crops into labelled JSON for training and testing.

Two sources (use either or both):

1. Console evaluation export (the CSV behind the README's plate-category metrics):
   columns run_id, track_id, domain, predicted_label, correct_label, review_verdict,
   crop_reference. Only domain == "plate_category" rows are used. Ground truth is
   predicted_label for TRUE reviews and correct_label for FALSE ones; FALSE rows
   whose correction equals the prediction are contradictory and skipped.
   crop_reference is a console URL path (/api/t1/evaluation/runs/<run>/images/<id>),
   downloaded from --console-url, or a local file path.

2. ReviewStore folders (vehicle/recognition/plate/data_capture.py), e.g.
   <run_dir>/plate-evidence: crops/<sample_id>.jpg, predictions.jsonl, reviews.jsonl.
   Uses reviews with human_verified=true and an action other than "skipped".

Crops are split by run/camera + track, so one vehicle never lands in two splits.

Run from waycon-main/classifier/ (or with PYTHONPATH=classifier from the repository root):
    python -m plate_classifier.import_anyvehicle_reviews \
        --evaluation-csv export.csv --console-url http://127.0.0.1:8000 --out /data/real
Writes train.json, val.json, test.json, all.json, summary.json (and images/ for downloads).
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import urllib.request
from collections import Counter
from pathlib import Path

from PIL import Image

from .deploy.labels import OTHER, to_model_class
from .labelfiles import split_of


def read_jsonl(path: Path):
    if not path.is_file():
        return
    with path.open(encoding="utf-8") as handle:
        for number, line in enumerate(handle, 1):
            if line.strip():
                try:
                    yield json.loads(line)
                except json.JSONDecodeError as exc:
                    raise SystemExit(f"{path}:{number}: invalid JSON ({exc})") from exc


def keep_class(name, with_other: bool) -> str | None:
    model_class = to_model_class(name)
    if model_class is None or (model_class == OTHER and not with_other):
        return None
    return model_class


# ------------------------------------------------------------------ console CSV

def fetch_crop(reference: str, console_url: str | None, headers: dict, folder: Path) -> Path | None:
    """Local path as is; otherwise download console_url + reference once into folder."""
    local = Path(reference)
    if local.is_file():
        return local.resolve()
    if not console_url:
        return None
    target = folder / (hashlib.sha1(reference.encode("utf-8")).hexdigest()[:20] + ".png")
    if target.is_file():
        return target
    request = urllib.request.Request(console_url.rstrip("/") + "/" + reference.lstrip("/"), headers=headers)
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = response.read()
    try:
        with Image.open(io.BytesIO(payload)) as image:
            image.convert("RGB").save(target)  # normalise to PNG, verify it is an image
    except OSError:
        return None
    return target


def from_evaluation_csv(path: Path, console_url, headers, folder: Path, with_other: bool, skipped: Counter) -> list[dict]:
    records = []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            if row.get("domain") != "plate_category":
                continue
            verdict = str(row.get("review_verdict", "")).strip().upper()
            predicted, corrected = row.get("predicted_label") or "", row.get("correct_label") or ""
            if verdict == "TRUE":
                truth = predicted
            elif verdict == "FALSE" and corrected and corrected != predicted:
                truth = corrected
            else:
                skipped["unreviewed or contradictory review"] += 1
                continue
            model_class = keep_class(truth, with_other)
            if model_class is None:
                skipped[f"category {truth!r}"] += 1
                continue
            reference = row.get("crop_reference") or ""
            try:
                image = fetch_crop(reference, console_url, headers, folder) if reference else None
            except OSError as exc:
                skipped[f"download failed ({type(exc).__name__})"] += 1
                continue
            if image is None:
                skipped["crop unavailable (give --console-url or local paths)"] += 1
                continue
            records.append({"image": str(image), "class_name": model_class,
                            "group": f"{row.get('run_id')}:{row.get('track_id')}",
                            "previous_prediction": predicted, "source": str(path)})
    return records


# ------------------------------------------------------------------ ReviewStore folders

def predictions_by_sample(root: Path) -> dict[str, dict]:
    """Compact v2 records and legacy v1 {"prediction": {...}} records."""
    found = {}
    for record in read_jsonl(root / "predictions.jsonl"):
        prediction = record if record.get("schema_version") == 2 else record.get("prediction", record)
        sample_id = record.get("sample_id") or prediction.get("sample_id")
        if sample_id:
            found[str(sample_id)] = {key: prediction.get(key) for key in ("crop_path", "camera_id", "track_id")}
    return found


def from_review_store(root: Path, with_other: bool, skipped: Counter) -> list[dict]:
    predictions = predictions_by_sample(root)
    latest = {}
    for review in read_jsonl(root / "reviews.jsonl"):  # append-only: the last review wins
        latest[str(review.get("sample_id"))] = review
    records = []
    for sample_id, review in latest.items():
        if not review.get("human_verified") or review.get("review_action") == "skipped":
            skipped["not verified or skipped"] += 1
            continue
        model_class = keep_class(review.get("verified_category"), with_other)
        if model_class is None:
            skipped[f"category {review.get('verified_category')!r}"] += 1
            continue
        prediction = predictions.get(sample_id, {})
        image = Path(prediction.get("crop_path") or "")
        if not image.is_file():
            image = root / "crops" / f"{sample_id}.jpg"
        if not image.is_file():
            skipped["crop file missing"] += 1
            continue
        track = prediction.get("track_id")
        group = f"{prediction.get('camera_id') or root}:{track}" if track else f"sample:{sample_id}"
        records.append({"image": str(image.resolve()), "class_name": model_class, "group": group,
                        "sample_id": sample_id, "source": str(root)})
    return records


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description="Reviewed AnyVehicle plate crops -> labelled JSON splits.")
    p.add_argument("--evaluation-csv", type=Path, action="append", default=[], help="console export; repeatable")
    p.add_argument("--console-url", help="console base URL used to download crop_reference images")
    p.add_argument("--http-header", action="append", default=[], help="'Name: value' sent with downloads")
    p.add_argument("--capture-root", type=Path, action="append", default=[],
                   help="ReviewStore folder (e.g. <run_dir>/plate-evidence); repeatable")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--val-pct", type=float, default=15.0)
    p.add_argument("--test-pct", type=float, default=15.0)
    p.add_argument("--with-other", action="store_true", help="keep diplomatic/military/foreign as 'other'")
    args = p.parse_args(argv)
    if not args.evaluation_csv and not args.capture_root:
        p.error("give --evaluation-csv and/or --capture-root")
    headers = dict(h.split(":", 1) for h in args.http_header)
    headers = {k.strip(): v.strip() for k, v in headers.items()}

    args.out.mkdir(parents=True, exist_ok=True)
    folder = args.out / "images"
    folder.mkdir(exist_ok=True)
    skipped, records = Counter(), []
    for path in args.evaluation_csv:
        records += from_evaluation_csv(path, args.console_url, headers, folder, args.with_other, skipped)
    for root in args.capture_root:
        records += from_review_store(root.expanduser().resolve(), args.with_other, skipped)
    seen, unique = set(), []
    for record in records:  # one crop reviewed twice counts once
        if record["image"] not in seen:
            seen.add(record["image"])
            unique.append(record)
    if not unique:
        raise SystemExit(f"no usable reviewed crops; skipped: {dict(skipped)}")

    parts = {"train": [], "val": [], "test": []}
    for record in unique:
        parts[split_of(record["group"], args.val_pct, args.test_pct)].append(record)
    summary = {"skipped": dict(skipped), "crops": len(unique), "groups": len({r["group"] for r in unique}),
               "splits": {}}
    for name, rows in [*parts.items(), ("all", unique)]:
        (args.out / f"{name}.json").write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8")
        summary["splits"][name] = dict(Counter(r["class_name"] for r in rows), total=len(rows))
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    empty = [name for name, rows in parts.items() if not rows]
    if empty:
        print(f"warning: empty split(s) {empty}; review more vehicles before relying on them")


if __name__ == "__main__":
    main()

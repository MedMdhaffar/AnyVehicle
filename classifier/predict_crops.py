"""Predict real plate crops without treating previous model predictions as truth."""
from __future__ import annotations

import argparse
import base64
from collections import Counter
import csv
import hashlib
import html
import io
import json
from pathlib import Path
import sqlite3
import time

import numpy as np
from PIL import Image, ImageDraw
import torch

from plate_classifier.deploy.labels import REPO_LABELS
from plate_classifier.deploy.preprocess import letterbox, preprocess_pil
from plate_classifier.metrics import softmax
from plate_classifier.model import load_checkpoint


def pixel_hash(path):
    with Image.open(path) as image:
        image = image.convert("RGB")
        return hashlib.sha256(str(image.size).encode() + image.tobytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--crops", type=Path, required=True)
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--min-probability", type=float, default=0.6)
    parser.add_argument("--device", default="cpu", help="cpu or cuda[:N]")
    args = parser.parse_args()
    paths = sorted(args.crops.glob("track-*-plate.png"), key=lambda p: int(p.stem.split("-")[1]))
    if not paths:
        parser.error("no track-*-plate.png crops found")
    torch.set_num_threads(4)
    model, checkpoint = load_checkpoint(args.checkpoint, args.device)
    classes = checkpoint["classes"]
    temperature = float(checkpoint.get("temperature", 1.0))

    # Read the existing database without creating WAL or shared-memory files.
    previous = {}
    verdicts = Counter()
    database = args.crops.parent / "evaluation.sqlite3"
    if database.is_file():
        with sqlite3.connect(database.resolve().as_uri() + "?mode=ro&immutable=1", uri=True) as connection:
            for payload, verdict in connection.execute(
                "SELECT e.payload,r.verdict FROM evidence e LEFT JOIN reviews r ON e.id=r.id"
            ):
                record = json.loads(payload)
                if record.get("domain") != "plate_category":
                    continue
                verdicts[verdict or "UNREVIEWED"] += 1
                image = args.crops.parent / "evaluation-images" / (record.get("image") or "")
                if image.is_file():
                    previous.setdefault(pixel_hash(image), set()).add(record.get("predicted_label"))

    rows = []
    started = time.perf_counter()
    with torch.inference_mode():
        for offset in range(0, len(paths), 32):
            batch_paths = paths[offset:offset + 32]
            arrays = []
            for path in batch_paths:
                with Image.open(path) as image:
                    arrays.append(preprocess_pil(image.convert("RGB")))
            logits = model(torch.from_numpy(np.stack(arrays)).to(args.device)).float().cpu().numpy()
            probabilities = softmax(logits, temperature)
            for path, probs in zip(batch_paths, probabilities):
                order = np.argsort(-probs)
                label = classes[int(order[0])]
                probability = float(probs[order[0]])
                old = previous.get(pixel_hash(path), set()) - {None}
                old_label = next(iter(old)) if len(old) == 1 else ""
                rows.append({
                    "track_id": int(path.stem.split("-")[1]), "image": str(path.resolve()),
                    "predicted": label, "repo_label": REPO_LABELS[label],
                    "probability": probability, "runner_up": classes[int(order[1])],
                    "margin": probability - float(probs[order[1]]),
                    "needs_review": probability < args.min_probability,
                    "old_prediction_same_pixels": old_label,
                    "disagrees_with_old": bool(old_label) and old_label != REPO_LABELS[label],
                    **{f"p_{name}": float(value) for name, value in zip(classes, probs)},
                })
    elapsed = time.perf_counter() - started
    args.out.mkdir(parents=True, exist_ok=True)
    with (args.out / "predictions.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    summary = {
        "checkpoint": str(args.checkpoint.resolve()), "checkpoint_epoch": checkpoint.get("epoch"),
        "checkpoint_sha256": hashlib.sha256(args.checkpoint.read_bytes()).hexdigest(),
        "crops": str(args.crops.resolve()), "count": len(rows), "device": args.device,
        "temperature": temperature, "threshold": args.min_probability,
        "predicted_counts": dict(Counter(row["predicted"] for row in rows)),
        "accepted_counts": dict(Counter(row["predicted"] for row in rows if not row["needs_review"])),
        "below_threshold": sum(row["needs_review"] for row in rows),
        "old_predictions_matched_by_pixels": sum(bool(row["old_prediction_same_pixels"]) for row in rows),
        "disagreements_with_old": sum(row["disagrees_with_old"] for row in rows),
        "category_review_verdicts": dict(verdicts), "accuracy": None,
        "note": "No human ground truth supplied; previous model predictions are not ground truth. "
                "Threshold 0.6 is provisional, not calibrated on real crops. "
                "Timing includes image loading, preprocessing, inference and pixel matching, excludes model loading.",
        "processing_seconds": elapsed,
    }
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")

    cards = []
    for index, row in enumerate(rows):
        with Image.open(row["image"]) as image:
            preview = letterbox(image.convert("RGB"))
        buffer = io.BytesIO()
        preview.save(buffer, format="PNG")
        encoded = base64.b64encode(buffer.getvalue()).decode()
        flag = "REVIEW" if row["needs_review"] else ""
        cards.append(f'<article><img src="data:image/png;base64,{encoded}"><p>Track {row["track_id"]}: '
                     f'{html.escape(row["predicted"])} {row["probability"]:.1%} {flag}</p>'
                     f'<small>Old (same pixels): {html.escape(row["old_prediction_same_pixels"] or "unmatched")}'
                     f' · next: {html.escape(row["runner_up"])}</small></article>')
        if index % 40 == 0:
            count = min(40, len(rows) - index)
            sheet = Image.new("RGB", (1120, ((count + 3) // 4) * 110), "white")
            draw = ImageDraw.Draw(sheet)
        x, y = (index % 40 % 4) * 280 + 8, (index % 40 // 4) * 110
        sheet.paste(preview, (x, y))
        draw.text((x, y + 66), f'{row["track_id"]}: {row["predicted"]} {row["probability"]:.1%}', fill="black")
        draw.text((x, y + 83), f'old: {row["old_prediction_same_pixels"] or "?"} {flag}', fill="red" if flag else "black")
        if index % 40 == 39 or index == len(rows) - 1:
            sheet.save(args.out / f"contact_sheet_{index // 40 + 1}.png")
    (args.out / "gallery.html").write_text(
        '<!doctype html><meta charset="utf-8"><title>Real plate predictions</title>'
        '<style>body{font:15px sans-serif;background:#eee}main{display:grid;'
        'grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:12px}'
        'article{background:white;padding:12px}p{margin:6px 0}</style>'
        '<h1>Real plate predictions</h1><p>Unlabelled crops: accuracy is unknown. '
        f'Confidence is uncalibrated on real images. REVIEW means probability below {args.min_probability:g}.</p><main>'
        + "\n".join(cards) + '</main>')
    print(json.dumps(summary, indent=2))
    print(f"Wrote predictions.csv, summary.json, gallery.html and contact sheets to {args.out}")


if __name__ == "__main__":
    main()

"""Evaluate a checkpoint (.pt) or an exported model (.onnx) on labelled plate crops.

Run from waycon-main/classifier/ (or with PYTHONPATH=classifier from the repository root):
    python -m plate_classifier.evaluate --checkpoint runs/stage1/best.pt --data dataset --split test
    python -m plate_classifier.evaluate --onnx runs/stage1/export/plate_classifier.onnx \
        --labels /data/real/test.json --latency --out runs/stage1/eval_real

Prints accuracy, macro-F1, per-class precision/recall, the confusion matrix,
calibration (NLL, ECE) and an abstention table. Writes report.json,
predictions.csv and errors.png (the misclassified crops) to --out.
The ONNX path needs only numpy, Pillow and onnxruntime.
"""
from __future__ import annotations

import argparse
import csv
import json
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from .deploy.preprocess import letterbox, preprocess_bgr, preprocess_pil
from .labelfiles import read_label_file, split_samples
from .metrics import (abstention_table, fit_temperature, format_abstention, format_report, softmax,
                      summarize)


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Evaluate the plate-category classifier.")
    model = p.add_mutually_exclusive_group(required=True)
    model.add_argument("--checkpoint", type=Path, help="training checkpoint (best.pt)")
    model.add_argument("--onnx", type=Path, help="exported model (plate_classifier.onnx)")
    p.add_argument("--metadata", type=Path, help="ONNX sidecar JSON (default: next to the .onnx)")
    p.add_argument("--data", type=Path, help="dataset folder; --split of it is evaluated")
    p.add_argument("--split", default="test", choices=("train", "val", "test", "all"))
    p.add_argument("--labels", type=Path, action="append", default=[],
                   help="other labelled JSON lists, e.g. real crops; repeatable")
    p.add_argument("--device", default="cpu", help="cpu or cuda[:N]")
    p.add_argument("--batch-size", type=int, default=256)
    p.add_argument("--workers", type=int, default=8, help="image-loading threads")
    p.add_argument("--temperature", type=float, help="override the model's calibration temperature")
    p.add_argument("--fit-temperature", action="store_true", help="fit the temperature on these crops (use real ones)")
    p.add_argument("--out", type=Path, help="folder for report.json, predictions.csv, errors.png")
    p.add_argument("--save-errors", type=int, default=48, help="misclassified crops drawn in errors.png")
    p.add_argument("--latency", action="store_true", help="time single-crop inference")
    args = p.parse_args(argv)
    if not args.data and not args.labels:
        p.error("give --data and/or --labels")
    return args


class TorchBackend:
    def __init__(self, path: Path, device: str):
        import torch

        from .model import load_checkpoint
        self.torch = torch
        self.device = torch.device(device)
        self.model, ckpt = load_checkpoint(path, self.device)
        self.classes = list(ckpt["classes"])
        self.temperature = float(ckpt.get("temperature", 1.0))
        self.split = ckpt.get("split", {})
        self.description = f"checkpoint {path} (epoch {ckpt.get('epoch')})"

    def logits(self, batch: np.ndarray) -> np.ndarray:
        with self.torch.no_grad():
            x = self.torch.from_numpy(np.ascontiguousarray(batch)).to(self.device)
            return self.model(x).float().cpu().numpy().astype(np.float64)


class OnnxBackend:
    def __init__(self, path: Path, metadata_path: Path | None, device: str):
        import onnxruntime as ort
        meta = json.loads(Path(metadata_path or path.with_suffix(".json")).read_text(encoding="utf-8"))
        if device == "cpu":
            providers = ["CPUExecutionProvider"]
        else:
            index = int(device.split(":", 1)[1]) if ":" in device else 0
            providers = [("CUDAExecutionProvider", {"device_id": index}), "CPUExecutionProvider"]
        self.session = ort.InferenceSession(str(path), providers=providers)
        if device != "cpu" and "CUDAExecutionProvider" not in self.session.get_providers():
            raise SystemExit("CUDAExecutionProvider is not available (install onnxruntime-gpu or use --device cpu)")
        self.input = self.session.get_inputs()[0].name
        self.classes = list(meta["classes"])
        self.temperature = float(meta.get("temperature", 1.0))
        self.split = meta.get("split", {})
        self.description = f"onnx {path} ({', '.join(self.session.get_providers())})"

    def logits(self, batch: np.ndarray) -> np.ndarray:
        return self.session.run(["logits"], {self.input: np.ascontiguousarray(batch, dtype=np.float32)})[0].astype(np.float64)


def load_array(path: str) -> np.ndarray:
    with Image.open(path) as image:
        return preprocess_pil(image.convert("RGB"))


def run(backend, samples, batch_size: int, workers: int) -> np.ndarray:
    outputs = []
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for start in range(0, len(samples), batch_size):
            chunk = samples[start:start + batch_size]
            batch = np.stack(list(pool.map(load_array, (s.path for s in chunk)))).astype(np.float32)
            outputs.append(backend.logits(batch))
    return np.concatenate(outputs) if outputs else np.zeros((0, len(backend.classes)))


def latency(backend, image_path: str, runs: int = 200, warmup: int = 20) -> dict:
    """Single-crop timings in ms: the model alone, and preprocessing plus model."""
    with Image.open(image_path) as image:
        crop_bgr = np.ascontiguousarray(np.asarray(image.convert("RGB"))[:, :, ::-1])
    x = preprocess_bgr(crop_bgr)[None]
    for _ in range(warmup):
        backend.logits(x)
    model_only, total = [], []
    for _ in range(runs):
        t0 = time.perf_counter()
        backend.logits(x)
        model_only.append((time.perf_counter() - t0) * 1000)
        t0 = time.perf_counter()
        backend.logits(preprocess_bgr(crop_bgr)[None])
        total.append((time.perf_counter() - t0) * 1000)

    def describe(values):
        ordered = sorted(values)
        return {"mean": statistics.fmean(values), "p50": ordered[len(ordered) // 2],
                "p95": ordered[int(len(ordered) * 0.95) - 1]}
    return {"model_ms": describe(model_only), "preprocess_and_model_ms": describe(total), "runs": runs}


def error_sheet(rows: list[dict], path: Path, limit: int) -> None:
    rows = rows[:limit]
    if not rows:
        return
    cols, cell_w, cell_h = 4, 272, 92
    sheet = Image.new("RGB", (cols * cell_w, ((len(rows) + cols - 1) // cols) * cell_h), "white")
    draw = ImageDraw.Draw(sheet)
    for k, row in enumerate(rows):
        x, y = (k % cols) * cell_w + 8, (k // cols) * cell_h + 4
        with Image.open(row["image"]) as image:
            sheet.paste(letterbox(image.convert("RGB")), (x, y))
        draw.text((x, y + 68), f"true {row['true']} -> {row['predicted']} ({row['probability']:.2f})", fill="black")
    sheet.save(path)


def main(argv=None) -> None:
    args = parse_args(argv)
    backend = (TorchBackend(args.checkpoint, args.device) if args.checkpoint
               else OnnxBackend(args.onnx, args.metadata, args.device))
    classes = backend.classes
    print(f"model: {backend.description}\nclasses: {classes}")

    samples = []
    if args.data:
        found, skipped = read_label_file(args.data / "labels.json", classes, "synthetic")
        if args.split != "all":
            found = split_samples(found, float(backend.split.get("val_pct", 10.0)),
                                  float(backend.split.get("test_pct", 10.0)))[args.split]
        print(f"dataset {args.data} split {args.split}: {len(found)} crops" + (f", ignored {dict(skipped)}" if skipped else ""))
        samples += found
    for path in args.labels:
        found, skipped = read_label_file(path, classes, "real")
        print(f"{path}: {len(found)} crops" + (f", ignored {dict(skipped)}" if skipped else ""))
        samples += found
    missing = [s.path for s in samples if not Path(s.path).is_file()]
    if missing:
        raise SystemExit(f"{len(missing)} image files are missing, for example {missing[:3]}")
    if not samples:
        raise SystemExit("nothing to evaluate")

    started = time.time()
    logits = run(backend, samples, args.batch_size, args.workers)
    labels = np.array([s.label for s in samples], dtype=np.int64)
    print(f"inference on {len(samples)} crops took {time.time() - started:.1f}s")

    temperature = args.temperature if args.temperature is not None else backend.temperature
    report = {"model": backend.description, "classes": classes, "count": len(samples)}
    if args.fit_temperature:
        fitted = fit_temperature(logits, labels)
        report["fitted_temperature"] = fitted
        print(f"fitted temperature {fitted:.3f} (model had {backend.temperature:.3f}); "
              "re-export with it only if these crops are real and were not used for training")
        temperature = fitted
    summary = summarize(logits, labels, classes, temperature)
    probs = softmax(logits, temperature)
    report["summary"] = summary
    report["abstention"] = abstention_table(probs, labels)
    print(format_report(summary, classes, "results:"))
    print(format_abstention(report["abstention"]))

    rows = []
    for sample, row in zip(samples, probs):
        predicted = int(row.argmax())
        rows.append({"image": sample.path, "true": classes[sample.label], "predicted": classes[predicted],
                     "probability": float(row[predicted]), "correct": predicted == sample.label})
    if args.latency:
        report["latency"] = latency(backend, samples[0].path)
        print("latency (ms):", json.dumps(report["latency"]))
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        with (args.out / "predictions.csv").open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        errors = sorted((r for r in rows if not r["correct"]), key=lambda r: -r["probability"])
        error_sheet(errors, args.out / "errors.png", args.save_errors)
        print("wrote report.json, predictions.csv" + (", errors.png" if errors else "") + f" to {args.out}")


if __name__ == "__main__":
    main()

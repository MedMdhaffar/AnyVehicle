"""Export a trained checkpoint to ONNX, check it against PyTorch, write the sidecar JSON.

Run from waycon-main/classifier/ (or with PYTHONPATH=classifier from the repository root):
    python -m plate_classifier.export_onnx --checkpoint runs/stage1/best.pt --data dataset

Writes (default <checkpoint folder>/export/):
    plate_classifier.onnx   input "input" float32 (N, 3, 64, 256) RGB 0..1
                            outputs "probs" (calibrated softmax) and "logits", N dynamic
    plate_classifier.json   classes, AnyVehicle labels, preprocessing contract,
                            temperature, thresholds, checksums, verification results
Exits with an error if ONNX Runtime disagrees with PyTorch.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import torch
from PIL import Image

from .deploy.labels import REPO_LABELS
from .deploy.preprocess import INPUT_HEIGHT, INPUT_WIDTH, PAD_RGB, PREPROCESS_VERSION, preprocess_pil
from .labelfiles import read_label_file, split_samples
from .model import ExportWrapper, load_checkpoint

TOLERANCE = {"CPUExecutionProvider": (1e-4, 1e-3), "CUDAExecutionProvider": (2e-3, 2e-2)}  # probs, logits


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Export the plate classifier to ONNX and verify it.")
    p.add_argument("--checkpoint", type=Path, required=True)
    p.add_argument("--out", type=Path, help="output folder (default <checkpoint folder>/export)")
    p.add_argument("--name", default="plate_classifier")
    p.add_argument("--opset", type=int, default=17)
    p.add_argument("--data", type=Path, help="dataset folder; its test crops are used for verification")
    p.add_argument("--verify-count", type=int, default=128, help="crops compared between PyTorch and ONNX")
    p.add_argument("--min-probability", type=float, default=0.6,
                   help="recorded as the recommended abstain threshold; tune it on real crops")
    p.add_argument("--min-margin", type=float, default=0.0, help="recorded recommended top-1 minus top-2 margin")
    p.add_argument("--check-cuda", action="store_true", help="also verify with the CUDA execution provider")
    return p.parse_args(argv)


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def export(wrapper: torch.nn.Module, dummy: torch.Tensor, path: Path, opset: int) -> str:
    """TorchScript-based exporter first (mature for CNNs), torch.export-based one as fallback."""
    names = dict(input_names=["input"], output_names=["probs", "logits"])
    axes = {"input": {0: "batch"}, "probs": {0: "batch"}, "logits": {0: "batch"}}
    try:
        try:
            torch.onnx.export(wrapper, (dummy,), str(path), opset_version=opset, dynamic_axes=axes,
                              do_constant_folding=True, dynamo=False, **names)
        except TypeError as exc:  # PyTorch releases without the `dynamo` keyword
            if "dynamo" not in str(exc):
                raise
            torch.onnx.export(wrapper, (dummy,), str(path), opset_version=opset, dynamic_axes=axes,
                              do_constant_folding=True, **names)
        return "torchscript"
    except Exception as legacy_error:  # e.g. a release without the TorchScript exporter
        print(f"TorchScript exporter failed ({legacy_error!r}); trying the torch.export-based exporter")
        batch = torch.export.Dim("batch", min=1, max=4096)
        torch.onnx.export(wrapper, (dummy,), str(path), opset_version=max(opset, 18), dynamo=True,
                          dynamic_shapes={"x01": {0: batch}}, **names)
        return "dynamo"


def verification_batch(ckpt: dict, data: Path | None, count: int) -> tuple[np.ndarray, str]:
    """Real test crops spread over all classes if --data is given, random pixels otherwise."""
    if data is not None:
        samples, _ = read_label_file(data / "labels.json", ckpt["classes"], "synthetic")
        split = ckpt.get("split", {})
        test = split_samples(samples, float(split.get("val_pct", 10.0)), float(split.get("test_pct", 10.0)))["test"]
        if test:
            step = max(1, len(test) // count)
            chosen = test[::step][:count]
            arrays = []
            for sample in chosen:
                with Image.open(sample.path) as image:
                    arrays.append(preprocess_pil(image.convert("RGB")))
            return np.stack(arrays).astype(np.float32), f"{len(chosen)} test crops from {data}"
    rng = np.random.default_rng(0)
    return rng.random((count, 3, INPUT_HEIGHT, INPUT_WIDTH), dtype=np.float32), f"{count} random inputs"


def verify(onnx_path: Path, wrapper, inputs: np.ndarray, providers: list[str]) -> list[dict]:
    import onnxruntime as ort
    with torch.no_grad():
        ref_probs, ref_logits = (t.numpy() for t in wrapper(torch.from_numpy(inputs)))
    results = []
    for provider in providers:
        session = ort.InferenceSession(str(onnx_path), providers=[provider])
        if provider not in session.get_providers():
            raise SystemExit(f"{provider} is not available in this onnxruntime build")
        tol_probs, tol_logits = TOLERANCE[provider]
        for size in sorted({1, min(8, len(inputs)), len(inputs)}):
            probs, logits = session.run(["probs", "logits"], {"input": inputs[:size]})
            diff_probs = float(np.abs(probs - ref_probs[:size]).max())
            diff_logits = float(np.abs(logits - ref_logits[:size]).max())
            top2 = np.sort(ref_probs[:size], axis=1)[:, -2:]
            decisive = (top2[:, 1] - top2[:, 0]) > 10 * tol_probs  # ignore near-ties
            agree = float((probs.argmax(1) == ref_probs[:size].argmax(1))[decisive].mean()) if decisive.any() else 1.0
            ok = diff_probs <= tol_probs and diff_logits <= tol_logits and agree == 1.0
            results.append(dict(provider=provider, batch=size, max_abs_diff_probs=diff_probs,
                                max_abs_diff_logits=diff_logits, top1_agreement=agree, passed=ok))
            print(f"  {provider:<22} batch {size:>4}: max|dprobs| {diff_probs:.2e}  max|dlogits| {diff_logits:.2e}"
                  f"  top-1 agreement {agree:.4f}  {'ok' if ok else 'FAILED'}")
    return results


def main(argv=None) -> None:
    args = parse_args(argv)
    import onnx
    import onnxruntime as ort

    model, ckpt = load_checkpoint(args.checkpoint, "cpu")
    wrapper = ExportWrapper(model.float()).eval()
    classes = list(ckpt["classes"])
    out = args.out or args.checkpoint.parent / "export"
    out.mkdir(parents=True, exist_ok=True)
    onnx_path = out / f"{args.name}.onnx"

    exporter = export(wrapper, torch.rand(2, 3, INPUT_HEIGHT, INPUT_WIDTH), onnx_path, args.opset)
    proto = onnx.load(str(onnx_path))
    onnx.checker.check_model(proto, full_check=True)
    for key, value in {"classes": json.dumps(classes), "arch": ckpt["arch"],
                       "input": f"float32 NCHW 3x{INPUT_HEIGHT}x{INPUT_WIDTH} RGB 0..1, letterboxed",
                       "preprocess_version": str(PREPROCESS_VERSION),
                       "temperature": f"{float(ckpt.get('temperature', 1.0)):.6f}"}.items():
        entry = proto.metadata_props.add()
        entry.key, entry.value = key, value
    onnx.save(proto, str(onnx_path))
    opset = next((int(o.version) for o in proto.opset_import if o.domain in ("", "ai.onnx")), args.opset)
    print(f"exported {onnx_path} with the {exporter} exporter, opset {opset}")

    inputs, source = verification_batch(ckpt, args.data, args.verify_count)
    print(f"verifying ONNX Runtime against PyTorch on {source}:")
    providers = ["CPUExecutionProvider"] + (["CUDAExecutionProvider"] if args.check_cuda else [])
    results = verify(onnx_path, wrapper, inputs, providers)

    sidecar = {
        "format_version": 1,
        "model_file": onnx_path.name,
        "onnx_sha256": sha256_file(onnx_path),
        "arch": ckpt["arch"],
        "classes": classes,
        "repo_labels": {name: REPO_LABELS.get(name) for name in classes},
        "input": {"name": "input", "layout": "NCHW", "dtype": "float32", "channels": "RGB", "range": [0.0, 1.0],
                  "height": INPUT_HEIGHT, "width": INPUT_WIDTH, "preprocess_version": PREPROCESS_VERSION,
                  "letterbox_pad_rgb": list(PAD_RGB),
                  "resize": "Pillow bilinear; keep aspect ratio; centre; never crop (deploy/preprocess.py)"},
        "outputs": {"probs": "softmax(logits / temperature), shape (N, classes)",
                    "logits": "raw scores before temperature, shape (N, classes)"},
        "temperature": float(ckpt.get("temperature", 1.0)),
        "temperature_source": ckpt.get("temperature_source", "not calibrated"),
        "recommended": {"min_probability": args.min_probability, "min_margin": args.min_margin,
                        "note": "below either threshold the plate is reported as category_uncertain; "
                                "tune with evaluate.py on real crops"},
        "split": ckpt.get("split", {}),
        "training": {"epoch": ckpt.get("epoch"), "dataset_sha256": ckpt.get("dataset_sha256"),
                     "versions": ckpt.get("versions"), "created_at": ckpt.get("created_at")},
        "export": {"exporter": exporter, "opset": opset, "torch": torch.__version__,
                   "onnx": onnx.__version__, "onnxruntime": ort.__version__,
                   "created_at": datetime.now(timezone.utc).isoformat(), "verification_inputs": source},
        "verification": results,
    }
    sidecar_path = out / f"{args.name}.json"
    sidecar_path.write_text(json.dumps(sidecar, indent=2, ensure_ascii=False), encoding="utf-8")
    if not all(r["passed"] for r in results):
        sys.exit(f"ONNX verification FAILED; see {sidecar_path}")
    print(f"verification passed; wrote {sidecar_path}")


if __name__ == "__main__":
    main()

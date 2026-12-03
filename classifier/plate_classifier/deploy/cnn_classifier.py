"""Plate-category classifier for AnyVehicle, backed by the exported ONNX model.

Drop-in replacement for license_plate_plugin.PlateCategoryClassifier (Arabic OCR
+ DINOv3 + reference gallery). `classify_bgr()` returns every key that
vehicle/recognition/plate/classification.py::classify_crop reads, so routing,
number policies and storage keep working. Needs only numpy, Pillow and
onnxruntime (or onnxruntime-gpu).

    classifier = CnnPlateClassifier.from_env()       # once per worker
    result = classifier.classify_bgr(crop_bgr)         # per plate crop
    result["decision"]["final_category"]               # "tunis", "nt", ... or None
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

import numpy as np

from .labels import REPO_LABELS
from .preprocess import INPUT_HEIGHT, INPUT_WIDTH, PREPROCESS_VERSION, preprocess_bgr

SOURCE = "cnn_pp_lcnet_x0_5"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


class CnnPlateClassifier:
    """One ONNX Runtime session; thread-safe for concurrent classify_bgr calls."""

    def __init__(self, model_path, metadata_path=None, *, device: str = "cpu", min_probability: float = 0.6,
                 min_margin: float = 0.0, label_map: dict | None = None, intra_op_threads: int = 1):
        import onnxruntime as ort

        self.model_path = Path(model_path).expanduser().resolve()
        if not self.model_path.is_file():
            raise FileNotFoundError(f"plate classifier model not found: {self.model_path}")
        meta_path = Path(metadata_path).expanduser().resolve() if metadata_path else self.model_path.with_suffix(".json")
        self.metadata = json.loads(meta_path.read_text(encoding="utf-8"))
        arch = self.metadata.get("arch", "lcnet_050")
        self.source = SOURCE if arch == "lcnet_050" else f"cnn_{arch}"
        spec = self.metadata.get("input", {})
        if (spec.get("preprocess_version"), spec.get("height"), spec.get("width")) != (
                PREPROCESS_VERSION, INPUT_HEIGHT, INPUT_WIDTH):
            raise ValueError(f"model expects preprocessing {spec}, this code implements version "
                             f"{PREPROCESS_VERSION} at {INPUT_HEIGHT}x{INPUT_WIDTH}; copy the matching deploy/ folder")
        self.fingerprint = _sha256(self.model_path)
        if self.metadata.get("onnx_sha256") not in (None, self.fingerprint):
            raise ValueError(f"{self.model_path.name} does not match {meta_path.name} (sha256 differs)")
        self.classes = [str(name) for name in self.metadata["classes"]]
        self.label_map = {**REPO_LABELS, **(self.metadata.get("repo_labels") or {}), **(label_map or {})}
        unmapped = [name for name in self.classes if name not in self.label_map]
        if unmapped:
            raise ValueError(f"no AnyVehicle label for model classes {unmapped}; pass label_map")
        if not (0.0 <= min_probability <= 1.0 and 0.0 <= min_margin <= 1.0):
            raise ValueError("min_probability and min_margin must be between 0 and 1")
        self.min_probability, self.min_margin = float(min_probability), float(min_margin)

        options = ort.SessionOptions()
        options.intra_op_num_threads = max(1, int(intra_op_threads))
        options.inter_op_num_threads = 1
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        if device == "cpu":
            providers: list[Any] = ["CPUExecutionProvider"]
        elif device.startswith("cuda"):
            index = int(device.split(":", 1)[1]) if ":" in device else 0
            providers = [("CUDAExecutionProvider", {"device_id": index}), "CPUExecutionProvider"]
        else:
            raise ValueError(f"device must be 'cpu' or 'cuda[:N]', got {device!r}")
        self.session = ort.InferenceSession(str(self.model_path), options, providers=providers)
        if device.startswith("cuda") and "CUDAExecutionProvider" not in self.session.get_providers():
            raise RuntimeError("CUDAExecutionProvider is unavailable: install onnxruntime-gpu or use device='cpu'")
        self.device = device
        self.input_name = self.session.get_inputs()[0].name
        outputs = [output.name for output in self.session.get_outputs()]
        if "probs" not in outputs:
            raise ValueError(f"ONNX outputs {outputs} do not include 'probs'")
        self.session.run(["probs"], {self.input_name: np.zeros((1, 3, INPUT_HEIGHT, INPUT_WIDTH), np.float32)})

    @classmethod
    def from_env(cls) -> "CnnPlateClassifier":
        """PLATE_CNN_MODEL (required), PLATE_CNN_METADATA, PLATE_CNN_DEVICE (cpu),
        PLATE_CNN_MIN_PROB (metadata recommendation, else 0.6), PLATE_CNN_MIN_MARGIN,
        PLATE_CNN_THREADS (1)."""
        model = os.environ.get("PLATE_CNN_MODEL")
        if not model:
            raise RuntimeError("set PLATE_CNN_MODEL to the exported plate_classifier.onnx")
        metadata = os.environ.get("PLATE_CNN_METADATA") or None
        meta_path = Path(metadata) if metadata else Path(model).with_suffix(".json")
        recommended = json.loads(meta_path.read_text(encoding="utf-8")).get("recommended", {})
        return cls(model, metadata,
                   device=os.environ.get("PLATE_CNN_DEVICE", "cpu"),
                   min_probability=float(os.environ.get("PLATE_CNN_MIN_PROB", recommended.get("min_probability", 0.6))),
                   min_margin=float(os.environ.get("PLATE_CNN_MIN_MARGIN", recommended.get("min_margin", 0.0))),
                   intra_op_threads=int(os.environ.get("PLATE_CNN_THREADS", "1")))

    def predict_bgr(self, image: np.ndarray) -> np.ndarray:
        """Calibrated class probabilities, in self.classes order, for one uint8 BGR crop."""
        batch = preprocess_bgr(image)[None]
        probs = np.asarray(self.session.run(["probs"], {self.input_name: batch})[0][0], dtype=np.float64)
        if probs.shape != (len(self.classes),) or not np.all(np.isfinite(probs)):
            raise RuntimeError(f"invalid classifier output with shape {probs.shape}")
        return probs

    def classify_bgr(self, image: np.ndarray, output_dir=None, *, exclude_reference_ids=(),
                     exclude_groups=None, expected_category=None) -> dict[str, Any]:
        """Same result layout as the old PlateCategoryClassifier.classify_bgr.

        output_dir and exclude_* are accepted for signature compatibility and ignored.
        final_category is None (AnyVehicle: category_uncertain) when the top
        probability or the top-1/top-2 margin is below its threshold, or when
        the top class has no AnyVehicle label (for example 'other')."""
        started = time.perf_counter()
        if not isinstance(image, np.ndarray) or image.ndim != 3 or image.shape[2] != 3 or image.size == 0:
            raise ValueError("expected a non-empty uint8 BGR array shaped (H, W, 3)")
        if image.dtype != np.uint8:
            raise ValueError(f"expected uint8 BGR pixels, got {image.dtype}")
        probs = self.predict_bgr(image)
        order = np.argsort(-probs)
        top = int(order[0])
        top_probability = float(probs[top])
        margin = top_probability - (float(probs[order[1]]) if len(order) > 1 else 0.0)
        model_class = self.classes[top]
        visual_category = self.label_map[model_class]
        abstained = visual_category is None or top_probability < self.min_probability or margin < self.min_margin
        final_category = None if abstained else visual_category
        seconds = time.perf_counter() - started
        probabilities = {(self.label_map[name] or name): round(float(p), 6) for name, p in zip(self.classes, probs)}
        result = {
            "schema_version": 1,
            "input": {"kind": "bgr_array", "dtype": "uint8", "color_order": "BGR",
                      "width": int(image.shape[1]), "height": int(image.shape[0])},
            "visual": {
                "visual_category": visual_category,
                "model_class": model_class,
                "probabilities": probabilities,
                # Old field names kept for classify_crop; values are now the calibrated
                # top-1 probability and the top-1 minus top-2 probability margin.
                "nearest_reference_id": None,
                "nearest_reference_category": None,
                "nearest_similarity": top_probability,
                "predicted_category_margin": margin,
                "tie_flag": False,
                "eligible_reference_count": 0,
                "representation": self.source,
                "feature_dimension": len(self.classes),
                "seconds": seconds,
            },
            "ocr": {
                "inference_status": "disabled",
                "failure_reason": "the CNN classifier does not run category OCR",
                "raw_text": "", "native_confidence": None, "native_payload": None,
                "recognition_seconds": 0.0, "submitted_path": None,
                "normalized_text": "", "parser_boundary_text": "",
                "nt_evidence": "unavailable", "parser_reason": "inference_unavailable",
                "conflicting_categories": [],
            },
            "decision": {
                "visual_category": visual_category,
                "final_category": final_category,
                "source": f"{self.source}_abstained" if abstained else self.source,
                "override_applied": False,
                "conflict_flag": False,
                "ocr_failure_flag": False,
                "tie_flag": False,
                "uncertainty_threshold_applied": abstained,
                "probability": top_probability,
                "margin": margin,
                "min_probability": self.min_probability,
                "min_margin": self.min_margin,
            },
            "timing": {"visual_feature_and_match_seconds": seconds, "ocr_recognition_seconds": 0.0,
                       "total_classification_seconds": seconds},
            "index": {"path": str(self.model_path), "compatibility_fingerprint": self.fingerprint},
        }
        if expected_category is not None:
            result["evaluation"] = {"expected_category": expected_category,
                                    "visual_correct": visual_category == expected_category,
                                    "final_correct": final_category == expected_category}
        return result

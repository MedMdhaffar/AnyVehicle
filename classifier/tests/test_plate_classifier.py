"""Tests for plate_classifier. Run on the training server from waycon-main/classifier/:

    python -m pytest -q tests/test_plate_classifier.py

Tests that need torch, timm, onnx or onnxruntime skip themselves when missing.
No pretrained weights are downloaded (models are built with pretrained=False).
"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from plate_classifier.deploy.labels import DATASET_CLASSES, REPO_LABELS, to_model_class  # noqa: E402
from plate_classifier.deploy.preprocess import (INPUT_HEIGHT, INPUT_WIDTH, PAD_RGB, letterbox,  # noqa: E402
                                                preprocess_bgr, preprocess_pil)
from plate_classifier.labelfiles import (dataset_classes, limit_per_class, read_label_file,  # noqa: E402
                                         split_of, split_samples)
from plate_classifier.metrics import abstention_table, fit_temperature, softmax, summarize  # noqa: E402

# Keys that AnyVehicle's vehicle/recognition/plate/classification.py::classify_crop reads.
ANYVEHICLE_KEYS = {
    "decision": ["final_category", "visual_category", "source", "conflict_flag", "ocr_failure_flag"],
    "visual": ["nearest_reference_id", "nearest_similarity", "predicted_category_margin"],
    "ocr": ["nt_evidence", "raw_text", "conflicting_categories"],
    "timing": ["visual_feature_and_match_seconds", "ocr_recognition_seconds"],
}


def plate(width: int = 144, height: int = 40, background=(20, 20, 30)) -> Image.Image:
    image = Image.new("RGB", (width, height), background)
    image.paste((230, 230, 230), (width // 4, height // 4, width // 2, 3 * height // 4))
    return image


def write_dataset(root: Path, per_class: int = 2) -> Path:
    (root / "images").mkdir(parents=True)
    records = []
    for class_id, name in enumerate(DATASET_CLASSES, 1):
        for k in range(per_class):
            path = root / "images" / f"{name}_{k}.png"
            plate(background=(class_id * 30, 20, 40)).save(path)
            records.append({"image": f"images/{path.name}", "class_id": class_id, "class_name": name})
    (root / "labels.json").write_text(json.dumps(records), encoding="utf-8")
    return root


# ---------------------------------------------------------------- preprocessing

@pytest.mark.parametrize("size", [(144, 40), (680, 159), (40, 40), (1000, 120), (30, 90)])
def test_letterbox_fits_whole_crop_without_cropping(size):
    out = letterbox(plate(*size))
    assert out.size == (INPUT_WIDTH, INPUT_HEIGHT) and out.mode == "RGB"
    scale = min(INPUT_WIDTH / size[0], INPUT_HEIGHT / size[1])
    new_w, new_h = round(size[0] * scale), round(size[1] * scale)
    if new_w < INPUT_WIDTH:
        assert out.getpixel((0, INPUT_HEIGHT // 2)) == PAD_RGB
    if new_h < INPUT_HEIGHT:
        assert out.getpixel((INPUT_WIDTH // 2, 0)) == PAD_RGB


def test_bgr_path_equals_rgb_path():
    image = plate(161, 47)
    bgr = np.ascontiguousarray(np.asarray(image)[:, :, ::-1])
    via_bgr, via_pil = preprocess_bgr(bgr), preprocess_pil(image)
    assert np.array_equal(via_bgr, via_pil)
    assert via_pil.shape == (3, INPUT_HEIGHT, INPUT_WIDTH) and via_pil.dtype == np.float32
    assert 0.0 <= via_pil.min() and via_pil.max() <= 1.0


def test_preprocess_rejects_bad_input():
    with pytest.raises(ValueError):
        preprocess_bgr(np.zeros((10, 10), np.uint8))
    with pytest.raises(ValueError):
        preprocess_bgr(np.zeros((10, 10, 3), np.float32))
    with pytest.raises(TypeError):
        preprocess_bgr([[0, 0, 0]])


# ---------------------------------------------------------------- labels and splits

def test_label_aliases_cover_anyvehicle_names():
    assert to_model_class("tunis") == "normal" and to_model_class("NT") == "rs_fcr"
    assert to_model_class("administrative") == "official" and to_model_class("shorta") == "police"
    assert to_model_class("kraa") == "rental" and to_model_class("national_guard") == "garde_nationale"
    assert to_model_class("unknown") is None and to_model_class(None) is None
    assert set(DATASET_CLASSES) <= set(REPO_LABELS)


def test_split_is_stable_and_proportional():
    groups = [f"images/class_1_rental/rental_{i:05d}.png" for i in range(20000)]
    parts = [split_of(g, 10, 10) for g in groups]
    assert parts == [split_of(g, 10, 10) for g in groups]
    for name, expected in (("val", 0.1), ("test", 0.1), ("train", 0.8)):
        assert abs(parts.count(name) / len(parts) - expected) < 0.01


def test_label_file_round_trip(tmp_path):
    root = write_dataset(tmp_path / "dataset")
    classes = dataset_classes(root / "labels.json")
    assert classes == list(DATASET_CLASSES)
    samples, skipped = read_label_file(root / "labels.json", classes, "synthetic")
    assert len(samples) == 2 * len(classes) and not skipped
    assert all(Path(s.path).is_file() and s.group.startswith("images/") for s in samples)
    assert sum(len(v) for v in split_samples(samples).values()) == len(samples)
    assert len(limit_per_class(samples, 1)) == len(classes)


# ---------------------------------------------------------------- metrics

def test_summary_on_perfect_predictions():
    labels = np.array([0, 1, 2, 2])
    logits = np.eye(3)[labels] * 10
    summary = summarize(logits, labels, ["a", "b", "c"])
    assert summary["accuracy"] == 1.0 and summary["macro_f1"] == 1.0
    assert summary["confusion"] == [[1, 0, 0], [0, 1, 0], [0, 0, 2]]
    rows = abstention_table(softmax(logits), labels, thresholds=(0.0, 0.999999))
    assert rows[0]["coverage"] == 1.0 and rows[0]["errors_kept"] == 0


def test_temperature_recovers_known_scale():
    rng = np.random.default_rng(0)
    logits = rng.normal(0.0, 2.0, (20000, 4))
    labels = (softmax(logits).cumsum(axis=1) > rng.random((20000, 1))).argmax(axis=1)
    assert 2.6 < fit_temperature(3.0 * logits, labels) < 3.4


# ---------------------------------------------------------------- torch: augmentation and model

def test_train_augment_keeps_valid_inputs():
    torch = pytest.importorskip("torch")
    pytest.importorskip("torchvision")
    from plate_classifier.data import TrainAugment
    random.seed(0)
    augment = TrainAugment(1.0)
    for _ in range(60):
        image = augment(plate())
        assert image.mode == "RGB" and min(image.size) >= 4
        x = augment.on_tensor(torch.from_numpy(preprocess_pil(image)))
        assert x.shape == (3, INPUT_HEIGHT, INPUT_WIDTH)
        assert float(x.min()) >= 0.0 and float(x.max()) <= 1.0


def test_checkpoint_round_trip_and_class_matching(tmp_path):
    torch = pytest.importorskip("torch")
    pytest.importorskip("timm")
    from plate_classifier.model import PlateClassifier, load_checkpoint, load_matching_weights, save_checkpoint
    model = PlateClassifier(len(DATASET_CLASSES), pretrained=False).eval()
    x = torch.rand(3, 3, INPUT_HEIGHT, INPUT_WIDTH)
    with torch.no_grad():
        logits = model(x)
    assert logits.shape == (3, len(DATASET_CLASSES))
    path = tmp_path / "best.pt"
    save_checkpoint(path, model, DATASET_CLASSES, {"epoch": 1})
    loaded, ckpt = load_checkpoint(path)
    with torch.no_grad():
        assert torch.allclose(loaded(x), logits, atol=1e-6)
    # Adding a class keeps the learned rows of the existing ones.
    bigger = PlateClassifier(len(DATASET_CLASSES) + 1, pretrained=False)
    added = load_matching_weights(bigger, ckpt, [*DATASET_CLASSES, "other"])
    assert added == ["other"]
    head = bigger.backbone.get_classifier().weight
    assert torch.equal(head[: len(DATASET_CLASSES)], model.backbone.get_classifier().weight)


# ---------------------------------------------------------------- export and AnyVehicle contract

def test_export_and_anyvehicle_contract(tmp_path):
    torch = pytest.importorskip("torch")
    pytest.importorskip("timm")
    pytest.importorskip("onnx")
    pytest.importorskip("onnxruntime")
    from plate_classifier.deploy.cnn_classifier import CnnPlateClassifier
    from plate_classifier.export_onnx import main as export_main
    from plate_classifier.model import PlateClassifier, save_checkpoint
    torch.manual_seed(0)
    dataset = write_dataset(tmp_path / "dataset", per_class=12)
    checkpoint = tmp_path / "run" / "best.pt"
    checkpoint.parent.mkdir()
    save_checkpoint(checkpoint, PlateClassifier(len(DATASET_CLASSES), pretrained=False).eval(), DATASET_CLASSES,
                    {"epoch": 1, "split": {"val_pct": 10.0, "test_pct": 50.0}})
    export_main(["--checkpoint", str(checkpoint), "--data", str(dataset), "--verify-count", "16"])
    exported = checkpoint.parent / "export" / "plate_classifier.onnx"
    sidecar = json.loads(exported.with_suffix(".json").read_text(encoding="utf-8"))
    assert sidecar["classes"] == list(DATASET_CLASSES)
    assert all(row["passed"] for row in sidecar["verification"])

    crop = np.ascontiguousarray(np.asarray(plate(150, 42))[:, :, ::-1])
    result = CnnPlateClassifier(exported, min_probability=0.0).classify_bgr(crop)
    for section, keys in ANYVEHICLE_KEYS.items():
        for key in keys:
            assert key in result[section], f"{section}.{key} missing"
    assert result["decision"]["final_category"] in {label for label in REPO_LABELS.values() if label}
    assert abs(sum(result["visual"]["probabilities"].values()) - 1.0) < 1e-4
    strict = CnnPlateClassifier(exported, min_probability=1.0).classify_bgr(crop)
    assert strict["decision"]["final_category"] is None
    assert strict["decision"]["uncertainty_threshold_applied"] is True
    with pytest.raises(ValueError):
        CnnPlateClassifier(exported).classify_bgr(np.zeros((10, 10, 3), np.float32))

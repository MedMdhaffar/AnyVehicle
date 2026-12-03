"""Regression checks for diverse rendering, reviewed labels and larger models."""
import json
import random
import sys
from types import SimpleNamespace
from pathlib import Path

import numpy as np
from PIL import Image
import pytest
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from make_diverse_dataset import render
from review_crops import import_labels
from plate_classifier.model import PlateClassifier, load_checkpoint, save_checkpoint
from plate_classifier.deploy.preprocess import preprocess_pil


def test_renderer_preserves_classes_and_is_reproducible():
    for class_id in range(1, 7):
        image, text = render(class_id, random.Random(90))
        repeated, repeated_text = render(class_id, random.Random(90))
        assert image.tobytes() == repeated.tobytes() and text == repeated_text
        assert preprocess_pil(image).shape == (3, 64, 256)
        if class_id in (1, 2):
            assert "تونس" in text
        elif class_id == 3:
            assert text.endswith("ن ت")
        elif class_id == 4:
            assert "الحرس الوطني" in text
        elif class_id == 5:
            assert text.startswith("شرطة")
        else:
            assert len(text.split("-")[0]) == 2


def test_review_import_excludes_unconfirmed_and_invalid(tmp_path):
    image = tmp_path / "plate.png"
    Image.new("RGB", (144, 40), "black").save(image)
    rows = [{"image": str(image), "group": "run:1", "class_name": label, "human_verified": confirmed}
            for label, confirmed in [("normal", True), ("normal", False), ("invalid", True)]]
    path = tmp_path / "labels.json"
    path.write_text(json.dumps(rows))
    out = tmp_path / "out"
    import_labels(path, out)
    assert len(json.loads((out / "all.json").read_text())) == 1
    train = json.loads((out / "train.json").read_text())
    val = json.loads((out / "val.json").read_text())
    assert len(train) + len(val) == 1
    assert {r["group"] for r in train}.isdisjoint(r["group"] for r in val)


def test_review_import_rejects_conflicting_duplicate_pixels(tmp_path):
    image = tmp_path / "plate.png"
    Image.new("RGB", (144, 40), "black").save(image)
    path = tmp_path / "labels.json"
    path.write_text(json.dumps([{"image": str(image), "group": "run:1", "class_name": label,
                                 "human_verified": True} for label in ("normal", "rs_fcr")]))
    with pytest.raises(ValueError, match="conflicting labels"):
        import_labels(path, tmp_path / "out")


def test_resnet_can_train_and_reload(tmp_path):
    model = PlateClassifier(6, arch="resnet18", pretrained=False)
    x = torch.rand(2, 3, 64, 256)
    optimizer = torch.optim.AdamW(model.parameters(), lr=1e-4)
    before = model.backbone.get_classifier().weight.detach().clone()
    loss = torch.nn.functional.cross_entropy(model(x), torch.tensor([0, 2]))
    loss.backward()
    optimizer.step()
    assert not torch.equal(before, model.backbone.get_classifier().weight)
    model.eval()
    save_checkpoint(tmp_path / "resnet.pt", model, list("abcdef"), {"epoch": 1})
    loaded, metadata = load_checkpoint(tmp_path / "resnet.pt")
    assert metadata["arch"] == "resnet18"
    with torch.no_grad():
        assert torch.allclose(model(x), loaded(x), atol=1e-6)


def test_renderer_includes_short_normal_numbers():
    lengths = {len(render(2, random.Random(seed))[1].split()[-1]) for seed in range(30)}
    assert min(lengths) < 4


def test_training_rejects_copied_real_pixels_across_splits(tmp_path):
    from plate_classifier.train import build_data
    dataset = tmp_path / "dataset"
    dataset.mkdir()
    image = Image.new("RGB", (144, 40), "black")
    image.save(dataset / "synthetic.png")
    (dataset / "labels.json").write_text(json.dumps([
        {"image": "synthetic.png", "class_id": 2, "class_name": "normal"}]))
    image.save(tmp_path / "train.png")
    image.save(tmp_path / "val.png", compress_level=0)
    train, val = tmp_path / "train.json", tmp_path / "val.json"
    train.write_text(json.dumps([{"image": "train.png", "class_name": "normal", "group": "a"}]))
    val.write_text(json.dumps([{"image": "val.png", "class_name": "normal", "group": "b"}]))
    args = SimpleNamespace(data=dataset, extra_synthetic=[], val_pct=10, test_pct=10,
                           limit_per_class=0, extra_train=[train], real_val=val)
    with pytest.raises(SystemExit, match="identical real crops"):
        build_data(args, ["normal"], lambda *args: None)

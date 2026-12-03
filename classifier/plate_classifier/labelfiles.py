"""Label files and deterministic splits.

Standard library only, so evaluating an ONNX model does not need PyTorch.

A label file is a JSON list of records with:
    "image"       path, absolute or relative to the JSON file's folder
    "class_name"  dataset name, AnyVehicle label or public category (deploy/labels.py)
    "group"       optional; crops sharing a group (one vehicle/track) stay in one split
dataset/labels.json from make_dataset.py already has this shape.
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from .deploy.labels import to_model_class


@dataclass(frozen=True)
class Sample:
    path: str    # absolute image path
    label: int   # index into the model's class list
    group: str   # split unit: the image for synthetic data, the vehicle/track for real crops
    domain: str  # "synthetic" or "real"


def read_json_list(path) -> list:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, list) or not data:
        raise ValueError(f"{path}: expected a non-empty JSON list of records")
    return data


def dataset_classes(labels_json) -> list[str]:
    """Class names ordered by class_id, as written by make_dataset.py."""
    names: dict[int, str] = {}
    for record in read_json_list(labels_json):
        class_id, name = int(record["class_id"]), str(record["class_name"])
        if names.setdefault(class_id, name) != name:
            raise ValueError(f"class_id {class_id} is used for both {names[class_id]!r} and {name!r}")
    return [names[class_id] for class_id in sorted(names)]


def read_label_file(path, classes, domain: str) -> tuple[list[Sample], Counter]:
    """Return the usable samples and a count of records whose class is not in `classes`."""
    path = Path(path).resolve()
    index = {name: i for i, name in enumerate(classes)}
    samples, skipped = [], Counter()
    for record in read_json_list(path):
        name = to_model_class(record.get("class_name"))
        if name not in index:
            skipped[str(record.get("class_name"))] += 1
            continue
        image = Path(str(record["image"]))
        if not image.is_absolute():
            image = path.parent / image
        # The group key uses the path as written in the file, so the split is the
        # same wherever the dataset folder is copied.
        group = str(record.get("group") or record["image"])
        samples.append(Sample(str(image), index[name], group, domain))
    return samples, skipped


def split_of(group: str, val_pct: float = 10.0, test_pct: float = 10.0) -> str:
    """Stable split from a hash of the group key: the same answer on every machine."""
    bucket = int(hashlib.sha1(group.encode("utf-8")).hexdigest()[:8], 16) % 10000 / 100.0
    if bucket < test_pct:
        return "test"
    return "val" if bucket < test_pct + val_pct else "train"


def split_samples(samples, val_pct: float = 10.0, test_pct: float = 10.0) -> dict[str, list[Sample]]:
    parts: dict[str, list[Sample]] = {"train": [], "val": [], "test": []}
    for sample in samples:
        parts[split_of(sample.group, val_pct, test_pct)].append(sample)
    return parts


def limit_per_class(samples, limit: int) -> list[Sample]:
    """Keep the first `limit` samples of each class (0 keeps everything). For smoke tests."""
    if not limit:
        return list(samples)
    seen, kept = Counter(), []
    for sample in samples:
        if seen[sample.label] < limit:
            kept.append(sample)
            seen[sample.label] += 1
    return kept


def class_counts(samples, classes) -> dict[str, int]:
    counts = Counter(sample.label for sample in samples)
    return {name: counts.get(i, 0) for i, name in enumerate(classes)}


def write_split_file(path, samples, classes) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [{"image": s.path, "class_name": classes[s.label], "group": s.group, "domain": s.domain}
            for s in samples]
    path.write_text("[\n" + ",\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n]\n",
                    encoding="utf-8")

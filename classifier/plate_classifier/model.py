"""PP-LCNet x0.5 (timm `lcnet_050`) with input normalisation and calibration built in."""
from __future__ import annotations

import os
from pathlib import Path

import timm
import torch
import torch.nn as nn

IMAGENET_MEAN = (0.485, 0.456, 0.406)
IMAGENET_STD = (0.229, 0.224, 0.225)
CHECKPOINT_FORMAT = "plate-classifier-v1"


class PlateClassifier(nn.Module):
    """Input: float32 RGB in 0..1, shape (N, 3, 64, 256), from deploy/preprocess.py.

    Output: logits (N, classes). Normalisation lives inside the model (and so
    inside the ONNX graph), so deployment only has to letterbox and scale to 0..1.
    `temperature` is set by calibration on real crops; 1.0 means uncalibrated.
    """

    def __init__(self, num_classes: int, arch: str = "lcnet_050", pretrained: bool = True,
                 drop_rate: float = 0.2, weights_file=None):
        super().__init__()
        options = dict(pretrained=pretrained, num_classes=num_classes, drop_rate=drop_rate)
        if pretrained and weights_file:
            options["pretrained_cfg_overlay"] = dict(file=str(weights_file))
        self.arch = arch
        self.backbone = timm.create_model(arch, **options)
        cfg = getattr(self.backbone, "pretrained_cfg", None) or {}
        mean = tuple(cfg.get("mean", IMAGENET_MEAN))
        std = tuple(cfg.get("std", IMAGENET_STD))
        self.register_buffer("mean", torch.tensor(mean, dtype=torch.float32).view(1, 3, 1, 1))
        self.register_buffer("std", torch.tensor(std, dtype=torch.float32).view(1, 3, 1, 1))
        self.register_buffer("temperature", torch.ones((), dtype=torch.float32))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.backbone((x - self.mean) / self.std)


class ExportWrapper(nn.Module):
    """ONNX graph: input (N, 3, 64, 256) in 0..1 -> probs (calibrated softmax), logits."""

    def __init__(self, model: PlateClassifier):
        super().__init__()
        self.model = model

    def forward(self, x01: torch.Tensor):
        logits = self.model(x01)
        return torch.softmax(logits / self.model.temperature, dim=1), logits


def save_checkpoint(path, model: PlateClassifier, classes, meta: dict) -> None:
    """Weights plus plain-Python metadata, loadable with torch.load(weights_only=True)."""
    path = Path(path)
    payload = dict(meta)
    payload.update(format=CHECKPOINT_FORMAT, arch=model.arch, classes=list(classes),
                   temperature=float(model.temperature),
                   state_dict={k: v.detach().cpu().clone() for k, v in model.state_dict().items()})
    tmp = path.with_name(path.name + ".tmp")
    torch.save(payload, tmp)
    os.replace(tmp, path)  # never leave a half-written checkpoint


def load_checkpoint(path, device="cpu") -> tuple[PlateClassifier, dict]:
    ckpt = torch.load(Path(path), map_location="cpu", weights_only=True)
    if not isinstance(ckpt, dict) or ckpt.get("format") != CHECKPOINT_FORMAT:
        raise ValueError(f"{path} is not a {CHECKPOINT_FORMAT} checkpoint")
    model = PlateClassifier(len(ckpt["classes"]), arch=ckpt["arch"], pretrained=False)
    model.load_state_dict(ckpt["state_dict"])
    return model.to(device).eval(), ckpt


def load_matching_weights(model: PlateClassifier, ckpt: dict, classes) -> list[str]:
    """Start a fine-tune from a checkpoint. Classifier rows are matched by class name,
    so adding a class (for example 'other') keeps everything already learned.
    Returns the classes that start untrained. Resets the temperature to 1."""
    state = dict(ckpt["state_dict"])
    old_classes = list(ckpt["classes"])
    own = model.state_dict()
    head_ids = {id(p) for p in model.backbone.get_classifier().parameters()}
    head_keys = [f"backbone.{name}" for name, p in model.backbone.named_parameters() if id(p) in head_ids]
    for key in head_keys:
        merged = own[key].clone()
        for row, name in enumerate(classes):
            if name in old_classes:
                merged[row] = state[key][old_classes.index(name)]
        state[key] = merged
    missing, unexpected = model.load_state_dict(state, strict=False)
    if missing or unexpected:
        raise ValueError(f"checkpoint does not fit the model: missing {missing}, unexpected {unexpected}")
    with torch.no_grad():
        model.temperature.fill_(1.0)
    return [name for name in classes if name not in old_classes]

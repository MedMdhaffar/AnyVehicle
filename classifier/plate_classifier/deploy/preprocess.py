"""Plate-crop preprocessing shared by training, evaluation, ONNX export and deployment.

Only Pillow and NumPy are used, so this file is copied into AnyVehicle unchanged.
Training and inference must run the same code: if anything here changes, bump
PREPROCESS_VERSION and retrain. The deployed classifier refuses a model whose
sidecar JSON records another version or input size.
"""
from __future__ import annotations

import numpy as np
from PIL import Image

INPUT_HEIGHT = 64
INPUT_WIDTH = 256
PAD_RGB = (114, 114, 114)
PREPROCESS_VERSION = 1
_RESAMPLE = Image.Resampling.BILINEAR


def letterbox(image: Image.Image, height: int = INPUT_HEIGHT, width: int = INPUT_WIDTH,
              pad_rgb: tuple[int, int, int] = PAD_RGB) -> Image.Image:
    """Fit the whole crop inside width x height, keep its shape, centre it on grey.

    Never crops: plates are wide (about 3.5-4.7 : 1) and the left/right ends
    hold the cues that separate classes (ن ت, شرطة, the flag panel).
    """
    image = image.convert("RGB")
    src_w, src_h = image.size
    if src_w < 1 or src_h < 1:
        raise ValueError(f"empty image {src_w}x{src_h}")
    scale = min(width / src_w, height / src_h)
    new_w = min(width, max(1, round(src_w * scale)))
    new_h = min(height, max(1, round(src_h * scale)))
    canvas = Image.new("RGB", (width, height), pad_rgb)
    canvas.paste(image.resize((new_w, new_h), _RESAMPLE), ((width - new_w) // 2, (height - new_h) // 2))
    return canvas


def to_chw(image: Image.Image) -> np.ndarray:
    """RGB image -> float32 array (3, H, W) in 0..1."""
    array = np.asarray(image, dtype=np.float32) * np.float32(1.0 / 255.0)
    return np.ascontiguousarray(array.transpose(2, 0, 1))


def preprocess_pil(image: Image.Image) -> np.ndarray:
    """Any PIL image -> model input (3, 64, 256) float32 RGB in 0..1."""
    return to_chw(letterbox(image))


def preprocess_bgr(crop_bgr: np.ndarray) -> np.ndarray:
    """OpenCV-style uint8 BGR crop (H, W, 3) -> model input (3, 64, 256)."""
    if not isinstance(crop_bgr, np.ndarray):
        raise TypeError(f"expected a NumPy array, got {type(crop_bgr).__name__}")
    if crop_bgr.ndim != 3 or crop_bgr.shape[2] != 3 or crop_bgr.size == 0:
        raise ValueError(f"expected a non-empty (H, W, 3) BGR array, got shape {crop_bgr.shape}")
    if crop_bgr.dtype != np.uint8:
        raise ValueError(f"expected uint8 pixels, got {crop_bgr.dtype}")
    rgb = np.ascontiguousarray(crop_bgr[:, :, ::-1])
    return preprocess_pil(Image.fromarray(rgb))

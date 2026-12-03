"""PyTorch side of the data pipeline: augmentation, Dataset, sampler and loaders."""
from __future__ import annotations

import io
import math
import random
from collections import Counter

import numpy as np
import torch
from PIL import Image, ImageFilter
from torch.utils.data import DataLoader, Dataset, WeightedRandomSampler
from torchvision.transforms import InterpolationMode
from torchvision.transforms.v2 import functional as TF

from .deploy.preprocess import preprocess_pil
from .labelfiles import Sample

_BILINEAR = Image.Resampling.BILINEAR


class PlateDataset(Dataset):
    """Yields (float32 tensor (3, 64, 256) in 0..1, class index)."""

    def __init__(self, samples: list[Sample], augment: "TrainAugment | None" = None):
        self.samples = list(samples)
        self.augment = augment

    def __len__(self) -> int:
        return len(self.samples)

    def __getitem__(self, index: int):
        sample = self.samples[index]
        with Image.open(sample.path) as image:
            image = image.convert("RGB")
        if self.augment is not None:
            image = self.augment(image)
        tensor = torch.from_numpy(preprocess_pil(image))
        if self.augment is not None:
            tensor = self.augment.on_tensor(tensor)
        return tensor, sample.label


class TrainAugment:
    """Random changes covering what the synthetic images lack.

    Ranges come from the 12 real plates measured in the reference video: roll up
    to about 6 degrees, side views squeezing the plate to 0.65 of its width,
    exposure, blur and compression, plus imprecise detector boxes.
    Deliberately absent: flips (left/right layout separates classes), greyscale
    and strong hue shifts (colour separates classes), square centre-crops.
    `strength` scales every probability and range (0 disables augmentation).
    """

    def __init__(self, strength: float = 1.0):
        if not 0.0 <= strength <= 1.5:
            raise ValueError("augmentation strength must be between 0 and 1.5")
        self.s = float(strength)

    def __call__(self, image: Image.Image) -> Image.Image:
        s = self.s
        if s == 0.0:
            return image
        fill = border_colour(image)
        if random.random() < 0.9:
            image = jitter_box(image, fill, inward=0.06 * s, outward=0.10 * s)
        if random.random() < 0.5 * s:
            image = squeeze_width(image, random.uniform(max(0.3, 1.0 - 0.35 * s), 1.0))
        if random.random() < 0.5 * s:
            image = TF.affine(image, angle=random.uniform(-7.0, 7.0) * s, translate=[0, 0], scale=1.0,
                              shear=[random.uniform(-6.0, 6.0) * s, random.uniform(-2.0, 2.0) * s],
                              interpolation=InterpolationMode.BILINEAR, fill=fill)
        if random.random() < 0.3 * s:
            image = random_perspective(image, fill, 0.15 * s)
        image = colour_jitter(image, s)
        if random.random() < 0.25 * s:
            image = image.filter(ImageFilter.GaussianBlur(random.uniform(0.3, 1.2)))
        elif random.random() < 0.15 * s:
            image = image.filter(ImageFilter.UnsharpMask(radius=1.0, percent=random.randint(50, 150), threshold=0))
        if random.random() < 0.2 * s:
            image = motion_blur(image)
        if random.random() < 0.3 * s:
            image = lose_resolution(image, random.uniform(0.45, 0.9))
        if random.random() < 0.5 * s:
            image = jpeg(image, random.randint(25, 90))
        return image

    def on_tensor(self, tensor: torch.Tensor) -> torch.Tensor:
        if random.random() < 0.3 * self.s:
            tensor = (tensor + torch.randn_like(tensor) * random.uniform(0.0, 0.03)).clamp_(0.0, 1.0)
        if random.random() < 0.15 * self.s:
            tensor = random_erase(tensor)
        return tensor


def border_colour(image: Image.Image) -> tuple[int, int, int]:
    """Mean colour of the outermost pixels, used to fill areas uncovered by warps."""
    array = np.asarray(image.convert("RGB"))
    edge = np.concatenate([array[0], array[-1], array[:, 0], array[:, -1]]).reshape(-1, 3)
    return tuple(int(v) for v in edge.mean(axis=0))


def jitter_box(image: Image.Image, fill, inward: float, outward: float) -> Image.Image:
    """Move each side of the crop: inward cuts up to `inward`, outward pads up to `outward`."""
    w, h = image.size
    cut = [random.uniform(-outward, inward) for _ in range(4)]  # left, top, right, bottom; >0 cuts
    left, top = round(cut[0] * w), round(cut[1] * h)
    right, bottom = w - round(cut[2] * w), h - round(cut[3] * h)
    if right - left < 0.5 * w or bottom - top < 0.5 * h:
        return image
    canvas = Image.new("RGB", (right - left, bottom - top), fill)
    canvas.paste(image, (-left, -top))
    return canvas


def squeeze_width(image: Image.Image, factor: float) -> Image.Image:
    """Narrow the plate as a side view does (measured width/height down to 3.2 vs 4.7)."""
    w, h = image.size
    return image.resize((max(8, round(w * factor)), h), _BILINEAR)


def random_perspective(image: Image.Image, fill, amount: float) -> Image.Image:
    w, h = image.size
    dx, dy = amount * w / 2, amount * h / 2
    start = [[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]]
    end = [[round(random.uniform(0, dx)), round(random.uniform(0, dy))],
           [round(w - 1 - random.uniform(0, dx)), round(random.uniform(0, dy))],
           [round(w - 1 - random.uniform(0, dx)), round(h - 1 - random.uniform(0, dy))],
           [round(random.uniform(0, dx)), round(h - 1 - random.uniform(0, dy))]]
    return TF.perspective(image, start, end, interpolation=InterpolationMode.BILINEAR, fill=fill)


def colour_jitter(image: Image.Image, s: float) -> Image.Image:
    image = TF.adjust_brightness(image, random.uniform(1.0 - 0.5 * s, 1.0 + 0.6 * s))
    image = TF.adjust_contrast(image, random.uniform(1.0 - 0.4 * s, 1.0 + 0.4 * s))
    # Faded paint and low-saturation camera output must not make colour the
    # only category cue. Keep some chroma: rental and normal share a layout.
    image = TF.adjust_saturation(image, random.uniform(max(0.2, 1.0 - 0.65 * s), 1.0 + 0.3 * s))
    hue = random.uniform(-0.02, 0.02) * s
    if hue:
        image = TF.adjust_hue(image, hue)
    if random.random() < 0.3 * s:
        image = TF.adjust_gamma(image, random.uniform(0.7, 1.5))
    return image


def motion_blur(image: Image.Image) -> Image.Image:
    """Horizontal streak, as from a moving vehicle."""
    if random.random() < 0.5:
        return image.filter(ImageFilter.Kernel((3, 3), [0, 0, 0, 1, 1, 1, 0, 0, 0], scale=3))
    return image.filter(ImageFilter.Kernel((5, 5), [0] * 10 + [1] * 5 + [0] * 10, scale=5))


def lose_resolution(image: Image.Image, factor: float) -> Image.Image:
    w, h = image.size
    small = image.resize((max(8, round(w * factor)), max(4, round(h * factor))), _BILINEAR)
    return small.resize((w, h), _BILINEAR)


def jpeg(image: Image.Image, quality: int) -> Image.Image:
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=int(quality))
    buffer.seek(0)
    with Image.open(buffer) as decoded:
        return decoded.convert("RGB")


def random_erase(tensor: torch.Tensor, area=(0.01, 0.05)) -> torch.Tensor:
    """Small random occlusion (dirt, a bolt, a plate-holder edge)."""
    _, h, w = tensor.shape
    target = random.uniform(*area) * h * w
    ratio = math.exp(random.uniform(math.log(0.3), math.log(3.3)))
    eh = min(h, max(1, round(math.sqrt(target / ratio))))
    ew = min(w, max(1, round(math.sqrt(target * ratio))))
    top, left = random.randint(0, h - eh), random.randint(0, w - ew)
    tensor = tensor.clone()
    tensor[:, top:top + eh, left:left + ew] = torch.rand(tensor.shape[0], eh, ew)
    return tensor


def balanced_sampler(samples: list[Sample], real_fraction: float, num_samples: int) -> WeightedRandomSampler:
    """Classes drawn equally often within each domain; real crops get `real_fraction`
    of all draws when both synthetic and real samples are present."""
    counts = Counter((s.domain, s.label) for s in samples)
    domains = {s.domain for s in samples}
    labels_per_domain = {d: len({s.label for s in samples if s.domain == d}) for d in domains}
    if len(domains) == 1:
        share = {d: 1.0 for d in domains}
    else:
        share = {d: real_fraction if d == "real" else (1.0 - real_fraction) / (len(domains) - 1) for d in domains}
    weights = [share[s.domain] / (labels_per_domain[s.domain] * counts[(s.domain, s.label)]) for s in samples]
    return WeightedRandomSampler(torch.tensor(weights, dtype=torch.double), num_samples=num_samples,
                                 replacement=True)


def make_loader(dataset: Dataset, batch_size: int, workers: int, *, shuffle: bool = False,
                sampler=None, drop_last: bool = False, seed: int = 0) -> DataLoader:
    generator = torch.Generator()
    generator.manual_seed(seed)
    return DataLoader(dataset, batch_size=batch_size, shuffle=shuffle and sampler is None, sampler=sampler,
                      num_workers=workers, pin_memory=torch.cuda.is_available(), drop_last=drop_last,
                      persistent_workers=workers > 0, prefetch_factor=4 if workers > 0 else None,
                      generator=generator)
